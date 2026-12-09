#!/usr/bin/env python3
"""Standalone HTML from the two complete or explicitly partial T5 CSV series."""
import argparse
import csv
import html
import json
import math
from pathlib import Path
import shutil

COLORS=("#2563eb","#d97706","#15803d","#7c3aed","#64748b")

def read_csv(p):
    with p.open(encoding="utf-8",newline="") as f:
        return list(csv.DictReader(f))

def plot(title, ylabel, series):
    W,H=730,380
    left,right,top,bottom=84,24,50,80
    pw,ph=W-left-right,H-top-bottom
    values=[y for _,pts in series for _,y in pts]
    if not values:
        return "<p>Нет данных.</p>"
    if not all(math.isfinite(y) for y in values):
        raise ValueError("non-finite chart data")
    lo,hi=min(values),max(values)
    pad=max((hi-lo)*0.1,abs(hi)*0.002,1e-8)
    lo=max(0,lo-pad); hi+=pad
    X=lambda x:left+(x-30)/150*pw
    Y=lambda y:top+(hi-y)/(hi-lo)*ph
    out=[f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{html.escape(title,quote=True)}">',
         '<rect width="100%" height="100%" fill="white"/>',
         '<g font-family="Arial,sans-serif" font-size="12" fill="#172033">',
         f'<text x="{left}" y="24" font-size="17" font-weight="bold">{html.escape(title)}</text>',
         f'<text x="{left}" y="40" fill="#526071">{html.escape(ylabel)}</text>']
    for i in range(6):
        v=lo+(hi-lo)*i/5
        y=Y(v)
        out.extend((f'<line x1="{left}" x2="{W-right}" y1="{y}" y2="{y}" stroke="#e2e8f0"/>',
                    f'<text x="{left-8}" y="{y+4}" text-anchor="end">{v:.5g}</text>'))
    for x in range(30,181,30):
        xx=X(x)
        out.extend((f'<line x1="{xx}" x2="{xx}" y1="{top}" y2="{top+ph}" stroke="#e2e8f0"/>',
                    f'<text x="{xx}" y="{top+ph+16}" text-anchor="middle">{x}</text>'))
    out.append(f'<text x="{left+pw/2}" y="{H-42}" text-anchor="middle">R, мм</text>')
    for i,(label,points) in enumerate(series):
        c=COLORS[i%len(COLORS)]
        pts=sorted(points)
        # Connect only adjacent points from the intended 10 mm grid.
        for (x,y),(nx,ny) in zip(pts,pts[1:]):
            if nx-x==10:
                out.append(f'<line x1="{X(x)}" y1="{Y(y)}" x2="{X(nx)}" y2="{Y(ny)}" stroke="{c}" stroke-width="1.7"/>')
        for x,y in pts:
            out.append(f'<circle cx="{X(x)}" cy="{Y(y)}" r="3.1" fill="{c}"><title>R={x}; {y:.8g}</title></circle>')
        xx=left+(i%3)*210; yy=H-25+(i//3)*15
        out.append(f'<circle cx="{xx}" cy="{yy-4}" r="4" fill="{c}"/><text x="{xx+10}" y="{yy}">{html.escape(label)}</text>')
    out.append("</g></svg>")
    return "".join(out)

def pts(rows,key):
    return [(int(x["R_mm"]),float(x[key])) for x in rows if x.get(key) not in (None,"")]

def render(mesh, geo, report, out):
    out.mkdir(parents=True,exist_ok=True)
    m=read_csv(mesh/"summary.csv")
    g=read_csv(geo/"geometry.csv")
    ms=json.loads((mesh/"summary.json").read_text())
    gs=json.loads((geo/"geometry-summary.json").read_text())
    if not (ms.get("complete") and gs.get("complete")):
        raise ValueError("report requires both complete series")
    for folder,src,dest in ((mesh,"summary.csv","mesh.csv"),(mesh,"summary.json","mesh-summary.json"),
                            (geo,"geometry.csv","geometry.csv"),(geo,"comparison.csv","comparison.csv"),
                            (geo,"geometry-summary.json","geometry-summary.json")):
        shutil.copyfile(folder/src,out/dest)
    h=['<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">',
       '<title>Т5 — численные эксперименты</title><style>body{max-width:1120px;margin:36px auto;padding:0 18px;font:16px/1.5 system-ui;color:#172033;background:#fafbfc}svg{width:100%;border:1px solid #dbe2ea;border-radius:6px}h1,h2,h3{line-height:1.2}table{border-collapse:collapse;width:100%;font-size:14px}td,th{padding:7px;text-align:right;border-bottom:1px solid #dbe2ea}th:first-child,td:first-child{text-align:left}a{color:#1454a0}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,500px),1fr));gap:16px}summary{cursor:pointer;font-weight:600}code{overflow-wrap:anywhere}</style>',
       '<h1>Т5 — сеточная сходимость и форма проводника</h1>',
       f'<p>Расчёты: {ms["completed"]} на исходной форме, {gs["completed"]} на новых формах. Источник: <code>{html.escape(", ".join(ms["source_commits"]))}</code>.</p>',
       '<p>Потенциал 10 кВ, ширина 40 мм, минимальные зазоры 6 мм. E — выборочный максимум в воздухе с отступом 0,05 мм, не точный максимум на поверхности. Сравнение форм не при равной площади металла. Допустимое напряжение и энергия в CSV вычислены по выборке 0,05 мм. На отдельных графиках используются одинаковые условия выборки 0,025 мм для r=1 на L4.</p>',
       '<p><a href="mesh.csv">Сеточная серия CSV</a> · <a href="geometry.csv">Геометрии CSV</a> · <a href="comparison.csv">Сравнение CSV</a></p>',
       '<h2>Сходимость исходной формы</h2><div class="grid">']
    for r in (1,4,14):
        h.append(plot(f"r = {r} мм: четыре сетки","E, кВ/мм",[(f"L{i}",pts([x for x in m if int(x["r_mm"])==r and int(x["level"])==i],"E0_kV_mm")) for i in range(1,5)]))
    h.append("</div><h2>Расположение максимума — L4</h2><div class='grid'>")
    for r in (1,4,14):
        subset=[x for x in m if int(x["r_mm"])==r and int(x["level"])==4]
        h.append(plot(f"r = {r} мм: исходная форма","E, кВ/мм",[(label,pts(subset,key)) for label,key in (("Нижняя дуга","lower_arc"),("Верхняя прямая","upper_flat"),("Правое скругление","right_fillet"),("Левое скругление","left_fillet"))]))
    h.append("</div><h2>Сравнение форм — L4</h2><div class='grid'>")
    for r in (1,4,14):
        orig=[x for x in m if int(x["r_mm"])==r and int(x["level"])==4]
        dbl=[x for x in g if x["shape"]=="double" and int(x["r_mm"])==r and int(x["level"])==4]
        rect=[x for x in g if x["shape"]=="rectangle" and int(x["r_mm"])==r and int(x["level"])==4]
        key="E0_refined_kV_mm" if r==1 else "E0_kV_mm"
        h.append(plot(f"r = {r} мм: максимум поля","E, кВ/мм; одинаковый шаг выборки",[(label,pts(rows,key)) for label,rows in (("Одна дуга",orig),("Две дуги",dbl),("Прямоугольник",rect))]))
        h.append(plot(f"r = {r} мм: погонная энергия","W, мДж/м; выборка 0,05 мм",[(label,pts(rows,"W_mJ_m")) for label,rows in (("Одна дуга",orig),("Две дуги",dbl),("Прямоугольник",rect))]))
    h.append("</div><h2>Сводные численные показатели</h2><p>Относительные изменения между L3 и L4 и чувствительность к шагу выборки — отдельные диагностические признаки. Полнота расчётов не доказывает сходимость.</p>")
    h.append("<table><thead><tr><th>Серия</th><th>Макс. ΔE L3–L4, %</th><th>Макс. ΔC L3–L4, %</th><th>Макс. ΔE 0,05–0,025, %</th></tr></thead><tbody>")
    for label,rows in (("Исходная",m),("Двусторонняя",[x for x in g if x["shape"]=="double"]),("Прямоугольная",[x for x in g if x["shape"]=="rectangle"])):
        fine=[x for x in rows if int(x["level"])==4]
        vals=[max(float(x[k])*100 for x in fine if x.get(k)) for k in ("mesh_rel_change_E","mesh_rel_change_C","refined_sample_rel_change")]
        h.append(f"<tr><td>{label}</td>"+ "".join(f"<td>{v:.4f}</td>" for v in vals)+"</tr>")
    h.append("</tbody></table></html>")
    (out/"index.html").write_text("\n".join(h),encoding="utf-8")

if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mesh",type=Path,required=True)
    ap.add_argument("--geometry",type=Path,required=True)
    ap.add_argument("--out",type=Path,required=True)
    a=ap.parse_args()
    render(a.mesh,a.geometry,None,a.out)
