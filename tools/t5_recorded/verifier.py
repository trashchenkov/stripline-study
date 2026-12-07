"""Host-side T5 verification; the private receipt ledger is never read in the executor."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import stat
import struct
import xml.etree.ElementTree as ET

GRID = {(r, R) for r in range(1, 19) for R in range(30, 181, 10)}
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
JSON_LIMIT = 8 * 1024 * 1024
PLOT_LIMIT = 16 * 1024 * 1024


def _read(out_fd, filename, limit):
    with os.fdopen(os.open(filename, FILE_FLAGS, dir_fd=out_fd), "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
            raise ValueError("expected a bounded, single-link regular file")
        data = f.read(limit + 1)
        if len(data) > limit:
            raise ValueError("output exceeded size limit")
        return data


def _unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate JSON key")
        result[k] = v
    return result


def _nonfinite(_):
    raise ValueError("non-finite JSON value")


def _load(out_fd, filename):
    return json.loads(_read(out_fd, filename, JSON_LIMIT), object_pairs_hook=_unique,
                      parse_constant=_nonfinite)


def _same(a, b):
    # Accept equivalent JSON numbers (1 and 1.0) but not booleans masquerading as numbers.
    if type(a) in (int, float) and type(b) in (int, float):
        return _finite(a) and _finite(b) and a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def _finite(x):
    try:
        return type(x) in (float, int) and math.isfinite(x)
    except OverflowError:
        return False


def _pair(row):
    if not isinstance(row, dict):
        return None
    k = (row.get("r_mm"), row.get("R_mm"))
    return k if all(_finite(x) for x in k) and k in GRID else None


def _pairs(rows):
    if not isinstance(rows, list) or not rows:
        return None
    mapped = {}
    for row in rows:
        k = _pair(row)
        if k is None or k in mapped:
            return None
        mapped[k] = row
    return mapped


def _physical_level(level, number):
    if not isinstance(level, dict) or type(level.get("level")) is not int or level["level"] != number:
        return False
    E, C, U, W, seconds = (level.get(k) for k in
                          ("E0_kV_mm", "C_pF_m", "U_allow_kV", "W_mJ_m", "seconds"))
    cells = level.get("elements")
    if not (all(_finite(x) and x > 0 for x in (E, C, U, W))
            and (seconds is None or (_finite(seconds) and seconds >= 0))
            and type(cells) is int and cells > 0):
        return False
    # E is in kV/mm, C in pF/m, U in kV and W in mJ/m.
    try:
        return (math.isclose(U, 40 / E, rel_tol=1e-8)
                and math.isclose(W, 0.5e-3 * C * U ** 2, rel_tol=1e-8))
    except (OverflowError, ZeroDivisionError):
        return False


def _receipt(row, receipts, levels, pitch):
    token = row.get("receipt")
    trusted = receipts.get(token) if isinstance(token, str) else None
    if not isinstance(trusted, dict) or trusted.get("receipt") != token or token == "":
        return False
    if not _same({k: row[k] for k in trusted if k in row}, trusted):
        return False
    evidence = trusted.get("levels")
    geometry = trusted.get("geometry")
    return (trusted.get("physical") is True and trusted.get("sampling_step_mm") == pitch
            and isinstance(geometry, dict) and geometry.get("units") == "mm"
            and isinstance(geometry.get("objects"), list) and bool(geometry["objects"])
            and isinstance(evidence, list) and len(evidence) == len(levels)
            and all(_physical_level(level, n) for level, n in zip(evidence, levels)))


def _order(mapped, index):
    return sorted(mapped, key=lambda k: (-mapped[k]["levels"][index]["W_mJ_m"], *k))


def _plot(out_fd):
    for name in ("surface.png", "surface.svg"):
        try:
            raw = _read(out_fd, name, PLOT_LIMIT)
            if name.endswith(".png"):
                if (len(raw) > 32 and raw[:16] == b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"
                        and all(struct.unpack(">II", raw[16:24])) and b"IEND" in raw[-12:]):
                    return True
            elif b"<!DOCTYPE" not in raw.upper() and b"<!ENTITY" not in raw.upper():
                root = ET.fromstring(raw)
                if (root.tag in ("svg", "{http://www.w3.org/2000/svg}svg")
                        and any(x.tag.rsplit("}", 1)[-1] in ("path", "rect", "polygon", "image")
                                for x in root.iter() if isinstance(x.tag, str))):
                    return True
        except (OSError, ValueError, ET.ParseError, LookupError, RecursionError):
            pass
    return False


def verify(workspace: Path, receipts: dict[str, dict]) -> dict:
    """Validate the artifact contract and recompute receipt energy and rank; leave interpretation manual."""
    report = {"passed": False, "checks": [], "issues": [], "grid_rows": 0, "refined_rows": 0}

    def check(key, status, message):
        report["checks"].append({"id": key, "status": status, "message": message})
        if status == "fail":
            report["issues"].append(message)

    def condition(key, ok, good, bad):
        check(key, "pass" if ok else "fail", good if ok else bad)

    try:
        ws_fd = os.open(workspace, DIR_FLAGS)
        try:
            out_fd = os.open("out", DIR_FLAGS, dir_fd=ws_fd)
        finally:
            os.close(ws_fd)
    except OSError:
        check("outputs", "fail", "Требуется обычный каталог out с файлами результатов.")
        return report

    artifacts = {}
    unreadable = []
    try:
        for name in ("variants.json", "refinements.json", "result.json", "geometry.json"):
            try:
                artifacts[name] = _load(out_fd, name)
            except (OSError, ValueError, RecursionError):
                unreadable.append(name)
        plot_present = _plot(out_fd)
    finally:
        os.close(out_fd)

    condition("outputs", not unreadable, "Четыре файла результата читаются.",
              "Не читаются требуемые файлы: " + ", ".join(unreadable))
    base = _pairs(artifacts.get("variants.json"))
    refined = _pairs(artifacts.get("refinements.json"))
    report["grid_rows"] = len(base or {})
    report["refined_rows"] = len(refined or {})
    full_grid = base is not None and base.keys() == GRID
    condition("grid", full_grid, "Покрыта полная сетка: 288 уникальных пар.",
              f"Нужны 288 уникальных пар заданной сетки; читаемых уникальных пар: {report['grid_rows']}.")
    base_ok = full_grid and all(_receipt(row, receipts, (2, 3), 0.1) for row in base.values())
    if full_grid:
        condition("baseline_physical", base_ok, "Все пары подтверждены физическими расчётами FEMM L2/L3.",
                  "Не все строки L2/L3 совпадают с квитанциями FEMM этой сессии или прошли проверку E₀, C′, U и W′.")
    refined_ok = refined is not None and all(_receipt(row, receipts, (4, 5), 0.05) for row in refined.values())
    condition("refined_physical", refined_ok, "Уточнения подтверждены квитанциями L4/L5.",
              "Нужен набор уникальных уточнений, подтверждённых квитанциями FEMM L4/L5 этой сессии.")

    if base_ok:
        order = _order(base, 1)
        ranked = all(type(base[k].get("rank")) is int and base[k]["rank"] == rank
                     for rank, k in enumerate(order, 1))
        condition("ranking", ranked, "Ранги соответствуют энергии L3.",
                  "Ранжируйте все пары по убыванию энергии L3, затем по возрастанию r и R для равных энергий.")
        if refined_ok:
            required = {*order[:2], _order(base, 0)[0]}
            condition("refinement_coverage", required.issubset(refined),
                      "Лидер L2 и первые две пары L3 уточнены.",
                      "Уточните лидера L2 и обе первые пары L3; одинаковую пару можно уточнить один раз.")

    result = artifacts.get("result.json")
    chosen = _pair(result.get("chosen")) if isinstance(result, dict) else None
    rationale = result.get("optimum_rationale") if isinstance(result, dict) else None
    chosen_ok = refined_ok and chosen in refined and isinstance(rationale, str) and bool(rationale.strip())
    condition("reported_optimum", chosen_ok, "Указана уточнённая пара и приведено обоснование.",
              "В result.json нужны chosen с уточнённой парой и непустое optimum_rationale.")
    geometry_ok = chosen_ok and _same(artifacts.get("geometry.json"), refined[chosen]["geometry"])
    condition("geometry", geometry_ok, "Сдана геометрия выбранной пары без изменений.",
              "Сохраните в geometry.json поле geometry из квитанции выбранной пары.")
    condition("plot", plot_present, "Файл графика распознан.",
              "Сохраните читаемый график out/surface.svg или out/surface.png.")

    if chosen_ok:
        check("interpretation", "manual", "Проверить, что рассмотрены численная чувствительность, близкие конкуренты и физическое ограничение роста энергии; нет вывода о непрерывном оптимуме.")
    if plot_present:
        check("plot_content", "manual", "Проверить подписи, единицы и соответствие графика поверхности L3.")
    report["passed"] = not report["issues"]
    return report
