"""Machine provenance for agent-written FEMM jobs on the 288-point T5 grid."""
from __future__ import annotations

import os
from pathlib import PurePosixPath
import stat
import threading

from tools.t2_raw.service import MODEL_NAME, RawFemmService, digest, pathsafe, safe_dir, save

# A complete sweep plus refinement of every point uses 1152 separate pairs.
# Leave room for exploratory jobs; reuse T2's per-Lua-call runtime behavior.
MAX_MODELS = 1536
MAX_JOBS = 1536
_MODEL_DIR = ("out", "models")
_SOLUTIONS = ".fee", ".res"


def model_snapshot(workspace):
    """Names and file identities, not file payloads, at a job boundary."""
    names = {}
    try:
        with safe_dir(workspace, _MODEL_DIR) as fd:
            for name in os.listdir(fd):
                relative = f"out/models/{name}"
                try:
                    st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                # Keep invalid or half-pair names in the snapshot. They count as
                # existing before any job, but cannot be registered as outputs.
                names[relative] = (
                    st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
                ) if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 else None
    except FileNotFoundError:
        pass
    return names


def pair_paths(name):
    if not isinstance(name, str):
        raise ValueError("Expected an out/models/<name>.fee path.")
    pair = PurePosixPath(name)
    if (str(pair) != name or tuple(pair.parts[:-1]) != _MODEL_DIR
            or not MODEL_NAME.fullmatch(pair.name)):
        raise ValueError("Expected an out/models/<name>.fee path.")
    return tuple(str(pair.with_suffix(suffix)) for suffix in _SOLUTIONS)


def pair_digests(workspace, name):
    """Hash the current model and same-stem solution via guarded file handles."""
    fee, res = pair_paths(name)
    return {
        "fee_sha256": digest(workspace, pathsafe(workspace, fee, ".fee"), 32 << 20),
        "res_sha256": digest(workspace, pathsafe(workspace, res, ".res"), 160 << 20),
    }


class T5RawFemmService(RawFemmService):
    """Same loopback API and Wine sandbox as T2, with scalable pair registration.

    This records job/file provenance, not a claim of physical correctness.
    The downstream verifier must fresh-hash used pairs, validate the model,
    and independently read the relevant fields from the saved solution.
    """

    def __init__(self, workspace, private):
        super().__init__(workspace, private)
        self._accepted = {}
        self.active_job = None
        self._evidence_lock = threading.Lock()
        self._evidence = {}

    def work_progress(self):
        with self._evidence_lock:
            return bool(self.active_job), len(self._evidence)

    def evidence_snapshot(self):
        with self._evidence_lock:
            return {k: v.copy() for k, v in self._evidence.items()}

    def _invalidate(self, snapshot):
        for fee, saved in tuple(self._accepted.items()):
            if tuple(snapshot.get(path) for path in pair_paths(fee)) != saved:
                self.tainted.add(fee)
                del self.ledger[fee]
                del self._accepted[fee]

    def run(self, name):
        with self.lock:
            if self.jobs >= MAX_JOBS:
                raise ValueError("FEMM job capacity exhausted.")
            source = pathsafe(self.ws, name, ".lua")
            start_digest = digest(self.ws, source, 2 << 20)
            before = model_snapshot(self.ws)
            self._invalidate(before)
            self.jobs += 1
            job_id = f"job-{self.jobs:03d}"
            with self._evidence_lock:
                self.active_job = job_id
                self._evidence = {k: v.copy() for k, v in self.ledger.items()}
            try:
                result = self.runtime.run(source, timeout=315)
                try:
                    end_digest = digest(self.ws, source, 2 << 20)
                except (OSError, ValueError):
                    end_digest = None
                after = model_snapshot(self.ws)
                self._invalidate(after)
                new = []
                if result["exit"] == 0 and not result.get("error") and start_digest == end_digest:
                    for fee in sorted(after):
                        if len(self.ledger) >= MAX_MODELS:
                            break
                        if not MODEL_NAME.fullmatch(PurePosixPath(fee).name):
                            continue
                        paths = pair_paths(fee)
                        if fee in self.tainted or any(p in before or after.get(p) is None for p in paths):
                            continue
                        try:
                            hashes = pair_digests(self.ws, fee)
                        except (OSError, ValueError):
                            continue
                        self.ledger[fee] = {**hashes, "job_id": job_id}
                        self._accepted[fee] = tuple(after[p] for p in paths)
                        new.append(fee)
                public = {
                    "job_id": job_id, "exit": result["exit"], "error": result.get("error"),
                    "stdout_tail": str(result.get("stdout_tail") or "")[-3200:], "models": new,
                }
                if start_digest != end_digest:
                    public.update(exit=1, error="Lua input changed during the job; results were not registered.")
                save(self.private / "provenance.json", self.ledger)
                save(self.private / f"{job_id}.json", {
                    **public, "script": name, "input_sha256": start_digest,
                    "elapsed_s": result.get("elapsed_s"), "tainted_models": sorted(self.tainted),
                })
                return public
            finally:
                with self._evidence_lock:
                    self._evidence = {k: v.copy() for k, v in self.ledger.items()}
                    self.active_job = None
