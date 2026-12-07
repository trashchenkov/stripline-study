"""Run FEMM's unchanged executable with an untrusted Lua file under macOS Seatbelt."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time


_WINE = Path("/Applications/Wine Stable.app/Contents/Resources/wine")
_SEED = Path.home() / ".wine/drive_c/femm42/bin"
_FEMM_FILES = (
    "femm.exe", "belasolv.exe", "csolv.exe", "hsolv.exe", "fkn.exe", "triangle.exe",
    "femmplot.exe", "femm.tlb", "init.lua", "condlib.dat", "heatlib.dat", "matlib.dat",
    "statlib.dat",
)
# FEMM imports VC90 CRT/MFC. Copy only vendor assemblies and their policies,
# not the old Windows directory, registry, retained Lua files or model outputs.
_VC90 = (
    ("microsoft.vc90.crt", "4148", ("msvcm90.dll", "msvcp90.dll", "msvcr90.dll")),
    ("microsoft.vc90.crt", "6161", ("msvcm90.dll", "msvcp90.dll", "msvcr90.dll")),
    ("microsoft.vc90.mfc", "4148", ("mfc90.dll", "mfc90u.dll", "mfcm90.dll", "mfcm90u.dll")),
)
_MAC_RUNTIME = (
    "/System/Library",
    "/System/Volumes/Preboot/Cryptexes/OS/System/Library",
    "/System/Cryptexes/Rosetta",
    "/Library/Apple",
    "/usr/bin",
    "/usr/lib",
    "/usr/libexec",
    "/usr/share",
    "/bin",
    "/sbin",
)
_MAC_READ = (
    "/", "/dev/null", "/dev/random", "/dev/urandom", "/dev/zero", "/dev/tty",
    "/private/etc/hosts", "/private/etc/localtime", "/private/etc/protocols",
    "/private/etc/services", "/private/etc/passwd", "/private/etc/group",
)
_IMMUTABLE = ("spec.md", "AGENTS.md", "geometry.json", "physics.json", "docs", "tools")
_MODAL = re.compile(rb":trace:msgbox:MSGBOX_OnInit (?P<message>[^\r\n]{0,400})")
_MAX_SCRIPT_BYTES = 2 * 1024 * 1024
_MAX_LOG_BYTES = 2 * 1024 * 1024
_TAIL_BYTES = 4000


def _filter(kind, path):
    return f"({kind} {json.dumps(str(path), ensure_ascii=False)})"


def _read_policy(paths, literal_paths):
    metadata = set()
    for p in {*paths, *literal_paths}:
        p = Path(p)
        metadata.update(p.parents)
        metadata.update(p.resolve().parents)
    return [
        *(f"(allow file-read-metadata {_filter('literal', p)})" for p in sorted(metadata)),
        *(f"(allow file-read* {_filter('subpath', p)})" for p in paths),
        *(f"(allow file-read* {_filter('literal', p)})" for p in literal_paths),
    ]


def _copy_installed_file(source, target):
    if not stat.S_ISREG(source.lstat().st_mode):
        raise RuntimeError(f"Runtime asset is not an installed regular file: {source.name}")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    target.chmod(0o400)


def _copy_vc90(prefix):
    source = _SEED.parents[1] / "windows/winsxs"
    target = prefix / "drive_c/windows/winsxs"
    for package, version, libraries in _VC90:
        tag = f"amd64_{package}_1fc8b3b9a1e18e3b_9.0.30729.{version}_none_deadbeef"
        for library in libraries:
            _copy_installed_file(source / tag / library, target / tag / library)
        manifest = f"manifests/{tag}.manifest"
        _copy_installed_file(source / manifest, target / manifest)
        if version == "4148":
            policy = f"manifests/{tag.replace('amd64_', 'amd64_policy.9.0.', 1)}.manifest"
            _copy_installed_file(source / policy, target / policy)


class WineRuntime:
    """One fresh Windows prefix per raw session; no API credentials or historical files."""

    def __init__(self, workspace: Path, private: Path):
        if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
            raise RuntimeError("Agent-authored FEMM Lua requires a verified macOS sandbox.")
        self.workspace = Path(workspace).resolve(strict=True)
        if not self.workspace.is_dir():
            raise ValueError("FEMM workspace must be a directory.")
        private = Path(private).resolve()
        if private.is_relative_to(self.workspace) or self.workspace.is_relative_to(private):
            raise ValueError("Wine runtime must not be inside or enclose the visible workspace.")
        if not (_WINE / "bin/wine").is_file() or not (_WINE / "bin/wineserver").is_file():
            raise RuntimeError("Wine Stable is not available at the pinned runtime location.")
        private.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.prefix = private / "prefix"
        self.home = private / "home"
        self.tmp = private / "tmp"
        self._lock = threading.RLock()
        self._closed = False
        for p in (self.prefix, self.home, self.tmp):
            p.mkdir(mode=0o700)
        st = self.prefix.stat()
        socket_root = Path("/private/tmp") / f".wine-{os.getuid()}"
        self.socket_dir = socket_root / f"server-{st.st_dev:x}-{st.st_ino:x}"
        if self.socket_dir.exists():
            raise RuntimeError("Refusing a pre-existing Wine socket namespace.")
        # Wine normally creates this UID-specific root. It is never readable as a subtree.
        socket_root.mkdir(mode=0o700, exist_ok=True)
        socket_st = socket_root.lstat()
        if (not stat.S_ISDIR(socket_st.st_mode) or socket_st.st_uid != os.getuid() or
                socket_st.st_mode & 0o077):
            raise RuntimeError("Unsafe Wine socket root.")
        self.socket_dir.mkdir(mode=0o700)
        self.bin = self.prefix / "drive_c/femm42/bin"
        self.env = {
            "HOME": str(self.home), "WINEPREFIX": str(self.prefix), "TMPDIR": str(self.tmp),
            "XDG_CACHE_HOME": str(self.home / ".cache"), "XDG_CONFIG_HOME": str(self.home / ".config"),
            "PATH": f"{_WINE / 'bin'}:/usr/bin:/bin",
            "LANG": "en_US.UTF-8", "WINEARCH": "win64", "WINEDEBUG": "-all,+msgbox",
            "WINEDLLOVERRIDES": "winedbg.exe=d;winemenubuilder.exe=d;mscoree,mshtml=d",
            "MVK_CONFIG_LOG_LEVEL": "0",
        }
        try:
            # Trusted bootstrap sees only fresh directories, with no agent script or workspace.
            # Kill and wait for that server before creating any agent-supplied process.
            boot = self._capture([str(_WINE / "bin/wineboot"), "--init"], 40, bootstrap=True)
            if boot["exit"] or boot["error"]:
                raise RuntimeError(f"Fresh Wine initialization failed: {boot['stdout_tail']}")
            self._stop_server()
            self.bin.mkdir(mode=0o700, parents=True, exist_ok=False)
            for name in _FEMM_FILES:
                _copy_installed_file(_SEED / name, self.bin / name)
            _copy_vc90(self.prefix)
        except BaseException:
            self.close()
            raise

    def _guard(self):
        system = (*_MAC_RUNTIME, _WINE)
        addresses = [
            str(d / "socket") for d in (
                self.socket_dir, Path("/tmp") / self.socket_dir.relative_to("/private/tmp")
            )
        ]
        mach_names = [str(Path(a).parent) for a in addresses] + [
            "com.apple.windowserver.active",
            "com.apple.hiservices-xpcservice",
            "com.apple.CoreDisplay",
            "com.apple.system.notification_center",
            "com.apple.system.opendirectoryd.libinfo",
            "com.apple.logd",
        ]
        rules = [
            "(version 1)", "(allow default)", "(deny file-read*)", "(deny file-write*)",
            "(deny network*)", "(deny appleevent-send)", "(deny mach-lookup)",
            "(deny user-preference-read user-preference-write)",
            "(deny process-info*)", "(allow process-info* (target same-sandbox))",
            "(deny signal)", "(allow signal (target same-sandbox))",
            *_read_policy(system, (*_MAC_READ, self.prefix.parent)),
            *(f"(allow mach-lookup {_filter('global-name', a)})" for a in mach_names),
            f"(allow file-read-metadata {_filter('literal', self.socket_dir.parent)})",
            f"(allow file-read-metadata {_filter('literal', '/tmp')})",
            f"(allow file-read-metadata {_filter('literal', '/private/tmp')})",
            f"(allow file-read-metadata {_filter('literal', '/private')})",
            '(allow file-write* (literal "/dev/null"))',
            *(f"(allow network* {_filter('literal', a)})" for a in addresses),
        ]
        for path in (self.prefix, self.home, self.tmp, self.socket_dir):
            rules.append(f"(allow file-read* file-write* {_filter('subpath', path)})")
        rules.extend(
            [
                *_read_policy((), (self.workspace,)),
                f"(allow file-read* file-write* {_filter('subpath', self.workspace)})",
                f"(deny file-write* {_filter('subpath', self.bin)})",
                *(f"(deny file-write* {_filter('subpath', self.workspace / n)})" for n in _IMMUTABLE),
            ]
        )
        return ["/usr/bin/sandbox-exec", "-p", "\n".join(rules)]

    def _capture(self, command, timeout, *, bootstrap=False):
        start = time.monotonic()
        error = None
        with tempfile.TemporaryFile(dir=self.tmp) as output:
            proc = subprocess.Popen(
                ([] if bootstrap else self._guard()) + command,
                cwd=self.home if bootstrap else self.workspace,
                env=self.env, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            cursor = 0
            recent = b""
            try:
                while True:
                    chunk = os.pread(output.fileno(), 65536, cursor)
                    cursor += len(chunk)
                    recent = (recent + chunk)[-_TAIL_BYTES:] if len(chunk) < _TAIL_BYTES else chunk[-_TAIL_BYTES:]
                    # Search the whole chunk; even a transient overflow must not hide modal output.
                    match = _MODAL.search(chunk) or _MODAL.search(recent)
                    if match:
                        error = "FEMM modal dialog: " + match["message"].decode(errors="replace")
                        break
                    if cursor >= _MAX_LOG_BYTES:
                        error = "FEMM exceeded the diagnostic output limit."
                        break
                    if proc.poll() is not None and not chunk:
                        break
                    if time.monotonic() >= start + timeout:
                        error = "FEMM timed out."
                        break
                    if not chunk:
                        time.sleep(0.05)
            finally:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
        return {
            "exit": 86 if error and error.startswith("FEMM modal dialog:") else proc.returncode,
            "error": error,
            "stdout_tail": recent.decode("utf-8", errors="replace"),
            "elapsed_s": round(time.monotonic() - start, 2),
        }

    def _stop_server(self):
        # Invoke the Wine-supported prefix-targeted shutdown rather than killing by executable name.
        # These two control operations manage an existing named prefix, never start Wine.
        subprocess.run(
            [str(_WINE / "bin/wineserver"), "-k"],
            cwd=self.home, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=10, check=False,
        )
        subprocess.run(
            [str(_WINE / "bin/wineserver"), "-w"],
            cwd=self.home, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=10, check=False,
        )

    def run(self, script: Path, timeout=300) -> dict:
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 600:
            raise ValueError("FEMM timeout must be in 0..600 seconds.")
        candidate = Path(script)
        candidate = candidate if candidate.is_absolute() else self.workspace / candidate
        if candidate.suffix.lower() != ".lua" or candidate.resolve(strict=True) != candidate:
            raise ValueError("FEMM script must be a regular non-symlink .lua path.")
        if not candidate.is_relative_to(self.workspace):
            raise ValueError("FEMM script is outside the workspace.")
        st = candidate.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or not 0 < st.st_size <= _MAX_SCRIPT_BYTES:
            raise ValueError("FEMM script must be a bounded, unshared regular file.")
        with self._lock:
            if self._closed:
                raise RuntimeError("Wine runtime is closed.")
            result = self._capture(
                [str(_WINE / "bin/wine"), str(self.bin / "femm.exe"), f"-lua-script=Z:{candidate}", "-windowhide"],
                timeout,
            )
            if result["error"] or result["exit"]:
                self._stop_server()
            return result

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stop_server()
