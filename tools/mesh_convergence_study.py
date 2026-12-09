#!/usr/bin/env python3
"""New T5 mesh study (independent of the published v8 evidence)."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import time

from reference_grids import ROOT, atomic_json, femm_runner, inputs, tag_of, validate_solve
import femm_lua
import geomodel as gm

RADII = (1, 4, 14)
PILOT_R = (30, 120, 180)
FULL_R = tuple(range(30, 181, 10))
# Initial calibration, not hard element-count quotas. FEMM determines actual N.
TARGETS = (50_000, 150_000, 350_000, 500_000)
SCALES = (1.25, 0.65, 0.37, 0.29)
FINE_PITCH = 0.05
REFINED_PITCH = 0.025
COARSE_PITCH = 0.1
OFFSET = 0.05
E_LIMIT = 4.0


def cases(series):
    return [(r, R) for r in RADII for R in (PILOT_R if series == "pilot" else FULL_R)]


def workflow_matrix(series):
    # GitHub Actions expression property names are case insensitive.
    return {"include": [{"corner_mm": r, "arc_mm": R} for r, R in cases(series)]}


def mesh_levels():
    return [
        {"level": i, "target_elements": target, "boundary_elem_mm": 0.05 * scale,
         "arc_maxseg_deg": 0.5 * scale, "air_elem_mm": scale}
        for i, (target, scale) in enumerate(zip(TARGETS, SCALES), 1)
    ]


def prepare(r, R):
    geo, ph = inputs("T5", r, R)
    # The same physical air window and exclusion offset at both sampling pitches.
    ph["sampling"]["step_mm"] = FINE_PITCH
    ph["sampling"]["offset_from_conductors_mm"] = OFFSET
    return geo, ph


def digest_sources(exe):
    paths = [Path(__file__), ROOT / "tools/reference_grids.py",
             *sorted((ROOT / "lib").glob("*.py")),
             ROOT / "tasks/T5/workspace/geometry.json",
             ROOT / "tasks/T5/workspace/physics.json", Path(exe)]
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def lattice_member(x, y, region, step):
    return all(abs((v - region[k]) / step - round((v - region[k]) / step)) < 1e-5
               for v, k in ((x, "x0"), (y, "y0")))


def refined_points(geometry, physics, fine_points):
    """Preserve the exact original 0.05 mm subset at mask boundaries."""
    if physics["sampling"]["step_mm"] != REFINED_PITCH:
        raise ValueError("refinement pitch must be 0.025 mm")
    region = physics["sampling"]["region"]
    dense = femm_lua.sampling_points(geometry, physics)
    return sorted(set(fine_points) | {p for p in dense
                  if not lattice_member(*p, region, FINE_PITCH)})


def classify_segment(p, contour, labels=None):
    # Four segments in the original dome_down: lower arc, right fillet,
    # upper straight, left fillet. Geometry is CCW and starts on lower arc.
    i = min(range(len(contour)), key=lambda j: gm.point_seg_dist(p, contour[j])[0])
    return (labels or ("lower_arc", "right_fillet", "upper_flat", "left_fillet"))[i]


def diagnostic(out_path, geometry, physics, expected_points):
    strip = next(o for o in geometry["objects"] if o["id"] == "strip_conductor")
    contour = gm.contour(strip)
    labels = geometry.get("study_segment_labels")
    if labels is None:
        if len(contour) != 4 or not isinstance(contour[2], gm.Line):
            raise ValueError("unexpected T5 segment ordering")
        labels = ("lower_arc", "right_fillet", "upper_flat", "left_fillet")
    if len(labels) != len(contour) or len(set(labels)) != len(labels):
        raise ValueError("invalid study segment labels")
    region = physics["sampling"]["region"]
    maxima = {name: None for name in ("fine", "coarse", "refined", *labels)}
    n = coarse_n = 0
    def update(key, field, x, y):
        if maxima[key] is None or field > maxima[key]["E_kV_mm"]:
            maxima[key] = {"E_kV_mm": field, "x_mm": x, "y_mm": y}
    with out_path.open() as f:
        for line in f:
            p = line.split()
            if not p or p[0] != "p":
                continue
            if len(p) != 6:
                raise ValueError("invalid field sample")
            x, y, v, ex, ey = map(float, p[1:])
            if not all(map(math.isfinite, (x, y, v, ex, ey))):
                raise ValueError("nonfinite field sample")
            if n >= len(expected_points) or any(abs(a-b) > 1e-5 for a,b in zip((x,y),expected_points[n])):
                raise ValueError("sample coordinates/order do not match requested lattice")
            n += 1
            field = math.hypot(ex, ey) / 1e6
            update("refined", field, x, y)
            if lattice_member(x, y, region, FINE_PITCH):
                update("fine", field, x, y)
                update(classify_segment((x,y), contour, labels), field, x, y)
            if lattice_member(x, y, region, COARSE_PITCH):
                coarse_n += 1
                update("coarse", field, x, y)
    if n != len(expected_points) or not coarse_n or any(v is None for v in maxima.values()):
        raise ValueError("incomplete diagnostic sampling")
    return maxima, n, coarse_n


def solve_level(d, geo, ph, mesh, env, timeout, points):
    tag = "solve"
    base = d / tag
    if env["mode"] != "windows":
        raise RuntimeError("this study uses native Windows FEMM; no pseudo results accepted")
    d.mkdir(parents=True, exist_ok=True)
    (d / "solve.points.txt").write_text("".join(f"{x:.6f} {y:.6f}\n" for x,y in points))
    paths = {"fee": str(base.with_suffix(".fee")), "points": str(d / "solve.points.txt"),
             "result": str(d / "solve.out.txt")}
    script = femm_lua.lua_script(geo, ph, mesh, paths)
    lua = d / "solve.lua"
    lua.write_text(script, encoding="utf-8")
    out = d / "solve.out.txt"
    out.unlink(missing_ok=True)
    t0 = time.monotonic()
    with (d / "solve.log").open("w", encoding="utf-8") as log:
        proc = subprocess.run([env["femm_exe"], "-lua-script=" + str(lua), "-windowhide"],
                              stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
    seconds = time.monotonic() - t0
    if proc.returncode != 0:
        raise RuntimeError(f"FEMM returned {proc.returncode}")
    res = femm_runner.parse_output(str(out), ph)
    res.update(physical=True, n_sample_points=len(points), seconds=seconds)
    validate_solve(ph, res)
    maxima, n, coarse_n = diagnostic(out, geo, ph, points)
    E = maxima["fine"]["E_kV_mm"]
    E_coarse = maxima["coarse"]["E_kV_mm"]
    E_refined = maxima["refined"]["E_kV_mm"]
    if not math.isclose(E_refined, res["max_E_kV_per_mm"], rel_tol=1e-12):
        raise ValueError("field readback mismatch")
    U0 = ph["conductors"]["strip_conductor"]["potential_V"]
    C = res["conductors"]["strip_conductor"]["Q_C"] / U0
    U = U0 * E_LIMIT / E
    return {"physical": True, "mesh": mesh, "elements": res["elements"],
            "nodes": res["nodes"], "seconds": seconds, "E0_kV_mm": E,
            "E0_at_mm": [maxima["fine"]["x_mm"], maxima["fine"]["y_mm"]], "E0_coarse_kV_mm": E_coarse,
            "sampling_pitch_mm": ph["sampling"]["step_mm"],
            "E0_refined_kV_mm": E_refined,
            "E0_refined_at_mm": res["max_E_at"],
            "refined_sample_rel_change": abs(E_refined-E)/E_refined,
            "sample_rel_change": abs(E-E_coarse)/E, "sample_count": n,
            "coarse_sample_count": coarse_n, "maxima_by_nearest_segment": maxima,
            "C_pF_m": C*1e12, "U_allow_kV": U/1000,
            "W_mJ_m": 0.5*C*U**2*1000, "controls_V": res["controls"]}


def run_case(root, r, R, timeout, refine=False):
    env = femm_runner.check_environment()
    if env["mode"] != "windows" or not env["physical"]:
        raise RuntimeError("physical native Windows FEMM required")
    geo, ph = prepare(r, R)
    root = root.resolve() / tag_of(r, R)
    root.mkdir(parents=True, exist_ok=True)
    recipe = {"geometry": geo, "physics": ph, "r_mm": r, "R_mm": R,
              "meshes": mesh_levels(), "refine_finest": refine, "source_hashes": digest_sources(env["femm_exe"]),
              "git_sha": os.environ.get("GITHUB_SHA", "local")}
    if (root / "recipe.json").exists():
        raise FileExistsError("use a fresh output directory")
    atomic_json(root / "recipe.json", recipe)
    points = femm_lua.sampling_points(geo, ph)
    for mesh in mesh_levels():
        d = root / f"L{mesh['level']}"
        d.mkdir(parents=True, exist_ok=False)
        active = ph
        active_points = points
        if refine and mesh["level"] == 4:
            active = json.loads(json.dumps(ph))
            active["sampling"]["step_mm"] = REFINED_PITCH
            active_points = refined_points(geo, active, points)
        row = solve_level(d, geo, active, mesh, env, timeout, active_points)
        row.update(r_mm=r, R_mm=R, git_sha=recipe["git_sha"])
        atomic_json(d / "row.json", row)
        print(json.dumps({k: v for k,v in row.items() if k != "maxima_by_nearest_segment"}), flush=True)


def summarize(root, series):
    expected = {(r,R,i) for r,R in cases(series) for i in range(1,5)}
    found = {}
    for p in sorted(root.rglob("row.json")):
        row = json.loads(p.read_text())
        key = (row["r_mm"], row["R_mm"], row["mesh"]["level"])
        if key not in expected or key in found or row["physical"] is not True:
            raise ValueError(f"unexpected, duplicate or nonphysical row: {p}")
        if row["mesh"] != mesh_levels()[key[2]-1]:
            raise ValueError(f"mesh settings mismatch: {p}")
        if series == "full" and key[0] == 1 and key[2] == 4 and row.get("sampling_pitch_mm") != REFINED_PITCH:
            raise ValueError(f"missing 0.025 mm refinement: {p}")
        found[key] = row
    missing = sorted(expected - found.keys())
    root.mkdir(parents=True, exist_ok=True)
    columns = ["r_mm","R_mm","level","target_elements","elements","nodes","seconds",
               "E0_kV_mm","E0_coarse_kV_mm","sample_rel_change","E0_x_mm","E0_y_mm",
               "sampling_pitch_mm","E0_refined_kV_mm","refined_sample_rel_change","E0_refined_x_mm","E0_refined_y_mm",
               "C_pF_m","U_allow_kV","W_mJ_m","lower_arc","upper_flat","right_fillet","left_fillet",
               "mesh_rel_change_E","mesh_rel_change_C","git_sha"]
    with (root/"summary.csv").open("w",newline="",encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns)
        w.writeheader()
        for (r,R,i), row in sorted(found.items()):
            rec = {k:row[k] for k in columns if k in row}
            rec.update(level=i,target_elements=row["mesh"]["target_elements"],
                       E0_x_mm=row["E0_at_mm"][0],E0_y_mm=row["E0_at_mm"][1])
            if "E0_refined_at_mm" in row:
                rec.update(E0_refined_x_mm=row["E0_refined_at_mm"][0], E0_refined_y_mm=row["E0_refined_at_mm"][1])
            for seg in ("lower_arc","upper_flat","right_fillet","left_fillet"):
                rec[seg]=row["maxima_by_nearest_segment"][seg]["E_kV_mm"]
            prev=found.get((r,R,i-1))
            if prev:
                for key, field in (("mesh_rel_change_E","E0_kV_mm"),("mesh_rel_change_C","C_pF_m")):
                    rec[key]=abs(row[field]-prev[field])/row[field]
            w.writerow(rec)
    sha_set = {row["git_sha"] for row in found.values()}
    if len(sha_set) > 1:
        raise ValueError("mixed source commits")
    report = {"series":series,"expected":len(expected),"completed":len(found),
              "missing":missing,"complete":not missing,"source_commits":sorted(sha_set),
              "note":"Completeness is not proof of mesh convergence. Segment maxima are sampled in air and attributed by nearest analytic conductor segment."}
    atomic_json(root/"summary.json",report)
    print(json.dumps(report),flush=True)
    if missing:
        raise SystemExit(1)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    sub=ap.add_subparsers(dest="cmd",required=True)
    plan=sub.add_parser("plan")
    plan.add_argument("--series",choices=("pilot","full"),default="pilot")
    run=sub.add_parser("run")
    run.add_argument("--r",type=int,choices=RADII,required=True)
    run.add_argument("--R",type=int,choices=FULL_R,required=True)
    run.add_argument("--out",type=Path,required=True)
    run.add_argument("--timeout",type=int,default=1800)
    run.add_argument("--refine-finest", action="store_true", help="sample L4 at 0.025 mm; preserve the 0.05 mm maximum")
    summary=sub.add_parser("summary")
    summary.add_argument("--series",choices=("pilot","full"),required=True)
    summary.add_argument("--out",type=Path,required=True)
    a=ap.parse_args()
    if a.cmd=="plan":
        print(json.dumps(workflow_matrix(a.series)))
    elif a.cmd=="run":
        run_case(a.out,a.r,a.R,a.timeout,a.refine_finest)
    else:
        summarize(a.out,a.series)


if __name__=="__main__":
    main()
