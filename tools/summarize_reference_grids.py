#!/usr/bin/env python3
"""Inspect a revised FEMM reference run (or export completed task tables)."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from reference_grids import T2_LIMIT, T2_RADII, T5_RADII, T5_SWEEPS, tag_of


def load(out, task, pairs):
    done = []
    for r, R in pairs:
        path = out / task / tag_of(r, R) / "row.json"
        if not path.exists():
            continue
        data = json.loads(path.read_text())
        if data["physical"] is not True or (data["r_mm"], data["R_mm"]) != (r, R):
            raise ValueError(f"unexpected reference result: {path}")
        done.append(data)
    return done


def table(out, task, data):
    rows = []
    for row in data:
        coarse, fine = row["levels"][-2:]
        common = {"r_mm": row["r_mm"], "E0_kV_mm_coarse": coarse["E0_kV_mm"],
                  "E0_kV_mm_fine": fine["E0_kV_mm"], "rel_change_E": row["rel_change_E"],
                  "C_pF_m_fine": fine["C_pF_m"],
                  "E0_at_x_mm": fine["E0_at_mm"][0], "E0_at_y_mm": fine["E0_at_mm"][1]}
        if task == "T2":
            common.update(pass_coarse=coarse["E0_kV_mm"] <= T2_LIMIT,
                          pass_fine=fine["E0_kV_mm"] <= T2_LIMIT)
        else:
            common.update(R_mm=row["R_mm"], U_allow_kV=fine["U_allow_kV"],
                          W_mJ_m_coarse=coarse["W_mJ_m"], W_mJ_m_fine=fine["W_mJ_m"])
        rows.append(common)
    with (out / f"{task}.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("out", type=Path)
    ap.add_argument("--write", action="store_true", help="write CSVs only for complete tasks")
    args = ap.parse_args()
    expected = {"T2": [(r, None) for r in T2_RADII],
                "T5": [(r, R) for r in T5_RADII for R in T5_SWEEPS]}
    for task, pairs in expected.items():
        done = load(args.out, task, pairs)
        print(f"{task}: {len(done)}/{len(pairs)} calculated.")
        if len(done) != len(pairs):
            continue
        if args.write:
            table(args.out, task, done)
        worst = max(done, key=lambda d: d["rel_change_E"])
        print(f"  Largest relative mesh change in E: {worst['rel_change_E']:.3%}, "
              f"{tag_of(worst['r_mm'], worst['R_mm'])}.")
        if task == "T2":
            for m in (-2, -1):
                first = next((d["r_mm"] for d in done if d["levels"][m]["E0_kV_mm"] <= T2_LIMIT), None)
                print(f"  First passing radius, level {done[0]['levels'][m]['level']}: {first} mm.")
            disputed = [d["r_mm"] for d in done if len(set(d["passes_threshold_by_level"])) > 1]
            print(f"  Radii with threshold status depending on mesh: {disputed}.")
        else:
            for m in (-2, -1):
                ranked = sorted(done, key=lambda d: d["levels"][m]["W_mJ_m"], reverse=True)
                for d in ranked[:3]:
                    row = d["levels"][m]
                    print(f"  L{row['level']} {tag_of(d['r_mm'], d['R_mm'])}: "
                          f"{row['W_mJ_m']:.6f} mJ/m at {row['U_allow_kV']:.6f} kV.")


if __name__ == "__main__":
    main()
