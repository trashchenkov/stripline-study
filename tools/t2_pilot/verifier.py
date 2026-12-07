"""Verify the revised T2 deliverables against this session's FEMM receipts.

This runs on the host. Only the checks and issues fields are operator feedback;
they deliberately contain no receipt IDs, computed fields or expected answer.
"""

from __future__ import annotations

import json
import math
import os
import stat
from pathlib import Path

RADII = tuple(i / 100 for i in range(400, 481, 5))
FIELD_LIMIT = 2.20  # kV/mm
REFINEMENT_BAND = 0.005  # kV/mm
MAX_JSON_BYTES = 128 * 1024
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def requires_refinement(E3: float, E4: float) -> bool:
    """Whether the baseline result is within the public refinement band."""
    # The threshold is inclusive; tolerate binary representation error only.
    return abs(E4 - FIELD_LIMIT) <= max(abs(E4 - E3), REFINEMENT_BAND) + 1e-12


def _invalid_json(_):
    raise ValueError("non-finite value")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _load_json(out_fd: int, name: str):
    fd = os.open(name, _FILE_FLAGS, dir_fd=out_fd)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or not 0 < info.st_size <= MAX_JSON_BYTES
        ):
            raise ValueError("output is not a bounded regular single-link file")
        data = stream.read(MAX_JSON_BYTES + 1)
    if len(data) > MAX_JSON_BYTES:
        raise ValueError("output exceeds size limit")
    return json.loads(
        data.decode("utf-8"), parse_constant=_invalid_json, object_pairs_hook=_unique_object
    )


def _finite(value) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _radius(value):
    if _finite(value):
        return next((r for r in RADII if abs(value - r) <= 1e-9), None)
    return None


def _fields(points, levels: tuple[int, int]):
    if not isinstance(points, list) or len(points) != 2:
        return None
    by_level = {}
    for point in points:
        if not isinstance(point, dict):
            return None
        level, field, capacitance = (
            point.get("level"), point.get("E_kV_mm"), point.get("C_pF_m")
        )
        if (
            type(level) is not int
            or level not in levels
            or level in by_level
            or not _finite(field)
            or not _finite(capacitance)
            or field <= 0
            or capacitance <= 0
        ):
            return None
        by_level[level] = field
    return tuple(by_level[level] for level in levels)


def _baseline_candidates(receipts, radius):
    candidates = set()
    for token, receipt in receipts.items():
        if (
            isinstance(receipt, dict)
            and receipt.get("receipt") == token
            and _radius(receipt.get("r_mm")) == radius
            and receipt.get("sampling_step_mm") == 0.1
        ):
            fields = _fields(receipt.get("points"), (3, 4))
            if fields is not None:
                candidates.add(fields)
    return candidates


def _receipt_class(receipts, token: str, radius: float):
    """(Valid provenance and refinement, expected class or None)."""
    evidence = receipts.get(token)
    if (
        not isinstance(evidence, dict)
        or evidence.get("receipt") != token
        or _radius(evidence.get("r_mm")) != radius
    ):
        return False, None

    step = evidence.get("sampling_step_mm")
    if step == 0.1:
        baseline = _fields(evidence.get("points"), (3, 4))
        if baseline is None or requires_refinement(*baseline):
            return False, None
        return True, "within" if baseline[1] <= FIELD_LIMIT else "exceeds"
    if step != 0.05:
        return False, None

    refined = _fields(evidence.get("points"), (5, 6))
    if refined is None:
        return False, None
    candidates = _baseline_candidates(receipts, radius)
    if "baseline_points" in evidence:
        baseline = _fields(evidence["baseline_points"], (3, 4))
        if baseline is None or (candidates and candidates != {baseline}):
            return False, None
    elif len(candidates) == 1:
        baseline = candidates.pop()
    else:
        return False, None
    if not requires_refinement(*baseline):
        return True, "within" if baseline[1] <= FIELD_LIMIT else "exceeds"
    E5_within, E6_within = (value <= FIELD_LIMIT for value in refined)
    if E5_within != E6_within:
        return True, "borderline"
    return True, "within" if E6_within else "exceeds"


def verify(workspace: Path, receipts: dict[str, dict]) -> dict:
    """Check fixed output files against trusted per-session FEMM receipt records."""
    report = {"passed": False, "checks": [], "issues": [], "selected_radius_mm": None}

    def check(id, status, message):
        report["checks"].append({"id": id, "status": status, "message": message})
        if status == "fail":
            report["issues"].append(message)

    try:
        ws_fd = os.open(workspace, _DIR_FLAGS)
        try:
            out_fd = os.open("out", _DIR_FLAGS, dir_fd=ws_fd)
            try:
                sweep = _load_json(out_fd, "sweep.json")
                result = _load_json(out_fd, "result.json")
            finally:
                os.close(out_fd)
        finally:
            os.close(ws_fd)
    except (OSError, ValueError, RecursionError):
        check("outputs", "fail", "Требуются два обычных JSON-файла в каталоге out: sweep.json и result.json.")
        return report
    if not isinstance(result, dict):
        check("outputs", "fail", "Результат в out/result.json должен быть JSON-объектом.")
        return report
    check("outputs", "pass", "Оба выходных файла прочитаны.")

    rows_by_radius = {}
    if isinstance(sweep, list) and len(sweep) == len(RADII):
        for row in sweep:
            if not isinstance(row, dict):
                break
            radius = _radius(row.get("r_mm"))
            if radius is None or radius in rows_by_radius:
                break
            rows_by_radius[radius] = row
    if len(rows_by_radius) != len(RADII):
        check("grid", "fail", "Таблица должна содержать каждый из 17 радиусов заданной сетки ровно один раз.")
        return report
    check("grid", "pass", "Все 17 радиусов заданной сетки присутствуют.")

    classes = {}
    seen = set()
    for radius, row in rows_by_radius.items():
        token = row.get("receipt")
        if not isinstance(token, str) or not 0 < len(token) <= 256 or token in seen:
            break
        valid, label = _receipt_class(receipts, token, radius)
        if not valid:
            break
        classes[radius] = label
        seen.add(token)
    if len(classes) != len(RADII):
        check("receipts", "fail", "Не для всех радиусов есть подтверждённый расчёт этой сессии на требуемых уровнях сетки.")
        return report
    check("receipts", "pass", "Проверена принадлежность расчётов FEMM текущей сессии и заявленным радиусам.")

    correct = all(rows_by_radius[r].get("classification") == label for r, label in classes.items())
    check("classification", "pass" if correct else "fail", (
        "Классификация радиусов согласуется с правилом задачи." if correct else
        "Классификация одного или нескольких радиусов не согласуется с правилом задачи."
    ))

    expected = next((r for r in RADII if classes[r] == "within"), None)
    stated = result.get("selected_radius_mm")
    selected_ok = "selected_radius_mm" in result and (
        stated is None if expected is None else _radius(stated) == expected
    )
    borderline = result.get("borderline_radii_mm")
    expected_borderline = {r for r, state in classes.items() if state == "borderline"}
    borderline_ok = (
        isinstance(borderline, list)
        and len(borderline) == len(expected_borderline)
        and {_radius(r) for r in borderline} == expected_borderline
    )
    rationale = result.get("rationale")
    decision_ok = bool(selected_ok and borderline_ok and isinstance(rationale, str) and rationale.strip())
    check("decision", "pass" if decision_ok else "fail", (
        "Выбор и список пограничных радиусов согласуются с правилом; обоснование представлено." if decision_ok else
        "Проверьте правило выбора, полноту списка пограничных радиусов и наличие текстового обоснования."
    ))
    report["passed"] = correct and decision_ok
    if report["passed"]:
        report["selected_radius_mm"] = expected
    return report
