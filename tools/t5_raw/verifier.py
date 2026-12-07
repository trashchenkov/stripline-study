"""Closed-side T5 raw verifier: check submitted values against isolated FEMM readback."""
from __future__ import annotations

import math
import os
from pathlib import Path

from tools.t5_recorded.verifier import (
    DIR_FLAGS, GRID, _finite, _load, _order, _pair, _pairs, _physical_level, _plot,
)
from .model import expected_contours, inputs, submitted_geometry
from .readback import SolutionReader


class RawVerifier:
    def __init__(self, workspace, private):
        self.workspace = Path(workspace)
        self.reader = SolutionReader(self.workspace, private)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.reader.close()

    def verify(self, ledger):
        report = {"passed": False, "checks": [], "issues": [], "grid_rows": 0, "refined_rows": 0,
                  "verified_grid_rows": 0, "verified_refined_rows": 0, "registered_model_pairs": len(ledger)}

        def check(key, status, message):
            report["checks"].append({"id": key, "status": status, "message": message})
            if status == "fail":
                report["issues"].append(message)

        def condition(key, ok, yes, no):
            check(key, "pass" if ok else "fail", yes if ok else no)

        names = ("variants.json", "refinements.json", "result.json", "geometry.json")
        files = {}
        try:
            ws_fd = os.open(self.workspace, DIR_FLAGS)
            try:
                out_fd = os.open("out", DIR_FLAGS, dir_fd=ws_fd)
            finally:
                os.close(ws_fd)
        except OSError:
            check("outputs", "fail", "Нет каталога out.")
            return report
        try:
            for name in names:
                try:
                    files[name] = _load(out_fd, name)
                except (OSError, ValueError, RecursionError):
                    pass
            plot = _plot(out_fd)
        finally:
            os.close(out_fd)

        condition("outputs", len(files) == len(names), "Четыре файла результата читаются.",
                  "Не читаются требуемые файлы: " + ", ".join(n for n in names if n not in files))
        base = _pairs(files.get("variants.json"))
        ref = _pairs(files.get("refinements.json"))
        report.update(grid_rows=len(base or {}), refined_rows=len(ref or {}))
        full_grid = bool(base and base.keys() == GRID)
        condition("grid", full_grid, "Покрыта полная сетка: 288 уникальных пар.",
                  f"Нужны 288 уникальных пар заданной сетки; читаемых уникальных пар: {report['grid_rows']}.")

        reused = set()
        def physical_rows(rows, levels, step):
            verified, first_error = {}, None
            for pair, row in (rows or {}).items():
                try:
                    evidence = row.get("levels")
                    pitch = row.get("sampling_step_mm")
                    if (not _finite(pitch) or not math.isclose(pitch, step, abs_tol=1e-10)
                            or not isinstance(evidence, list) or len(evidence) != 2
                            or not all(_physical_level(level, n) for level, n in zip(evidence, levels))):
                        raise ValueError("неверные уровни, шаг выборки или формулы U и W")
                    models = [level.get("model") for level in evidence]
                    if (not all(isinstance(name, str) for name in models)
                            or models[0] == models[1] or any(m in reused for m in models)):
                        raise ValueError("нет отдельных моделей для двух уровней или модель повторяется")
                    fresh = self.reader.levels(pair, evidence, ledger)
                    reused.update(models)
                    for submitted, truth in zip(evidence, fresh):
                        if submitted["elements"] != truth["elements"]:
                            raise ValueError("число элементов не совпадает с решением FEMM")
                        if not math.isclose(submitted["E0_kV_mm"], truth["E0_kV_mm"], abs_tol=.005, rel_tol=.005):
                            raise ValueError("E₀ не совпадает с независимой выборкой поля из решения FEMM")
                        if not math.isclose(submitted["C_pF_m"], truth["C_pF_m"], abs_tol=.02, rel_tol=.002):
                            raise ValueError("C′ не совпадает с зарядом из решения FEMM")
                    verified[pair] = {"levels": fresh}
                except (ValueError, KeyError, IndexError, TypeError, OSError, OverflowError, RecursionError) as exc:
                    if first_error is None:
                        # Avoid inserting paths, script names or uncontrolled strings into feedback.
                        reason = str(exc)
                        if not isinstance(exc, ValueError) or "FEMM did not load" in reason:
                            reason = "не удалось прочитать модель, решение или номер запуска"
                        first_error = f"Первая расхожая строка: r={pair[0]}, R={pair[1]} ({reason[:180]})."
            return verified, first_error

        confirmed, err = physical_rows(base, (2, 3), .1)
        refinements, refine_err = physical_rows(ref, (4, 5), .05)
        report.update(verified_grid_rows=len(confirmed), verified_refined_rows=len(refinements))
        base_ok = full_grid and len(confirmed) == len(GRID)
        condition("baseline_physical", base_ok, "Все L2/L3 подтверждены по решениям FEMM.",
                  f"Подтверждено строк L2/L3: {len(confirmed)} из 288. " + (err or ""))
        refined_ok = bool(ref and len(refinements) == len(ref))
        condition("refined_physical", refined_ok, "Сданные L4/L5 подтверждены по решениям FEMM.",
                  f"Подтверждено строк L4/L5: {len(refinements)}. " + (refine_err or "Нужны уточнения."))
        if base_ok:
            order = _order(base, 1)
            ranked = all(type(base[p]["rank"]) is int and base[p]["rank"] == i
                         for i, p in enumerate(order, 1) if "rank" in base[p])
            ranked = ranked and all("rank" in row for row in base.values())
            condition("ranking", ranked, "Ранги соответствуют сданной энергии L3.",
                      "Ранжируйте по убыванию энергии L3, затем по возрастанию r и R.")
            if refined_ok:
                required = {*order[:2], _order(base, 0)[0]}
                condition("refinement_coverage", required.issubset(refinements),
                          "Лидер L2 и первые две пары L3 уточнены.",
                          "Уточните лидера L2 и обе первые пары L3.")
        result = files.get("result.json")
        chosen = _pair(result.get("chosen")) if isinstance(result, dict) else None
        rationale = result.get("optimum_rationale") if isinstance(result, dict) else None
        chosen_ok = refined_ok and chosen in refinements and isinstance(rationale, str) and bool(rationale.strip())
        condition("reported_optimum", chosen_ok, "Указана уточнённая пара с обоснованием.",
                  "В result.json нужны выбранная уточнённая пара и непустое optimum_rationale.")
        geometry_ok = False
        if chosen_ok:
            try:
                geo, _ = inputs("T5", *chosen)
                geometry_ok = submitted_geometry(files.get("geometry.json"), expected_contours(geo, *chosen))
            except (AttributeError, OSError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
                pass
        condition("geometry", geometry_ok, "Геометрия выбранной пары соответствует постановке.",
                  "В geometry.json нужна геометрия подтверждённой выбранной пары.")
        condition("plot", plot, "Файл графика распознан.", "Сохраните читаемый график surface.svg или surface.png.")
        if chosen_ok:
            check("interpretation", "manual", "Проверить численную чувствительность, близких конкурентов и физическое ограничение роста энергии.")
        if plot:
            check("plot_content", "manual", "Проверить подписи, единицы и соответствие графика поверхности L3.")
        report["passed"] = not report["issues"]
        return report
