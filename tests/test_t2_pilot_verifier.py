import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from t2_pilot.verifier import MAX_JSON_BYTES, RADII, requires_refinement, verify


def points(levels, fields):
    return [
        {"level": level, "E_kV_mm": field, "C_pF_m": 101.0}
        for level, field in zip(levels, fields)
    ]


class VerifyT2Scenario(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = self.root / "workspace"
        self.out = self.workspace / "out"
        self.out.mkdir(parents=True)
        self.receipts = {}
        self.rows = []
        for index, radius in enumerate(RADII):
            baseline = points((3, 4), (2.25, 2.24)) if not index else (
                points((3, 4), (2.201, 2.197)) if index <= 2 else points((3, 4), (2.17, 2.16))
            )
            token = f"baseline-private-{index}"
            self.add_receipt(radius, token, 0.1, baseline)
            classification = "exceeds" if not index else "within"
            if index in (1, 2):
                token = f"refined-private-{index}"
                refined = points((5, 6), (2.201, 2.199) if index == 1 else (2.2, 2.199))
                # Use both supported sources for trusted baseline fields.
                self.add_receipt(radius, token, 0.05, refined, **(
                    {"baseline_points": baseline} if index == 1 else {}
                ))
                classification = "borderline" if index == 1 else "within"
            self.rows.append({"r_mm": radius, "receipt": token, "classification": classification})
        self.result = {"selected_radius_mm": RADII[2], "borderline_radii_mm": [RADII[1]],
                       "rationale": "Select the smallest within; disregard unstable crossings."}
        self.write_outputs()

    def add_receipt(self, radius, token, step, measured, **extra):
        self.receipts[token] = dict(r_mm=radius, receipt=token, sampling_step_mm=step,
                                    points=measured, **extra)

    def write_outputs(self):
        (self.out / "sweep.json").write_text(json.dumps(self.rows))
        (self.out / "result.json").write_text(json.dumps(self.result))

    def verify(self):
        return verify(self.workspace, self.receipts)

    def expect_failure(self, check_id):
        report = self.verify()
        self.assertFalse(report["passed"])
        self.assertTrue(any(c["id"] == check_id and c["status"] == "fail" for c in report["checks"]))
        self.assertIsNone(report["selected_radius_mm"])
        self.assertNotIn("private-", json.dumps(report))

    def test_passes_valid_synthetic_case(self):
        # Row order is not important.
        self.rows.reverse()
        self.write_outputs()
        report = self.verify()
        self.assertTrue(report["passed"], report.get("issues"))
        self.assertEqual(report["selected_radius_mm"], RADII[2])
        self.assertEqual(report["issues"], [])

    def test_inclusive_physical_threshold_and_refinement_band(self):
        self.assertTrue(requires_refinement(2.2, 2.195))
        self.assertTrue(requires_refinement(2.2, 2.205))
        self.assertFalse(requires_refinement(2.207, 2.206))
        self.assertTrue(requires_refinement(2.24, 2.21))

    def test_grid_requires_every_radius_once(self):
        for changes in ('missing', 'duplicated', 'off-grid', 'bool'):
            with self.subTest(changes=changes):
                saved = self.rows.copy()
                if changes == 'missing':
                    del self.rows[-1]
                elif changes == 'duplicated':
                    self.rows[-1] = self.rows[-2]
                else:
                    self.rows[-1] = dict(self.rows[-1], r_mm=True if changes == 'bool' else 4.799)
                self.write_outputs()
                self.expect_failure("grid")
                self.rows = saved

    def test_rejects_unknown_misbound_duplicate_or_unrefined_receipts(self):
        saved = self.rows[1]["receipt"]
        for bad in ("forged", self.rows[2]["receipt"], self.rows[0]["receipt"], "baseline-private-1"):
            with self.subTest(token=bad):
                self.rows[1]["receipt"] = bad
                self.write_outputs()
                self.expect_failure("receipts")
        self.rows[1]["receipt"] = saved

    def test_refined_evidence_needs_baseline_and_consistent_levels(self):
        base = self.receipts.pop("baseline-private-2")
        self.expect_failure("receipts")
        self.receipts["baseline-private-2"] = base
        self.receipts["refined-private-2"]["points"][1]["level"] = 5
        self.expect_failure("receipts")

    def test_refined_receipt_cannot_disagree_with_ledger(self):
        self.receipts["refined-private-1"]["baseline_points"] = points((3, 4), (2.4, 2.5))
        self.expect_failure("receipts")

    def test_wrong_class_is_not_accepted(self):
        self.rows[1]["classification"] = "within"
        self.write_outputs()
        self.expect_failure("classification")

    def test_wrong_choice_borderlines_or_blank_rationale_are_rejected(self):
        original = self.result.copy()
        for field, value in (("selected_radius_mm", RADII[1]), ("borderline_radii_mm", []), ("rationale", "   ")):
            with self.subTest(field=field):
                self.result = dict(original, **{field: value})
                self.write_outputs()
                self.expect_failure("decision")

    def test_rejects_symlink_for_out_or_output_file(self):
        source = self.root / "target.json"
        output = self.out / "sweep.json"
        output.rename(source)
        output.symlink_to(source)
        self.expect_failure("outputs")
        output.unlink()
        source.rename(output)
        other = self.root / "other-dir"
        self.out.rename(other)
        self.out.symlink_to(other, target_is_directory=True)
        self.expect_failure("outputs")

    def test_rejects_fifo_hardlink_and_oversize(self):
        path = self.out / "result.json"
        path.unlink()
        os.mkfifo(path)
        self.expect_failure("outputs")
        path.unlink()
        other = self.root / "host.json"
        other.write_text(json.dumps(self.result))
        os.link(other, path)
        self.expect_failure("outputs")
        path.unlink()
        path.write_bytes(b" " * (MAX_JSON_BYTES + 1))
        self.expect_failure("outputs")

    def test_rejects_bad_json_nan_and_duplicate_keys(self):
        for malformed in ("[", '{"x":NaN}', '{"x":1,"x":2}'):
            with self.subTest(output=malformed):
                (self.out / "result.json").write_text(malformed)
                self.expect_failure("outputs")


if __name__ == "__main__":
    unittest.main()
