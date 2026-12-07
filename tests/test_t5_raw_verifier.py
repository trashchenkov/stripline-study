"""Check that physical rows require valid job evidence, values, and the full grid."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.t5_raw.model import (TOL, boundary_size_ok, expected_contours, gm,
                                inputs, submitted_geometry)
from tools.t5_raw.readback import _stage
from tools.t5_raw.verifier import RawVerifier


class RawVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.ws = self.root / "ws"
        self.out = self.ws / "out"
        (self.out / "models").mkdir(parents=True)

    def test_stage_rejects_changed_solution_even_if_header_is_valid(self):
        models = self.out / "models"
        fee = b"femmmodel\n"
        res = fee + b"[Solution]\n3\n" + b"0 0 0 0\n" * 3
        (models / "m.fee").write_bytes(fee)
        (models / "m.res").write_bytes(res)
        proof = {"fee_sha256": hashlib.sha256(fee).hexdigest(),
                 "res_sha256": hashlib.sha256(res).hexdigest()}
        snapshot = self.root / "safe.res"
        self.assertEqual(_stage(self.ws, "out/models/m.fee", proof, snapshot), fee)
        self.assertEqual(snapshot.read_bytes(), res)
        (models / "m.res").write_bytes(res[:-2] + b"1\n")
        with self.assertRaises(ValueError):
            _stage(self.ws, "out/models/m.fee", proof)

    def submit(self, name, data):
        (self.out / name).write_text(json.dumps(data))

    def test_correct_numbers_for_partial_grid_are_not_a_pass(self):
        values = [{"level": level, "model": f"out/models/m{level}.fee", "job_id": "job-001",
                   "E0_kV_mm": 2, "C_pF_m": 100, "elements": 10,
                   "U_allow_kV": 20, "W_mJ_m": 20} for level in (2, 3)]
        row = {"r_mm": 1, "R_mm": 30, "rank": 1, "sampling_step_mm": .1, "levels": values}
        self.submit("variants.json", [row])
        with RawVerifier(self.ws, self.root / "check") as checker:
            with patch.object(checker.reader, "levels", return_value=values):
                assessment = checker.verify({})
                self.assertEqual(assessment["verified_grid_rows"], 1)
                self.assertFalse(assessment["passed"])
                wrong = [dict(v, elements=11) for v in values]
                self.submit("variants.json", [dict(row, levels=wrong)])
                assessment = checker.verify({})
                self.assertEqual(assessment["verified_grid_rows"], 0)
                self.assertFalse(assessment["passed"])

    def test_only_arc_step_is_an_upper_bound(self):
        self.assertTrue(boundary_size_ok(.125, .5, arc=True))
        self.assertTrue(boundary_size_ok(.5, .5, arc=True))
        self.assertFalse(boundary_size_ok(.6, .5, arc=True))
        self.assertFalse(boundary_size_ok(0, .5, arc=True))
        self.assertFalse(boundary_size_ok(.025, .05, arc=False))

    def test_expected_fillet_uses_analytical_center_instead_of_rounded_svg(self):
        geo, _ = inputs("T5", 18, 170)
        contours = expected_contours(geo, 18, 170)
        rounded = gm.objects_contours(geo)
        accurate = contours["strip_conductor"][1]
        self.assertAlmostEqual(accurate.c[0], 2)
        self.assertGreater(gm.dist(accurate.c, rounded["strip_conductor"][1].c), TOL)
        self.assertEqual(contours["air_region"], rounded["air_region"])

    def test_submit_geometry_accepts_real_shape_but_rejects_wrong_radius(self):
        geo, _ = inputs("T5", 13, 150)
        contours = gm.objects_contours(geo)
        self.assertTrue(submitted_geometry(geo, contours))
        self.assertFalse(submitted_geometry(inputs("T5", 14, 150)[0], contours))


if __name__ == "__main__":
    unittest.main()
