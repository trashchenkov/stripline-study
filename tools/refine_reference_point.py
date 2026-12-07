#!/usr/bin/env python3
"""Confirm a single FEMM reference point at a finer mesh or sampling pitch."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

from reference_grids import T2_LIMIT, T5_LIMIT, atomic_json, femm_runner, inputs, tag_of, validate_solve


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("task", choices=("T2", "T5"))
    ap.add_argument("--r", required=True, type=float)
    ap.add_argument("--R", type=float)
    ap.add_argument("--level", required=True, type=int, choices=(4, 5, 6))
    ap.add_argument("--sampling-step", type=float, choices=(0.1, 0.05), default=0.1)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()
    if (a.task == "T2") != (a.R is None):
        ap.error("supply --R only for T5")
    if not femm_runner.check_environment()["physical"]:
        ap.error("refinement requires physical FEMM")
    geo, ph = inputs(a.task, a.r, a.R)
    ph["sampling"]["step_mm"] = a.sampling_step
    region = ph["sampling"]["region"]
    # Still cover the entire original vertical window after changing pitch.
    region["y1"] = round(region["y0"] + a.sampling_step * math.ceil(
        (region["y1"] - region["y0"]) / a.sampling_step - 1e-9), 8)
    level = ph["mesh_levels"][-1].copy()
    if a.level > 4:
        factor = 2 ** (a.level - 4)
        level = {**{k: v / factor for k, v in level.items() if k != "level"}, "level": a.level}
    d = a.out.resolve() / a.task / tag_of(a.r, a.R) / f"L{a.level}_step{a.sampling_step:g}"
    d.mkdir(parents=True, exist_ok=True)
    recipe = {"geometry": geo, "physics": ph, "level": level, "r_mm": a.r, "R_mm": a.R}
    recipe_file = d / "recipe.json"
    if recipe_file.exists() and json.loads(recipe_file.read_text()) != recipe:
        ap.error("recipe changed; use a fresh output path")
    atomic_json(recipe_file, recipe)
    name = f"refine_{hashlib.sha256(str(d).encode()).hexdigest()[:16]}"
    res = femm_runner.solve(geo, ph, level, str(d), name, timeout=240 if a.level == 6 else 150)
    validate_solve(ph, res)
    E = res["max_E_kV_per_mm"]
    U0 = ph["conductors"]["strip_conductor"]["potential_V"]
    C = res["conductors"]["strip_conductor"]["Q_C"] / U0
    row = {"physical": True, "r_mm": a.r, "R_mm": a.R, "level": a.level,
           "sampling_step_mm": a.sampling_step, "E0_kV_mm": E, "E0_at_mm": res["max_E_at"],
           "C_pF_m": C * 1e12, "elements": res["elements"]}
    if a.task == "T2":
        row.update(pass_threshold=E <= T2_LIMIT)
    else:
        U = U0 * T5_LIMIT / E
        row.update(U_allow_kV=U / 1000, W_mJ_m=0.5 * C * U**2 * 1000)
    atomic_json(d / "row.json", row)
    print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
