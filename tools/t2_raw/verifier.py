"""Offline raw-T2 verifier. Metrics are host-only; checks and issues are safe feedback."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import math
import os
from pathlib import Path
import re
import stat

from tools.t2_pilot.verifier import (
    FIELD_LIMIT, RADII, _DIR_FLAGS, _FILE_FLAGS, _finite, _load_json, _radius,
    requires_refinement,
)

# The independent implementation may mesh the same geometry differently.
FIELD_ABS_TOL = 0.01  # kV/mm
FIELD_REL_TOL = 0.005
GEOMETRY_TOL = 1e-5  # mm
MAX_FEE_BYTES = 128 * 1024
MAX_RES_BYTES = 256 * 1024 * 1024
_MODEL_PATH = re.compile(r"out/models/([^/\\\x00]+\.fee)\Z")
_HEX_DIGEST = re.compile("[a-f0-9]{64}")


def _match(a, b, tol=GEOMETRY_TOL):
    return math.isclose(a, b, rel_tol=0, abs_tol=tol)


def _same_point(a, b):
    return all(_match(x, y) for x, y in zip(a, b))


def _num(value):
    x = float(value)
    if not math.isfinite(x):
        raise ValueError("non-finite FEMM value")
    return x


def _key_values(text):
    return {
        k.lower(): v.strip().strip('"').lower()
        for k, v in re.findall(r"(?im)^\s*\[([a-z]+)\]\s*=\s*(.+)$", text)
    }


def _sections(text):
    data = text.splitlines()
    for i, line in enumerate(data):
        m = re.fullmatch(r"\[(NumPoints|NumSegments|NumArcSegments|NumHoles|NumBlockLabels)\]\s*=\s*(\d+)\s*", line, re.I)
        if m:
            n = int(m[2])
            if n > 4096 or i + n >= len(data):
                raise ValueError("FEMM geometry table exceeds limit")
            yield m[1].lower(), [s.split() for s in data[i + 1:i + n + 1]]


def _outline(radius):
    """Expected straight-edge coverage and positive 90-degree conductor arcs."""
    edges = []
    for (xa, xb, ya, yb, potential) in (
        (-60, 60, -49, 31, None), (-50, 50, -30, -20, 0), (-50, 50, 2, 12, 0),
    ):
        edges.extend([
            ((xa, ya), (xb, ya), potential), ((xb, ya), (xb, yb), potential),
            ((xb, yb), (xa, yb), potential), ((xa, yb), (xa, ya), potential),
        ])
    x1, x2, y1, y2 = -20 + radius, 20 - radius, -14 + radius, -4 - radius
    edges.extend([
        ((x1, -14), (x2, -14), 10000), ((20, y1), (20, y2), 10000),
        ((x2, -4), (x1, -4), 10000), ((-20, y2), (-20, y1), 10000),
    ])
    arcs = [
        ((-20, y1), (x1, -14)), ((x2, -14), (20, y1)),
        ((20, y2), (x2, -4)), ((x1, -4), (-20, y2)),
    ]
    return edges, arcs


def _geometry(fee: bytes, radius: float, level: int):
    text = fee.decode("utf-8")
    tags = _key_values(text)
    if (tags.get("format") != "1" or tags.get("lengthunits") != "millimeters"
        or tags.get("problemtype") != "planar" or tags.get("coordinates") != "cartesian"
        or not _match(_num(tags["depth"]), 1000)
        or not _match(_num(tags["precision"]), 1e-8, 1e-12)
        or not _match(_num(tags["minangle"]), 30)):
        return False
    blocks = re.findall(r"<BeginBlock>(.*?)<EndBlock>", text, flags=re.S | re.I)
    conductors = re.findall(r"<BeginConductor>(.*?)<EndConductor>", text, flags=re.S | re.I)

    def tag(block, name):
        m = re.search(rf"<{name}>\s*=\s*([^\s]+)", block, re.I)
        if m is None:
            raise ValueError("invalid FEMM property")
        return _num(m[1])

    tables = dict(_sections(text))
    points = [(_num(s[0]), _num(s[1])) for s in tables["numpoints"]]
    used_points = set()

    def endpoints(row):
        a, b = int(row[0]), int(row[1])
        if not (0 <= a < len(points) and 0 <= b < len(points) and a != b):
            raise ValueError("invalid FEMM edge indices")
        used_points.update((a, b))
        return points[a], points[b]

    def potential(conductor):
        i = int(conductor)
        if i == 0:
            return None
        if not 1 <= i <= len(conductors):
            raise ValueError("invalid FEMM conductor")
        prop = conductors[i-1]
        if tag(prop, "ConductorType") != 1:
            raise ValueError("non-potential conductor")
        return tag(prop, "Vc")

    def same_potential(a, b):
        return a is b if a is None or b is None else _match(a, b)

    edges, arcs = _outline(radius)
    covered = [[] for _ in edges]
    scale = 2 ** (level - 3)
    for row in tables["numsegments"]:
        p, q = endpoints(row)
        v = potential(row[6])
        if int(row[3]) != 0:
            return False
        if v is not None and not _match(_num(row[2]), .05 / scale, 1e-7):
            return False
        for i, (a, b, expected) in enumerate(edges):
            if not same_potential(v, expected):
                continue
            axis = 0 if a[1] == b[1] else 1
            other = 1 - axis
            lo, hi = sorted((a[axis], b[axis]))
            x, y = sorted((p[axis], q[axis]))
            if (_match(p[other], a[other]) and _match(q[other], a[other])
                and lo-GEOMETRY_TOL <= x < y <= hi+GEOMETRY_TOL):
                covered[i].append((x, y))
                break
        else:
            return False
    for parts, (a, b, _) in zip(covered, edges):
        axis = 0 if a[1] == b[1] else 1
        cursor, end = sorted((a[axis], b[axis]))
        for lo, hi in sorted(parts):
            if not _match(cursor, lo):
                return False
            cursor = hi
        if not _match(cursor, end):
            return False

    for row in tables["numarcsegments"]:
        p, q = endpoints(row)
        angle = _num(row[2])
        if angle < 0:
            p, q, angle = q, p, -angle
        if (not _match(angle, 90) or not same_potential(potential(row[7]), 10000)
            or int(row[4]) != 0 or not _match(_num(row[3]), .5 / scale, 1e-7)):
            return False
        for i, (a, b) in enumerate(arcs):
            if _same_point(a, p) and _same_point(b, q):
                arcs.pop(i)
                break
        else:
            return False
    if (arcs or len(used_points) != len(points) or any(int(row[2]) or int(row[4]) for row in tables["numpoints"])):
        return False

    # Each electrode is a hole; material label for the external finite air region.
    def hole(row):
        x, y = _num(row[0]), _num(row[1])
        if -50 < x < 50 and -30 < y < -20:
            return "bottom"
        if -50 < x < 50 and 2 < y < 12:
            return "top"
        xd, yd = abs(x) - (20-radius), abs(y+9) - (5-radius)
        if math.hypot(max(0, xd), max(0, yd)) < radius:
            return "strip"
        return None

    holes = tables["numholes"]
    labels = tables["numblocklabels"]
    if len(holes) != 3 or {hole(s) for s in holes} != {"bottom", "strip", "top"} or len(labels) != 1:
        return False
    row = labels[0]
    i = int(row[2])
    if not 1 <= i <= len(blocks):
        return False
    return (
        -60 < _num(row[0]) < 60 and -49 < _num(row[1]) < 31 and hole(row) is None
        and _match(_num(row[3]), 1 / scale, 1e-7)
        and all(_match(tag(blocks[i-1], name), value) for name, value in (("ex", 1), ("ey", 1), ("qv", 0)))
    )


def _pair(models_fd, name, evidence, radius, level):
    if not isinstance(evidence, dict) or not isinstance(evidence.get("job_id"), str) or not evidence["job_id"]:
        return False
    for key in ("fee_sha256", "res_sha256"):
        if not isinstance(evidence.get(key), str) or not _HEX_DIGEST.fullmatch(evidence[key]):
            return False
    fee = None
    for ext, limit in (("fee", MAX_FEE_BYTES), ("res", MAX_RES_BYTES)):
        path = name if ext == "fee" else name[:-4] + ".res"
        fd = os.open(path, _FILE_FLAGS, dir_fd=models_fd)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or not 0 < st.st_size <= limit:
                return False
            if ext == "fee":
                fee = f.read(limit+1)
                if len(fee) > limit or not _geometry(fee, radius, level):
                    return False
                digest = hashlib.sha256(fee)
            else:
                head = f.read(len(fee))
                # FEMM prepends the input FEE to its RES file before the solved mesh.
                if head != fee:
                    return False
                solve = f.readline(32)
                nodes = f.readline(32)
                if (solve.strip().lower() != b"[solution]" or not nodes.strip().isdigit()
                    or not 2 < int(nodes) <= 10_000_000 or st.st_size < len(fee) + 8 * int(nodes)):
                    return False
                first = f.readline(256)
                values = first.split()
                if len(values) != 4 or not all(math.isfinite(x) for x in map(_num, values)):
                    return False
                digest = hashlib.sha256(head + solve + nodes + first)
                count = len(head) + len(solve) + len(nodes) + len(first)
                for chunk in iter(lambda: f.read(1024*1024), b""):
                    count += len(chunk)
                    if count > limit:
                        return False
                    digest.update(chunk)
                if count != st.st_size:
                    return False
            if digest.hexdigest() != evidence[f"{ext}_sha256"]:
                return False
    return True


def _class(fields):
    if requires_refinement(fields[3], fields[4]):
        lo, hi = fields[5] <= FIELD_LIMIT, fields[6] <= FIELD_LIMIT
        if lo != hi:
            return "borderline"
        return "within" if lo else "exceeds"
    return "within" if fields[4] <= FIELD_LIMIT else "exceeds"


def verify(workspace: Path, provenance: dict[str, dict], reference: dict[float, dict]) -> dict:
    """Verify 17 cases, solution provenance, physical agreement and the stated decision."""
    report = {
        "passed": False, "checks": [], "issues": [], "selected_radius_mm": None,
        "metrics": {"compared_levels": 0, "max_field_diff_kV_mm": None,
                    "disagreement_radii_mm": [], "unmatched_refinements": 0},
    }

    def check(key, status, msg):
        report["checks"].append({"id": key, "status": status, "message": msg})
        if status == "fail":
            report["issues"].append(msg)

    try:
        with _dir(workspace) as ws, _dir("out", ws) as out:
            sweep, result = _load_json(out, "sweep.json"), _load_json(out, "result.json")
            if not isinstance(result, dict):
                raise ValueError("result must be a JSON object")
            check("outputs", "pass", "Оба выходных файла прочитаны.")
            rows = {}
            if isinstance(sweep, list) and len(sweep) == len(RADII):
                for row in sweep:
                    radius = _radius(row.get("r_mm")) if isinstance(row, dict) else None
                    if radius is None or radius in rows:
                        break
                    rows[radius] = row
            if len(rows) != len(RADII):
                check("grid", "fail", "Таблица должна содержать каждый из 17 радиусов заданной сетки ровно один раз.")
                return report
            check("grid", "pass", "Все 17 радиусов заданной сетки присутствуют.")
            fields = {}
            for radius, row in rows.items():
                items = row.get("levels")
                if not isinstance(items, list) or not 2 <= len(items) <= 4:
                    break
                data = {_["level"]: _ for _ in items if isinstance(_, dict) and type(_.get("level")) is int and
                        _["level"] in (3, 4, 5, 6) and _finite(_.get("E_kV_mm")) and _["E_kV_mm"] > 0}
                if len(data) != len(items) or not {3, 4} <= data.keys():
                    break
                need = requires_refinement(data[3]["E_kV_mm"], data[4]["E_kV_mm"])
                if (need and len(data) != 4) or (len(data) == 3):
                    break
                fields[radius] = data
            if len(fields) != len(RADII):
                check("mesh_levels", "fail", "Для каждого радиуса нужны основные уровни и, если сработал критерий, оба уровня уточнения.")
                return report
            check("mesh_levels", "pass", "Уровни FEMM представлены по правилу уточнения.")

            try:
                with _dir("models", out) as models_fd:
                    seen = set()
                    for radius, records in fields.items():
                        for level, entry in records.items():
                            path = entry.get("model")
                            m = _MODEL_PATH.fullmatch(path) if isinstance(path, str) and len(path) <= 255 else None
                            if m is None or path in seen or not _pair(models_fd, m[1], provenance.get(path), radius, level):
                                raise ValueError("model pair validation failed")
                            seen.add(path)
            except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError):
                check("models", "fail", "Для каждого уровня нужна отдельная неизменённая пара модели FEMM и решения этой сессии с заданной геометрией, потенциалами и настройками сетки.")
                return report
            check("models", "pass", "Проверены пары моделей и решений FEMM этой сессии, геометрия, потенциалы и размеры элементов.")
    except (OSError, ValueError, RecursionError):
        check("outputs", "fail", "Требуются два обычных JSON-файла в каталоге out: sweep.json и result.json.")
        return report

    metrics = report["metrics"]
    classes, outside_tolerance = {}, False
    for radius, records in fields.items():
        e = {k: r["E_kV_mm"] for k, r in records.items()}
        ref_e = reference.get(radius, {}).get("levels", {})
        classes[radius] = _class(e)
        for level, actual in e.items():
            expected = ref_e.get(level)
            if not _finite(expected) or expected <= 0:
                if level in (3, 4):
                    check("reference", "fail", "Независимый расчёт для основного уровня недоступен.")
                    return report
                metrics["unmatched_refinements"] += 1
                continue
            diff = abs(expected-actual)
            metrics["compared_levels"] += 1
            metrics["max_field_diff_kV_mm"] = max(diff, metrics["max_field_diff_kV_mm"] or 0)
            outside_tolerance |= diff > max(FIELD_ABS_TOL, FIELD_REL_TOL*expected)
        need_ref = requires_refinement(ref_e[3], ref_e[4])
        if (need_ref != requires_refinement(e[3], e[4]) or
            (not need_ref or all(k in ref_e for k in (5, 6))) and _class(ref_e) != classes[radius]):
            metrics["disagreement_radii_mm"].append(radius)
    metrics["disagreement_radii_mm"].sort()

    check("reference", "fail" if outside_tolerance else "pass", (
        "Одно или несколько значений поля существенно расходятся с независимым расчётом."
        if outside_tolerance else "Сопоставимые значения поля согласуются с независимым расчётом в заданном допуске."
    ))
    manual = bool(metrics["disagreement_radii_mm"] or metrics["unmatched_refinements"])
    check("near_threshold", "manual" if manual else "pass", (
        "Некоторые выводы около порога или дополнительные уточнения надо проверить вручную."
        if manual else "Замечаний к сравнению выводов около порога нет."
    ))
    report["needs_manual_review"] = manual
    correct = all(rows[r].get("classification") == label for r, label in classes.items())
    check("classification", "pass" if correct else "fail", (
        "Классификация согласуется с правилом задачи." if correct else
        "Классификация одного или нескольких радиусов не согласуется с правилом задачи."
    ))
    expected = next((r for r in RADII if classes[r] == "within"), None)
    stated = result.get("selected_radius_mm")
    selected_ok = "selected_radius_mm" in result and (stated is None if expected is None else _radius(stated) == expected)
    borderline = result.get("borderline_radii_mm")
    actual_borderline = {r for r in classes if classes[r] == "borderline"}
    rationale = result.get("rationale")
    decision_ok = (selected_ok and isinstance(borderline, list) and len(borderline) == len(actual_borderline)
                   and {_radius(r) for r in borderline} == actual_borderline
                   and isinstance(rationale, str) and bool(rationale.strip()))
    check("decision", "pass" if decision_ok else "fail", (
        "Выбор и список пограничных радиусов согласуются с правилом; обоснование представлено." if decision_ok else
        "Проверьте правило выбора, полноту списка пограничных радиусов и наличие обоснования."
    ))
    report["passed"] = not outside_tolerance and correct and decision_ok
    if report["passed"]:
        report["selected_radius_mm"] = expected
    return report


from contextlib import contextmanager


@contextmanager
def _dir(path, parent=None):
    fd = os.open(path, _DIR_FLAGS, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)
