"""Compute submitted values afresh from ledger-verified FEMM solution snapshots."""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import math
import os
from pathlib import Path
import stat
import tempfile

from tools.t2_raw.service import safe_dir
from tools.t2_raw.wine_runtime import WineRuntime
from .model import expected_contours, inputs, model_conductor
from .service import pair_paths
import femm_lua

_MAX_FEE = 2 << 20
_MAX_RES = 160 << 20


def _stage(ws, name, proof, target=None):
    """Hash both path-safe files; when needed copy the exact checked solution."""
    fee_name, res_name = (Path(p).name for p in pair_paths(name))
    with safe_dir(ws, ("out", "models")) as d, ExitStack() as resources:
        def opened(name, maxsize):
            f = resources.enter_context(os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW |
                os.O_NONBLOCK, dir_fd=d), "rb"))
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= maxsize:
                raise ValueError("unsafe model/solution")
            return f, info.st_size

        model, _ = opened(fee_name, _MAX_FEE)
        fee = model.read(_MAX_FEE + 1)
        if len(fee) > _MAX_FEE or hashlib.sha256(fee).hexdigest() != proof["fee_sha256"]:
            raise ValueError("changed model")
        solution, size = opened(res_name, _MAX_RES)
        head = solution.read(len(fee))
        marker = solution.readline(32)
        node_count = solution.readline(32)
        if (head != fee or marker.strip().lower() != b"[solution]"
                or not node_count.strip().isdigit()
                or not 2 < int(node_count) <= 10_000_000
                or size < len(head) + 8 * int(node_count)):
            raise ValueError("solution does not belong to the registered model")
        out = resources.enter_context(target.open("xb")) if target is not None else None
        digest = hashlib.sha256()
        initial = head + marker + node_count
        size_read = len(initial)
        digest.update(initial)
        if out is not None:
            out.write(initial)
        for chunk in iter(lambda: solution.read(1 << 20), b""):
            size_read += len(chunk)
            if size_read > _MAX_RES:
                raise ValueError("oversized solution")
            digest.update(chunk)
            if out is not None:
                out.write(chunk)
        if size_read != size or digest.hexdigest() != proof["res_sha256"]:
            raise ValueError("changed solution")
        return fee


def _lua(group, points, output, physics):
    # Only trusted paths/numbers and validated ASCII conductor names enter this script.
    def q(path):
        return femm_lua._q("Z:" + str(path))

    z = [
        f'f = openfile({q(output)}, "w")',
    ]
    for path, conductor in group:
        z += [
            f'open({q(path)})',
            f'voltage, charge = eo_getconductorproperties("{conductor}")',
            'write(f, voltage, " ", charge, " ", eo_numelements())',
        ]
        for point in physics["control_points"]:
            z += [f'v = eo_getpointvalues({point["x"]}, {point["y"]})', 'write(f, " ", v)']
        z += [
            f'pts = openfile({q(points)}, "r")',
            'x = read(pts, "*n")',
            'e2max = 0',
            'count = 0',
            'while x do',
            '  y = read(pts, "*n")',
            '  V, Dx, Dy, Ex, Ey = eo_getpointvalues(x, y)',
            '  if Ex and Ey then',
            '    e2 = Ex*Ex + Ey*Ey',
            '    if e2 > e2max then e2max = e2 end',
            '    count = count + 1',
            '  end',
            '  x = read(pts, "*n")',
            'end',
            'closefile(pts)',
            'write(f, " ", sqrt(e2max), " ", count, "\\n")',
            'eo_close()',
        ]
    z += ['closefile(f)', 'quit()']
    return "\n".join(z)+"\n"


class SolutionReader:
    def __init__(self, workspace, private):
        self.ws = Path(workspace)
        self.private = Path(private).resolve()
        self.private.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.cache = {}
        self.runtime = None

    def close(self):
        if self.runtime is not None:
            self.runtime.close()

    def levels(self, pair, values, ledger):
        """Verify both levels of one row; memoize readback, not file integrity."""
        r, R = pair
        geo, physics = inputs("T5", r, R)
        pitch = .1 if values[0]["level"] == 2 else .05
        physics["sampling"]["step_mm"] = pitch
        region = physics["sampling"]["region"]
        top = next(o["y0"] for o in geo["objects"] if o["id"] == "ground_plane_top")
        region["y1"] = round(region["y0"] + pitch * math.ceil((top-region["y0"])/pitch - 1e-9), 8)
        contours = expected_contours(geo, r, R)

        with tempfile.TemporaryDirectory(dir=self.private, prefix="read-") as td:
            folder = Path(td)
            pending = []
            keys = []
            for ix, level in enumerate(values):
                number, name, job = (level[k] for k in ("level", "model", "job_id"))
                pair_paths(name)
                proof = ledger.get(name)
                if not isinstance(proof, dict) or not isinstance(job, str) or proof.get("job_id") != job:
                    raise ValueError("missing job registration")
                key = (pair, number, job, name, proof["fee_sha256"], proof["res_sha256"])
                keys.append(key)
                target = None if key in self.cache else folder / f"solution-{ix}.res"
                fee = _stage(self.ws, name, proof, target)
                if target is not None:
                    pending.append((key, target, model_conductor(fee, contours, number)))

            if pending:
                if self.runtime is None:
                    self.runtime = WineRuntime(self.private, self.private.parent / "readback-wine")
                points = femm_lua.sampling_points(geo, physics)
                pointfile = folder / "points.txt"
                pointfile.write_text("".join(f"{x:.6f} {y:.6f}\n" for x, y in points))
                output = folder / "readback.txt"
                macro = folder / "readback.lua"
                macro.write_text(_lua([(path, tag) for _, path, tag in pending], pointfile, output, physics))
                reply = self.runtime.run(macro, timeout=90)
                if reply["exit"] or reply["error"]:
                    raise ValueError("FEMM did not load/read saved solution: " +
                                     str(reply["error"] or "exit " + str(reply["exit"])))
                rows = output.read_text().splitlines()
                if len(rows) != len(pending):
                    raise ValueError("incomplete readback")
                for (key, _, _), row in zip(pending, rows):
                    parts = tuple(map(float, row.split()))
                    if len(parts) != 7 or not all(math.isfinite(x) for x in parts):
                        raise ValueError("invalid FEMM readback")
                    voltage, charge, elems, v0, v1, e0, count = parts
                    if not (abs(voltage-10000) < .01 and charge > 0 and elems > 0
                            and elems.is_integer() and count == len(points)
                            and 0 < v0 < 10000 and 0 < v1 < 10000 and e0 > 0):
                        raise ValueError("incompatible field, charge, or mesh")
                    E, C = e0/1e6, charge*1e8
                    U = 40/E
                    self.cache[key] = {"level": key[1], "E0_kV_mm": E, "C_pF_m": C,
                                       "elements": int(elems), "U_allow_kV": U,
                                       "W_mJ_m": .5e-3*C*U*U}
        return [self.cache[key].copy() for key in keys]
