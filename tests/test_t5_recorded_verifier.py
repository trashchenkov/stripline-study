from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from tools.t5_recorded.verifier import GRID, verify


class RecordedVerifierTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)
        self.out = self.ws / "out"
        self.out.mkdir()
        self.receipts = {}
        self.rows = []
        self.refinements = []
        for rank, pair in enumerate(sorted(GRID), 1):
            row = self.receipt(pair, (2, 3), .1)
            self.rows.append({**deepcopy(row), "rank": rank})
            if rank <= 2:
                self.refinements.append(deepcopy(self.receipt(pair, (4, 5), .05)))
        selected = self.refinements[0]
        self.write("geometry.json", selected["geometry"])
        self.write("result.json", {"chosen": {"r_mm": 1, "R_mm": 30},
                                  "optimum_rationale": "Сравниваем значения и чувствительность."})
        (self.out / "surface.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0 L1 1"/></svg>', encoding="utf-8")

    def receipt(self, pair, levels, pitch):
        r, R = pair
        token = f"r{r}-R{R}-L{levels[0]}"
        row = {"receipt": token, "r_mm": float(r), "R_mm": float(R), "physical": True,
               "sampling_step_mm": pitch, "geometry": {"units": "mm", "objects": [{"r": r, "R": R}]},
               "levels": [{"level": n, "E0_kV_mm": 2, "C_pF_m": 100.0, "elements": n * 500,
                           "U_allow_kV": 20.0, "W_mJ_m": 20.0, "seconds": 1.0} for n in levels]}
        self.receipts[token] = row
        return row

    def write(self, name, data):
        (self.out / name).write_text(json.dumps(data), encoding="utf-8")

    def evaluate(self):
        self.write("variants.json", self.rows)
        self.write("refinements.json", self.refinements)
        return verify(self.ws, self.receipts)

    def assertFails(self, check, report):
        self.assertFalse(report["passed"])
        self.assertIn(check, {row["id"] for row in report["checks"] if row["status"] == "fail"})

    def test_accepts_full_grid_roundtrip_after_integral_encoding(self):
        self.rows[0]["r_mm"] = 1
        self.rows[0]["levels"][0]["W_mJ_m"] = 20
        report = self.evaluate()
        self.assertTrue(report["passed"], report["checks"])
        self.assertEqual(report["grid_rows"], 288)
        self.assertEqual({c["id"] for c in report["checks"] if c["status"] == "manual"},
                         {"interpretation", "plot_content"})

    def test_rejects_duplicate_grid_and_false_rank(self):
        self.rows[0]["rank"] = True
        self.assertFails("ranking", self.evaluate())
        self.rows[0] = self.rows[-1]
        self.assertFails("grid", self.evaluate())

    def test_rejects_forged_cross_pair_and_inconsistent_physics(self):
        orig = self.rows[0]["receipt"]
        self.rows[0]["receipt"] = self.rows[1]["receipt"]
        self.assertFails("baseline_physical", self.evaluate())
        self.rows[0]["receipt"] = orig
        for row in (self.rows[0], self.receipts[orig]):
            row["levels"][0]["W_mJ_m"] *= 10
        self.assertFails("baseline_physical", self.evaluate())

    def test_rejects_missing_required_refinement_or_modified_geometry(self):
        self.refinements.pop()
        self.write("geometry.json", {"units": "mm", "objects": []})
        report = self.evaluate()
        self.assertFails("refinement_coverage", report)
        self.assertFails("geometry", report)

    def test_rejects_symlink_and_duplicate_json_keys(self):
        self.assertTrue(self.evaluate()["passed"])
        plot = self.out / "surface.svg"
        plot.rename(self.ws / "linked.svg")
        plot.symlink_to(self.ws / "linked.svg")
        (self.out / "result.json").write_text('{"chosen":1,"chosen":2}', encoding="utf-8")
        report = verify(self.ws, self.receipts)
        self.assertFails("outputs", report)
        self.assertFails("plot", report)


if __name__ == "__main__":
    unittest.main()
