#!/usr/bin/env python3
"""Run the revised article's physical reference grids, without any agent."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

import femm_runner
from run_variant import dome_down, GAP

T2_RADII = tuple(n / 100 for n in range(400, 481, 5))
T5_RADII = tuple(range(1, 19))
T5_SWEEPS = tuple(range(30, 181, 10))
T2_LIMIT = 2.20
T5_LIMIT = 4.0
SCREEN_THICKNESS = 10
DOMAIN_CLEARANCE = 10
T5_TOP = math.ceil(
    dome_down(max(T5_RADII), min(T5_SWEEPS))["y_top"]
    + GAP + SCREEN_THICKNESS + DOMAIN_CLEARANCE
)
SMOKE = {
    "T2": [(4.0, None), (4.25, None), (4.4, None), (4.8, None)],
    "T5": [(1, 30), (1, 180), (4, 120), (14, 120), (18, 30), (18, 180)],
}
DEFAULT_LEVELS = {"T2": (3, 4), "T5": (2, 3)}


def inputs(task, r, R=None):
    source = ROOT / "tasks" / task / "workspace"
    geo = json.loads((source / "geometry.json").read_text())
    ph = json.loads((source / "physics.json").read_text())
    objs = {obj["id"]: obj for obj in geo["objects"]}
    if task == "T2":
        bar = objs["strip_conductor"]
        if not 0 < r < (bar["y1"] - bar["y0"]) / 2:
            raise ValueError("invalid corner radius")
        bar["radii"] = dict.fromkeys(bar["radii"], r)
    elif task == "T5":
        dm = dome_down(r, R)
        objs["strip_conductor"].clear()
        objs["strip_conductor"].update(id="strip_conductor", type="path", d=dm["d"])
        top = dm["y_top"] + GAP
        objs["ground_plane_top"].update(y0=top, y1=top + SCREEN_THICKNESS)
        objs["air_region"]["y1"] = T5_TOP
        if T5_TOP - top - SCREEN_THICKNESS < DOMAIN_CLEARANCE:
            raise ValueError("upper screen outside the supported grid")
        region = ph["sampling"]["region"]
        step = ph["sampling"]["step_mm"]
        # Keep the y lattice anchored at the lower gap. Follow the *air face*
        # of the upper screen and let the existing sampler mask conductors.
        region["y1"] = round(region["y0"] + step * math.ceil((top - region["y0"]) / step), 8)
        ph["control_points"] = [{"id": "gap_mid_bottom", "x": 0, "y": -17.0},
                                {"id": "gap_mid_top", "x": 0, "y": dm["y_top"] + GAP / 2}]
    ph["mesh_levels"].append({"level": 4, "boundary_elem_mm": 0.025,
                              "arc_maxseg_deg": 0.25, "air_elem_mm": 0.5})
    return geo, ph


def tag_of(r, R):
    return f"r{r:g}" if R is None else f"r{r:g}_R{R:g}"


def atomic_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def validate_solve(physics, res):
    applied = {k: v["potential_V"] for k, v in physics["conductors"].items()}
    if not res["physical"] or res["n_values"] != res["n_sample_points"]:
        raise ValueError("not a complete physical field calculation")
    if res["max_E_kV_per_mm"] <= 0 or not math.isfinite(res["max_E_kV_per_mm"]):
        raise ValueError("missing finite field maximum")
    if not all(k in res["conductors"] and math.isclose(res["conductors"][k]["V"], v, abs_tol=1e-5)
               for k, v in applied.items()):
        raise ValueError("conductor potentials do not match the model")
    if not all(0 < res["controls"].get(p["id"], -1) < applied["strip_conductor"]
               for p in physics["control_points"]):
        raise ValueError("invalid potential in an insulation gap")
    q = res["conductors"]["strip_conductor"]["Q_C"]
    if not math.isfinite(q) or q <= 0:
        raise ValueError("invalid charge of central conductor")


def run_case(out, task, r, R, levels, source_digest):
    geo, ph = inputs(task, r, R)
    d = out / task / tag_of(r, R)
    d.mkdir(parents=True, exist_ok=True)
    recipe = {"geometry": geo, "physics": ph, "levels": levels, "source_digest": source_digest}
    recipe_file = d / "recipe.json"
    if recipe_file.exists():
        if json.loads(recipe_file.read_text()) != recipe:
            raise ValueError(f"recipe changed in {d}; use a fresh output path")
        if (d / "row.json").exists():
            return
    else:
        atomic_json(recipe_file, recipe)
    mesh = {m["level"]: m for m in ph["mesh_levels"]}
    results = []
    for level in levels:
        # Legacy Wine timeout fallback matches the Lua basename across processes.
        # Use a unique basename even when another shard solves the same mesh level.
        run_id = hashlib.sha256(str(d).encode()).hexdigest()[:12]
        name = f"{task}_{tag_of(r, R)}_L{level}_{run_id}"
        cached = d / f"{name}.result.json"
        res = json.loads(cached.read_text()) if cached.exists() else femm_runner.solve(
            geo, ph, mesh[level], str(d), name, timeout=90)
        validate_solve(ph, res)
        results.append(res)
    rows = []
    for res in results:
        E = res["max_E_kV_per_mm"]
        U0 = ph["conductors"]["strip_conductor"]["potential_V"]
        C = res["conductors"]["strip_conductor"]["Q_C"] / U0
        row = {"level": res["level"], "E0_kV_mm": E, "E0_at_mm": res["max_E_at"],
               "C_pF_m": C * 1e12, "elements": res["elements"],
               "controls_V": res["controls"], "seconds": res["seconds"]}
        if task == "T5":
            U = U0 * T5_LIMIT / E
            row.update(U_allow_kV=U / 1000, W_mJ_m=0.5 * C * U**2 * 1000)
        rows.append(row)
    rel = abs(rows[-1]["E0_kV_mm"] - rows[-2]["E0_kV_mm"]) / rows[-1]["E0_kV_mm"]
    data = {"r_mm": r, "R_mm": R, "physical": True, "rel_change_E": rel, "levels": rows}
    if task == "T2":
        data["passes_threshold_by_level"] = [x["E0_kV_mm"] <= T2_LIMIT for x in rows]
    atomic_json(d / "row.json", data)
    print(f"{task} {tag_of(r, R)} {rows[-1]} E mesh change={rel:.3%}", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("task", choices=("T2", "T5"))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--shard", type=int, nargs=2, default=(0, 1), metavar=("INDEX", "COUNT"))
    args = ap.parse_args()
    index, count = args.shard
    if not 0 <= index < count:
        ap.error("shard INDEX is zero-based and must be less than COUNT")
    task = args.task
    cases = SMOKE[task] if args.smoke else (
        [(r, None) for r in T2_RADII] if task == "T2" else [(r, R) for r in T5_RADII for R in T5_SWEEPS])
    env = femm_runner.check_environment()
    if not env["physical"]:
        raise RuntimeError("reference grids require physical FEMM (not pseudo)")
    sources = [Path(__file__), *sorted((ROOT / "lib").glob("*.py")), Path(env["femm_exe"])]
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in sources)).hexdigest()
    for r, R in cases[index::count]:
        run_case(args.out.resolve(), task, r, R, list(DEFAULT_LEVELS[task]), digest)


if __name__ == "__main__":
    main()
