#!/usr/bin/env python3
"""Symmetric two-arc T5 study; independent of published v8 datasets."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path

import mesh_convergence_study as m
from run_variant import A, Y_APEX, GAP

DOUBLE_LABELS = ("lower_arc", "right_fillet", "upper_arc", "left_fillet")
RECT_LABELS = ("bottom_left_fillet", "lower_flat", "bottom_right_fillet", "right_flat",
               "top_right_fillet", "upper_flat", "top_left_fillet", "left_flat")
BASELINE_R = 120


def two_arc(r, R):
    """Width 2A, lower apex Y_APEX; mirror around the two fillet centers.

    The four circles have tangent joins; the side fillets share the same
    radius r as the existing T5. R > A, 0 < r < A ensures positive sweeps.
    """
    if not (0 < r < A < R):
        raise ValueError("require 0 < r < A < R")
    a = math.asin((A-r)/(R-r))
    cy = Y_APEX + R
    fy = cy - math.sqrt((R-r)**2-(A-r)**2)
    upper_cy = 2*fy-cy
    return [m.gm.Arc((0,cy),R,-math.pi/2-a,2*a),
            m.gm.Arc((A-r,fy),r,-math.pi/2+a,math.pi-2*a),
            m.gm.Arc((0,upper_cy),R,math.pi/2-a,2*a),
            m.gm.Arc((-(A-r),fy),r,math.pi/2+a,math.pi-2*a)]


def precise_svg_path(c):
    """Serialize the new analytic contour without the legacy 6-significant-digit loss."""
    def fmt(v):
        return f"{v:.12f}".rstrip("0").rstrip(".") or "0"
    def xy(p):
        return f"{fmt(p[0])},{fmt(-p[1])}"
    parts=["M"+xy(c[0].a)]
    for i,s in enumerate(c):
        end=c[0].a if i==len(c)-1 else s.b
        large=int(abs(s.sweep)>math.pi)
        sweep=int(s.sweep<0)
        parts.append(f"A{fmt(s.r)},{fmt(s.r)} 0 {large} {sweep} {xy(end)}")
    return " ".join(parts+["Z"])


def geometry_cases():
    return [("double",r,R) for r,R in m.cases("full")] + [
            ("rectangle",r,BASELINE_R) for r in m.RADII]


def workflow_matrix():
    return {"include":[{"shape":shape,"corner_mm":r,"arc_mm":R}
                       for shape,r,R in geometry_cases()]}


def conductor(geo):
    return next(o for o in geo["objects"] if o["id"]=="strip_conductor")


def dimensions(geo):
    objs = {o["id"]:o for o in geo["objects"]}
    c=m.gm.contour(objs["strip_conductor"])
    x0,y0,x1,y1=m.gm.bbox(c)
    return {"width_mm":x1-x0,"height_mm":y1-y0,"area_mm2":m.gm.area(c),
            "gap_bottom_mm":m.gm.contour_distance(c,m.gm.contour(objs["ground_plane_bottom"]))[0],
            "gap_top_mm":m.gm.contour_distance(c,m.gm.contour(objs["ground_plane_top"]))[0],
            "screen_separation_mm":objs["ground_plane_top"]["y0"]-objs["ground_plane_bottom"]["y1"]}


def prepare(shape,r,R):
    geo,ph=m.prepare(r,R)
    if shape=="single":
        return geo,ph
    if (shape,r,R) not in geometry_cases():
        raise ValueError("unsupported study geometry")
    c=two_arc(r,R)
    _,y0,_,y1=m.gm.bbox(c)
    obj=conductor(geo)
    obj.clear()
    if shape=="double":
        obj.update(id="strip_conductor",type="path",d=precise_svg_path(c))
        geo["study_segment_labels"]=list(DOUBLE_LABELS)
    else:
        # Same bounding box and 6 mm insulation gaps as double at R=120;
        # not equal conductor area, not the published T2 geometry.
        obj.update(id="strip_conductor",type="rounded_rect",x0=-A,x1=A,y0=y0,y1=y1,
                   radii=dict.fromkeys(m.gm.CORNERS,r))
        geo["study_segment_labels"]=list(RECT_LABELS)
    actual=m.gm.contour(obj)
    _,actual_y0,_,actual_y1=m.gm.bbox(actual)
    objs={o["id"]:o for o in geo["objects"]}
    top=actual_y1+GAP
    objs["ground_plane_top"].update(y0=top,y1=top+10)
    if objs["air_region"]["y1"]-top-10 < 10:
        raise ValueError("outer domain clearance insufficient")
    region=ph["sampling"]["region"]
    region["y1"]=round(region["y0"]+0.1*math.ceil((top-region["y0"])/0.1-1e-9),8)
    ph["control_points"]=[{"id":"gap_mid_bottom","x":0,"y":actual_y0-GAP/2},
                          {"id":"gap_mid_top","x":0,"y":actual_y1+GAP/2}]
    dims=dimensions(geo)
    if abs(dims["width_mm"]-40)>1e-3 or any(abs(dims[k]-GAP)>1e-3 for k in ("gap_top_mm","gap_bottom_mm")):
        raise ValueError(f"study width or gap changed: {shape=} {r=} {R=} {dims=}")
    return geo,ph


def run_case(root,shape,r,R,timeout):
    env=m.femm_runner.check_environment()
    if env["mode"]!="windows" or not env["physical"]:
        raise RuntimeError("physical native Windows FEMM required")
    geo,ph=prepare(shape,r,R)
    root=root.resolve()/f"{shape}_{m.tag_of(r,R)}"
    root.mkdir(parents=True,exist_ok=True)
    if (root/"recipe.json").exists():
        raise FileExistsError("use a fresh output directory")
    dims=dimensions(geo)
    meshes=m.mesh_levels()[-2:]
    hashes=m.digest_sources(env["femm_exe"])
    hashes[Path(__file__).name]=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    sha=os.environ.get("GITHUB_SHA","local")
    m.atomic_json(root/"recipe.json",{"shape":shape,"r_mm":r,"R_mm":R,"geometry":geo,
                   "physics":ph,"meshes":meshes,"dimensions":dims,"source_hashes":hashes,
                   "git_sha":sha,"refine_finest":r==1})
    points=m.femm_lua.sampling_points(geo,ph)
    for mesh in meshes:
        d=root/f"L{mesh['level']}"
        d.mkdir(exist_ok=False)
        active=ph
        active_points=points
        if r==1 and mesh["level"]==4:
            active=json.loads(json.dumps(ph))
            active["sampling"]["step_mm"]=m.REFINED_PITCH
            active_points=m.refined_points(geo,active,points)
        row=m.solve_level(d,geo,active,mesh,env,timeout,active_points)
        row.update(shape=shape,r_mm=r,R_mm=R,git_sha=sha,**dims)
        m.atomic_json(d/"row.json",row)
        print(json.dumps({k:v for k,v in row.items() if k!="maxima_by_nearest_segment"}),flush=True)


def summarize(root,source_csv,source_report):
    source=json.loads(source_report.read_text())
    if source.get("series")!="full" or source.get("complete") is not True or source.get("completed")!=192:
        raise ValueError("complete full T5 mesh series required")
    with source_csv.open(encoding="utf-8",newline="") as f:
        single={(int(row["r_mm"]),int(row["R_mm"]),int(row["level"])):row
                for row in csv.DictReader(f)}
    if len(single)!=192:
        raise ValueError("incorrect source grid")
    expected={(shape,r,R,i) for shape,r,R in geometry_cases() for i in (3,4)}
    rows={}
    for path in sorted(root.rglob("row.json")):
        row=json.loads(path.read_text())
        key=(row["shape"],row["r_mm"],row["R_mm"],row["mesh"]["level"])
        if key not in expected or key in rows or row["physical"] is not True:
            raise ValueError(f"unexpected, duplicate or nonphysical row: {path}")
        if row["git_sha"] not in source["source_commits"] or row["mesh"]!=m.mesh_levels()[key[3]-1]:
            raise ValueError("source commit or mesh mismatch")
        if key[1]==1 and key[3]==4 and row.get("sampling_pitch_mm")!=m.REFINED_PITCH:
            raise ValueError("missing refined sampling")
        rows[key]=row
    missing=sorted(expected-rows.keys())
    root.mkdir(parents=True,exist_ok=True)
    fields=["shape","r_mm","R_mm","level","elements","seconds","E0_kV_mm",
            "E0_refined_kV_mm","sampling_pitch_mm","sample_rel_change","refined_sample_rel_change",
            "C_pF_m","U_allow_kV","W_mJ_m","width_mm","height_mm","area_mm2",
            "gap_bottom_mm","gap_top_mm","screen_separation_mm","E0_x_mm","E0_y_mm",
            "mesh_rel_change_E","mesh_rel_change_C","lower_arc","upper_arc","lower_flat","upper_flat",
            "right_fillet","left_fillet","bottom_left_fillet","bottom_right_fillet","top_left_fillet",
            "top_right_fillet","left_flat","right_flat","git_sha"]
    with (root/"geometry.csv").open("w",encoding="utf-8",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=fields)
        writer.writeheader()
        for (shape,r,R,i),row in sorted(rows.items()):
            rec={k:row[k] for k in fields if k in row}
            rec.update(level=i,E0_x_mm=row["E0_at_mm"][0],E0_y_mm=row["E0_at_mm"][1])
            for seg,maximum in row["maxima_by_nearest_segment"].items():
                if seg in fields:
                    rec[seg]=maximum["E_kV_mm"]
            prev=rows.get((shape,r,R,i-1))
            if prev:
                for k,v in (("mesh_rel_change_E","E0_kV_mm"),("mesh_rel_change_C","C_pF_m")):
                    rec[k]=abs(row[v]-prev[v])/row[v]
            writer.writerow(rec)
    quantities=("E0_kV_mm","C_pF_m","U_allow_kV","W_mJ_m","area_mm2","height_mm")
    fields=["shape","reference_shape","r_mm","R_mm","mesh_rel_change_E","reference_mesh_rel_change_E"]
    for name in quantities:
        fields.extend((name,"reference_"+name,"delta_pct_"+name))
    fields.extend(("matched_fine_E_kV_mm","reference_matched_fine_E_kV_mm","fine_sampling_pitch_mm"))
    with (root/"comparison.csv").open("w",encoding="utf-8",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=fields)
        writer.writeheader()
        for (shape,r,R,i),row in sorted(rows.items()):
            if i!=4 or (shape,r,R,3) not in rows:
                continue
            if shape=="rectangle":
                ref=rows.get(("double",r,R,4))
                prev=rows.get(("double",r,R,3))
                if ref is None or prev is None:
                    continue
                refshape="double"
            else:
                ref={**single[r,R,4],**dimensions(prepare("single",r,R)[0])}
                prev=single[r,R,3]
                refshape="single"
            result={"shape":shape,"reference_shape":refshape,"r_mm":r,"R_mm":R,
                    "mesh_rel_change_E":abs(row["E0_kV_mm"]-rows[shape,r,R,3]["E0_kV_mm"])/row["E0_kV_mm"],
                    "reference_mesh_rel_change_E":abs(float(ref["E0_kV_mm"])-float(prev["E0_kV_mm"]))/float(ref["E0_kV_mm"])}
            for name in quantities:
                value,baseline=float(row[name]),float(ref[name])
                result.update({name:value,"reference_"+name:baseline,"delta_pct_"+name:100*(value-baseline)/baseline})
            result.update(matched_fine_E_kV_mm=row["E0_refined_kV_mm"],
                          reference_matched_fine_E_kV_mm=float(ref["E0_refined_kV_mm"]),
                          fine_sampling_pitch_mm=row["sampling_pitch_mm"])
            if float(ref["sampling_pitch_mm"])!=row["sampling_pitch_mm"]:
                raise ValueError("comparison sampling pitch mismatch")
            writer.writerow(result)
    report={"expected":len(expected),"completed":len(rows),"missing":missing,
            "complete":not missing,"source_commits":source["source_commits"],
            "note":"Equal width and nearest insulation gaps; areas and screen separation vary. Rectangle is height-matched to double at R=120. Completeness is not convergence."}
    m.atomic_json(root/"geometry-summary.json",report)
    print(json.dumps(report),flush=True)
    if missing:
        raise SystemExit(1)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    sub=ap.add_subparsers(dest="cmd",required=True)
    sub.add_parser("plan")
    run=sub.add_parser("run")
    run.add_argument("--shape",choices=("double","rectangle"),required=True)
    run.add_argument("--r",type=int,choices=m.RADII,required=True)
    run.add_argument("--R",type=int,choices=m.FULL_R,required=True)
    run.add_argument("--out",type=Path,required=True)
    run.add_argument("--timeout",type=int,default=1800)
    s=sub.add_parser("summary")
    s.add_argument("--out",type=Path,required=True)
    s.add_argument("--source-csv",type=Path,required=True)
    s.add_argument("--source-report",type=Path,required=True)
    a=ap.parse_args()
    if a.cmd=="plan":
        print(json.dumps(workflow_matrix()))
    elif a.cmd=="run":
        run_case(a.out,a.shape,a.r,a.R,a.timeout)
    else:
        summarize(a.out,a.source_csv,a.source_report)

if __name__=="__main__":
    main()
