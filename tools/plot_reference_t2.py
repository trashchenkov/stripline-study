#!/usr/bin/env python3
"""Plot the complete T2 sweep and the refined threshold comparison as SVG."""

import argparse
import csv
import html
import json
from decimal import Decimal
from pathlib import Path


RADII = [Decimal("4.00") + Decimal("0.05") * i for i in range(17)]
NEAR = (Decimal("4.30"), Decimal("4.35"))
LIMIT = Decimal("2.20")
BLUE, GOLD, RED = "#176582", "#8d5b13", "#99443e"
INK, LIGHT = "#222c35", "#dbe2e9"


def load_reference(run, from_csv=False):
    with (run / "T2.csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    values = sorted(
        (Decimal(row["r_mm"]), Decimal(row["E0_kV_mm_fine"])) for row in rows
    )
    if [r for r, _ in values] != RADII:
        raise ValueError("T2.csv must contain each of the 17 radii exactly once")
    if from_csv:
        with (run / "T2-refinements.csv").open(newline="") as stream:
            rows = list(csv.DictReader(stream))
    else:
        rows = [json.loads(path.read_text(), parse_float=Decimal)
                for path in (run / "refined" / "T2").glob("*/L*_step0.05/row.json")]
    refine = {}
    for row in rows:
        key = (Decimal(row["r_mm"]), int(row["level"]))
        pitch = Decimal(row["sampling_step_mm"])
        if from_csv and pitch != Decimal("0.05"):
            continue
        if key[0] in NEAR and key[1] in (5, 6):
            if key in refine or pitch != Decimal("0.05") or (not from_csv and not row["physical"]):
                raise ValueError(f"Unexpected refined measurement: radius {key[0]}, level {key[1]}")
            refine[key] = Decimal(row["E0_kV_mm"])
    if set(refine) != {(r, k) for r in NEAR for k in (5, 6)}:
        raise ValueError("Expected both refined field values for both radii")
    return values, refine


def svg_plot(values, refine):
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="470" viewBox="0 0 1280 470" role="img">',
           '<title>Задача T2: максимум напряжённости поля и проверка порога</title>',
           '<desc>Слева 17 радиусов на уровне 4. Справа значения на уровнях 5 и 6 для 4,30 и 4,35 мм.</desc>',
           '<rect width="1280" height="470" fill="white"/>',
           f'<g fill="{INK}" font-family="Arial, DejaVu Sans, sans-serif">']

    def label(x, y, value, size=17, anchor="middle", extra=""):
        out.append(
            f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" {extra}>'
            f'{html.escape(value)}</text>'
        )

    def line(x0, y0, x1, y1, color, width=1, dash=""):
        dashed = f' stroke-dasharray="{dash}"' if dash else ""
        out.append(f'<line x1="{x0}" y1="{y0}" x2="{x1}" y2="{y1}" '
                   f'stroke="{color}" stroke-width="{width}"{dashed}/>')

    def circle(x, y, radius, fill, stroke, extra=""):
        out.append(f'<circle cx="{x}" cy="{y}" r="{radius}" fill="{fill}" '
                   f'stroke="{stroke}" stroke-width="2" {extra}/>')

    def diamond(x, y, radius, extra=""):
        out.append(f'<path d="M {x} {y-radius} L {x+radius} {y} {x} {y+radius} '
                   f'{x-radius} {y} Z" fill="{GOLD}" stroke="white" stroke-width="1" {extra}/>')

    def fmt(value, n):
        return f"{value:.{n}f}".replace(".", ",")

    def scale(v, lo, hi, a, b):
        return round(a + (b - a) * float((v - lo) / (hi - lo)), 3)

    top, bottom = 86, 356

    def axes(left, right, low, high, ticks, decimals):
        def y(value):
            return scale(value, low, high, bottom, top)

        for t in ticks:
            yy = y(t)
            line(left, yy, right, yy, LIGHT)
            line(left - 5, yy, left, yy, INK)
            label(left - 9, yy + 6, fmt(t, decimals), anchor="end")
        line(left, top, left, bottom, INK, 1.4)
        line(left, bottom, right, bottom, INK, 1.4)
        line(left, y(LIMIT), right, y(LIMIT), RED, 2, "8 5")
        label(left, 69, "Максимум поля, кВ/мм", 18, "start")
        label((left + right) / 2, 412, "Радиус скругления r, мм", 19)
        return y

    def tick_x(x, value):
        line(x, bottom, x, bottom + 5, INK)
        label(x, bottom + 25, fmt(value, 2))

    label(94, 31, "а) Все 17 радиусов", 23, "start", 'font-weight="bold"')
    label(840, 31, "б) Уточнение у порога", 23, "start", 'font-weight="bold"')
    left_y = axes(94, 700, Decimal("2.12"), Decimal("2.245"),
                  [Decimal("2.12") + Decimal("0.02") * i for i in range(7)], 2)

    def left_x(r):
        return scale(r, Decimal("3.98"), Decimal("4.82"), 94, 700)

    for r in RADII[::2]:
        tick_x(left_x(r), r)
    points = " ".join(f"{left_x(r)},{left_y(e)}" for r, e in values)
    out.append(f'<polyline points="{points}" fill="none" stroke="{BLUE}" '
               'stroke-opacity="0.65" stroke-width="1.8"/>')
    for r, e in values:
        circle(left_x(r), left_y(e), 4.4, BLUE, "white",
               f'data-level="4" data-r="{r}" data-e="{e}"')

    right_y = axes(840, 1246, Decimal("2.196"), Decimal("2.202"),
                   [Decimal("2.196") + Decimal("0.001") * i for i in range(7)], 3)
    for r, x in zip(NEAR, (950, 1136)):
        tick_x(x, r)
        line(x, right_y(refine[r, 5]), x, right_y(refine[r, 6]), LIGHT, 2)
        for level in (5, 6):
            value = refine[r, level]
            extra = f'data-level="{level}" data-r="{r}" data-e="{value}"'
            if level == 5:
                circle(x, right_y(value), 8, "white", BLUE, extra)
            else:
                diamond(x, right_y(value), 5.2, extra)

    circle(141, 447, 4.4, BLUE, "white")
    label(153, 453, "Уровень 4", 17, "start")
    line(292, 447, 324, 447, RED, 2, "8 5")
    label(334, 453, "Порог 2,20 кВ/мм", 17, "start")
    circle(934, 447, 7.2, "white", BLUE)
    label(950, 453, "Уровень 5", 17, "start")
    diamond(1081, 447, 5.2)
    label(1095, 453, "Уровень 6", 17, "start")

    return "\n".join(out + ["</g>", "</svg>", ""])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--from-csv", action="store_true", help="read refinements from T2-refinements.csv")
    args = parser.parse_args()
    values, refine = load_reference(args.run, args.from_csv)
    args.output.write_text(svg_plot(values, refine), encoding="utf-8")


if __name__ == "__main__":
    main()
