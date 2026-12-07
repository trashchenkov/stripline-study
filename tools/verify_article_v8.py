#!/usr/bin/env python3
"""Check the published datasets and reconstruct the counts in article Table 3."""
from collections import Counter
import csv
from itertools import product
from math import isclose
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "docs" / "article" / "v8"
AGENTS = ("claude", "codex", "opencode")
CONDITIONS = [("T1", "no")] + list(product(("T2", "T3", "T4", "T5"), ("yes", "no")))


def check(condition, message):
    if not condition:
        raise ValueError(message)


def rows(name):
    with (DATA / name).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def sessions():
    data = rows("sessions.csv")
    slots = Counter((r["task"], r["library"], r["profile"], r["agent"]) for r in data)
    expected = {(task, library, profile, agent)
                for task, library in CONDITIONS for profile, agent in product("AC", AGENTS)}
    check(slots == dict.fromkeys(expected, 1), "The 54 session conditions must appear once each")
    exit_counts = Counter(r["automated_verification"] for r in data)
    check(exit_counts == {"pass": 42, "fail": 10, "not_run": 2}, "Unexpected verification counts")
    modes = Counter(r["library"] for r in data if r["task"] != "T1"
                    and r["automated_verification"] == "pass")
    check(modes == {"yes": 23, "no": 13}, "Unexpected T2–T5 split")
    passed = Counter((r["task"], r["library"], r["agent"]) for r in data
                     if r["automated_verification"] == "pass")
    return [[task, library, *(f"{passed[task, library, a]}/2" for a in AGENTS)]
            for task, library in CONDITIONS]


def verify_t2():
    data = rows("T2.csv")
    radii = [float(r["r_mm"]) for r in data]
    check(radii == [i / 100 for i in range(400, 481, 5)], "Unexpected T2 radii")
    for r in data:
        for level in ("coarse", "fine"):
            check((r[f"pass_{level}"] == "True") == (float(r[f"E0_kV_mm_{level}"]) <= 2.2),
                  f"Incorrect T2 threshold flag at r={r['r_mm']}, {level}")
    refined = rows("T2-refinements.csv")
    samples = {(float(r["r_mm"]), int(r["level"]), float(r["sampling_step_mm"])):
               float(r["E0_kV_mm"]) for r in refined}
    check(len(samples) == len(refined) == 11, "Unexpected T2 refinements")
    for r in refined:
        check((r["pass_threshold"] == "True") == (float(r["E0_kV_mm"]) <= 2.2),
              f"Incorrect T2 refinement threshold flag at r={r['r_mm']}")
    check(samples[4.30, 6, .05] <= 2.2 < samples[4.30, 5, .05]
          and max(samples[4.35, level, .05] for level in (5, 6)) <= 2.2,
          "Unexpected T2 classifications at 4.30 and 4.35 mm")


def verify_t5():
    data = rows("T5.csv")
    pairs = [(int(r["r_mm"]), int(r["R_mm"])) for r in data]
    check(pairs == list(product(range(1, 19), range(30, 181, 10))), "Unexpected T5 grid")
    refined = rows("T5-refinements.csv")
    check(Counter(r["level"] for r in refined) == {"4": 14, "5": 6}, "Unexpected T5 refinement counts")
    keys = {(float(r["r_mm"]), float(r["R_mm"]), r["level"]) for r in refined}
    check(len(keys) == len(refined) and all((r, R) in pairs for r, R, _ in keys)
          and all((r, R, "4") in keys for r, R, level in keys if level == "5"),
          "Invalid T5 refinement coordinates")
    for r in [*data, *refined]:
        E = float(r.get("E0_kV_mm_fine", r.get("E0_kV_mm")))
        C = float(r.get("C_pF_m_fine", r.get("C_pF_m")))
        W = float(r.get("W_mJ_m_fine", r.get("W_mJ_m")))
        U = float(r["U_allow_kV"])
        check(isclose(U, 40 / E, rel_tol=1e-10)
              and isclose(W, .5e-3 * C * U**2, rel_tol=1e-10),
              f"Inconsistent T5 energy or voltage at r={r['r_mm']}, R={r['R_mm']}")
    best = max(data, key=lambda r: float(r["W_mJ_m_fine"]))
    check((int(best["r_mm"]), int(best["R_mm"])) == (14, 160)
          and round(float(best["W_mJ_m_fine"]), 4) == 31.4818, "Unexpected T5 maximum at level 3")


def main():
    results = sessions()
    verify_t2()
    verify_t5()
    print("54 sessions, 42 positive reports; 17 T2 radii and 288 T5 pairs verified.")
    for row in [
        ["Задача", "Библиотека", "Claude Code", "Codex CLI", "OpenCode"],
        ["---"] * 5, *results,
    ]:
        print("| " + " | ".join(row) + " |")


if __name__ == "__main__":
    main()
