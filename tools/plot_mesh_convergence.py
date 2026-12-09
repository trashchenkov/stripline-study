#!/usr/bin/env python3
"""Produce dependency-free SVG plots from the mesh-study summary CSV."""
import argparse
import csv
import html
import math
from pathlib import Path

COLORS = ("#64748b", "#2563eb", "#d97706", "#15803d")

def fmt(x):
    return f"{x:.5g}"

def make_plot(rows, r, kind, destination):
    W,H=760,420
    L,T,R,B=92,72,28,78
    pw,ph=W-L-R,H-T-B
    ys = "E0_kV_mm" if kind == "field" else "sample_rel_change"
    title = "Sampled maximum electric field" if kind == "field" else "Sensitivity to sampling pitch"
    ylabel = "E max [kV/mm]" if kind=="field" else "Relative change [%]"
    factor=1 if kind=="field" else 100
    data=[(float(d["R_mm"]),float(d[ys])*factor,int(d["level"])) for d in rows if float(d["r_mm"])==r and d.get(ys)]
    if not data:
        return
    if not all(math.isfinite(x) and math.isfinite(y) and 1<=i<=4 for x,y,i in data):
        raise ValueError("Invalid plot data")
    lo,hi=min(y for _,y,_ in data),max(y for _,y,_ in data)
    pad=max((hi-lo)*0.12,abs(hi)*0.002,1e-6)
    lo=max(0,lo-pad); hi+=pad
    if kind!="field":
        lo=0
    def xval(x): return L+(x-30)/150*pw
    def yval(y): return T+(hi-y)/(hi-lo)*ph
    parts=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">',
           '<rect width="100%" height="100%" fill="white"/>',
           '<g font-family="Arial,sans-serif" fill="#172033" font-size="13">',
           f'<text x="{L}" y="28" font-size="19" font-weight="bold">{html.escape(title)}; r = {r} mm</text>',
           f'<text x="{L}" y="48" fill="#64748b">FEMM T5; sampled points only; levels are mesh settings, not exact element counts</text>']
    for j in range(6):
        y=lo+(hi-lo)*j/5
        yy=yval(y)
        parts += [f'<line x1="{L}" x2="{W-R}" y1="{yy}" y2="{yy}" stroke="#e2e8f0"/>',
                  f'<text x="{L-8}" y="{yy+4}" text-anchor="end">{fmt(y)}</text>']
    for x in (30,60,90,120,150,180):
        xx=xval(x)
        parts += [f'<line x1="{xx}" x2="{xx}" y1="{T}" y2="{T+ph}" stroke="#e2e8f0"/>',
                  f'<text x="{xx}" y="{T+ph+18}" text-anchor="middle">{x}</text>']
    parts += [f'<path d="M{L} {T} V{T+ph} H{W-R}" stroke="#334155" fill="none"/>',
              f'<text x="{L+pw/2}" y="{H-35}" text-anchor="middle">Lower arc radius R [mm]</text>',
              f'<text transform="translate(18 {T+ph/2}) rotate(-90)" text-anchor="middle">{ylabel}</text>']
    for level,c in enumerate(COLORS,1):
        values=sorted((x,y) for x,y,i in data if i==level)
        # Do not interpolate missing runs; points retain their actual R values.
        if values:
            for x,y in values:
                parts.append(f'<circle cx="{xval(x)}" cy="{yval(y)}" r="4" fill="{c}" stroke="white" stroke-width="0.7"/>')
        xx=L+(level-1)*150
        parts += [f'<circle cx="{xx+5}" cy="{H-14}" r="4" fill="{c}"/>',
                  f'<text x="{xx+14}" y="{H-10}">Level {level}</text>']
    parts.append("</g></svg>")
    destination.write_text("\n".join(parts),encoding="utf-8")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("csv",type=Path)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    with a.csv.open(encoding="utf-8",newline="") as f:
        rows=list(csv.DictReader(f))
    a.out.mkdir(parents=True,exist_ok=True)
    for r in (1,4,14):
        for kind in ("field","sampling"):
            make_plot(rows,r,kind,a.out/f"r{r}-{kind}.svg")

if __name__=="__main__":
    main()
