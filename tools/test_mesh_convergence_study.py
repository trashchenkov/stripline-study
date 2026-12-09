"""Offline checks for the new T5 convergence study; no FEMM or LLM needed."""
import csv
import json
import math
from pathlib import Path
import tempfile
import unittest

import mesh_convergence_study as m


class MeshStudyTests(unittest.TestCase):
    def test_plan(self):
        self.assertEqual(len(m.cases("pilot")), 9)
        self.assertEqual(len(m.cases("full")), 48)
        self.assertTrue(set(m.cases("pilot")) <= set(m.cases("full")))
        meshes = m.mesh_levels()
        self.assertEqual([x["target_elements"] for x in meshes], list(m.TARGETS))
        for name in ("boundary_elem_mm", "air_elem_mm", "arc_maxseg_deg"):
            self.assertTrue(all(a[name] > b[name] > 0 for a,b in zip(meshes, meshes[1:])))

    def test_geometry_and_segment_order(self):
        for r,R in m.cases("full"):
            g,p = m.prepare(r,R)
            c = m.gm.contour(next(o for o in g["objects"] if o["id"] == "strip_conductor"))
            self.assertEqual(len(c), 4)
            self.assertIsInstance(c[2], m.gm.Line)
            self.assertAlmostEqual(c[0].r,R)
            self.assertAlmostEqual(c[1].r,r)
            self.assertAlmostEqual(c[3].r,r)
            self.assertGreater(m.gm.area(c), 0)
            self.assertEqual(m.classify_segment((0,-14.1),c), "lower_arc")
            self.assertEqual(m.classify_segment((0,c[2].a[1]+0.1),c), "upper_flat")
            self.assertEqual(p["sampling"]["step_mm"],0.05)
            self.assertEqual(p["sampling"]["offset_from_conductors_mm"],0.05)

    def test_nested_lattice(self):
        region = {"x0":-30,"y0":-19.8}
        self.assertTrue(m.lattice_member(-29.9,-19.6,region,0.1))
        self.assertFalse(m.lattice_member(-29.95,-19.6,region,0.1))
        self.assertFalse(m.lattice_member(-29.9,-19.65,region,0.1))

    def test_workflow_matrix_case_insensitive(self):
        for series, expected in (("pilot", 9), ("full", 48)):
            rows = m.workflow_matrix(series)["include"]
            self.assertEqual(len(rows), expected)
            pairs = set()
            for row in rows:
                folded = {key.casefold(): value for key, value in row.items()}
                self.assertEqual(len(folded), len(row))
                self.assertEqual(set(folded), {"corner_mm", "arc_mm"})
                self.assertIn(folded["corner_mm"], m.RADII)
                pairs.add((folded["corner_mm"], folded["arc_mm"]))
            self.assertEqual(pairs, set(m.cases(series)))

    def test_summary_rejects_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            with self.assertRaises(SystemExit):
                m.summarize(p,"pilot")
            s=json.loads((p/"summary.json").read_text())
            self.assertEqual(s["expected"],36)
            self.assertEqual(s["completed"],0)
            self.assertFalse(s["complete"])

    def test_complete_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            for r,R in m.cases("pilot"):
                for i,mesh in enumerate(m.mesh_levels(),1):
                    d=p/f"{r}-{R}-{i}"
                    d.mkdir()
                    row=dict(r_mm=r,R_mm=R,physical=True,mesh=mesh,
                             E0_kV_mm=2+1/i,E0_coarse_kV_mm=2,E0_at_mm=[0,0],
                             C_pF_m=130+1/i,git_sha="fixture",
                             maxima_by_nearest_segment={seg:{"E_kV_mm":2} for seg in
                                 ("lower_arc","upper_flat","right_fillet","left_fillet")})
                    (d/"row.json").write_text(json.dumps(row))
            m.summarize(p,"pilot")
            report=json.loads((p/"summary.json").read_text())
            self.assertTrue(report["complete"])
            with (p/"summary.csv").open() as f:
                rows=list(csv.DictReader(f))
            self.assertEqual(len(rows),36)
            self.assertTrue(math.isclose(float(rows[1]["mesh_rel_change_E"]),0.2))


if __name__=="__main__":
    unittest.main()
