#!/usr/bin/env python3
"""Render complete T5 response surfaces and the cross-section of a chosen grid node."""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

from reference_grids import T5_RADII, T5_SWEEPS, inputs
from summarize_reference_grids import load

import geomodel as gm
import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt
import numpy as np


def save(fig, folder, name):
    for ext in ("png", "svg"):
        fig.savefig(folder / f"{name}.{ext}", dpi=300, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def plot_surfaces(out, rows):
    R, r = np.meshgrid(T5_SWEEPS, T5_RADII)
    shape = R.shape
    fig = plt.figure(figsize=(10.5, 4.4), layout="constrained")
    for j, (key, title, cmap) in enumerate((
        ("W_mJ_m", "Погонная энергия, мДж/м", "viridis"),
        ("U_allow_kV", "Допустимое напряжение, кВ", "cividis"),
    ), 1):
        z = np.array([row[key] for row in rows]).reshape(shape)
        ax = fig.add_subplot(1, 2, j, projection="3d")
        surface = ax.plot_surface(R, r, z, cmap=cmap, rcount=shape[0], ccount=shape[1],
                                  linewidth=.25, edgecolor=(1, 1, 1, .28), antialiased=True)
        ax.set(xlabel=r"$R$, мм", ylabel=r"$r$, мм", title=title,
               xticks=(30, 60, 90, 120, 150, 180), yticks=(1, 5, 9, 13, 17))
        ax.view_init(elev=27, azim=-127)
        ax.set_box_aspect((1.15, 1, .72))
        fig.colorbar(surface, ax=ax, fraction=.034, shrink=.62, pad=.02)
    save(fig, out, "T5-surfaces-L3")


def plot_geometry(out, r, R):
    geo, _ = inputs("T5", r, R)
    cs = gm.objects_contours(geo)
    _, bottom, _, top = gm.bbox(cs["strip_conductor"])
    _, upper_face, _, _ = gm.bbox(cs["ground_plane_top"])
    _, _, _, lower_face = gm.bbox(cs["ground_plane_bottom"])
    fig, ax = plt.subplots(figsize=(8, 4.6), layout="constrained")
    for oid, ring in cs.items():
        if oid == "air_region":
            continue
        pts = [pt for s in ring for pt in gm.seg_points(s, step=.12)[:-1]]
        x, y = zip(*pts)
        style = {"facecolor": "#1f718d", "edgecolor": "#0d495e"} if oid == "strip_conductor" else {
            "facecolor": "#b9c3ca", "edgecolor": "#566777"}
        ax.fill(x, y, linewidth=.9, zorder=2, **style)
    for y0, y1 in ((lower_face, bottom), (top, upper_face)):
        ax.annotate("", (0, y1), (0, y0), arrowprops=dict(arrowstyle="<->", color="#182c3a", lw=.9,
                                                        shrinkA=0, shrinkB=0))
        ax.text(2, (y0 + y1) / 2, "6 мм", va="center", color="#182c3a", fontsize=9)
    ax.set(aspect="equal", xlim=(-54, 54), ylim=(lower_face - 12, upper_face + 12),
           xlabel=r"$x$, мм", ylabel=r"$y$, мм",
           title=fr"Сечение электрода: $r={r:g}$ мм, $R={R:g}$ мм")
    ax.grid(alpha=.18)
    save(fig, out, f"T5-electrode-r{r:g}-R{R:g}")


def load_csv(path, pairs):
    values = {}
    with path.open(newline="") as stream:
        for row in csv.DictReader(stream):
            pair = (int(row["r_mm"]), int(row["R_mm"]))
            if pair in values:
                raise ValueError(f"Duplicate T5 radius pair: {pair}")
            values[pair] = {"W_mJ_m": float(row["W_mJ_m_fine"]), "U_allow_kV": float(row["U_allow_kV"])}
    if values.keys() != set(pairs):
        raise ValueError("T5.csv must contain each of the 288 radius pairs exactly once")
    return [values[pair] for pair in pairs]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("run", type=Path)
    ap.add_argument("--r", type=int)
    ap.add_argument("--R", type=int)
    ap.add_argument("--from-csv", action="store_true", help="read the L3 grid from T5.csv")
    ap.add_argument("--output-dir", type=Path, help="default: RUN/figures")
    a = ap.parse_args()
    if (a.r is None) != (a.R is None):
        ap.error("specify both --r and --R to select a geometry")
    if a.r is not None and (a.r not in T5_RADII or a.R not in T5_SWEEPS):
        ap.error("selected geometry is not in the reference grid")
    pairs = [(r, R) for r in T5_RADII for R in T5_SWEEPS]
    if a.from_csv:
        fine = load_csv(a.run / "T5.csv", pairs)
    else:
        done = load(a.run, "T5", pairs)
        if len(done) != len(pairs):
            ap.error(f"incomplete physical grid: {len(done)}/{len(pairs)}")
        fine = [row["levels"][-1] for row in done]
    images = a.output_dir if a.output_dir is not None else a.run / "figures"
    images.mkdir(parents=True, exist_ok=True)
    plot_surfaces(images, fine)
    if a.r is not None:
        plot_geometry(images, a.r, a.R)
    print(images)


if __name__ == "__main__":
    main()
