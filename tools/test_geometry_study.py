"""Geometry and sampling regression checks for the second experiment."""
import math
import unittest
from unittest.mock import patch
from pathlib import Path
import tempfile

import geometry_study as g
import mesh_convergence_study as m


class GeometryStudyTests(unittest.TestCase):
    def test_matrix_and_geometry(self):
        rows=g.workflow_matrix()["include"]
        self.assertEqual(len(rows),51)
        self.assertEqual(len({(x["shape"],x["corner_mm"],x["arc_mm"]) for x in rows}),51)
        for shape,r,R in g.geometry_cases():
            with self.subTest(shape=shape,r=r,R=R):
                geo,ph=g.prepare(shape,r,R)
                c=m.gm.contour(g.conductor(geo))
                d=g.dimensions(geo)
                self.assertAlmostEqual(d["width_mm"],40,places=3)
                self.assertAlmostEqual(d["gap_bottom_mm"],6,places=3)
                self.assertAlmostEqual(d["gap_top_mm"],6,places=3)
                self.assertGreater(d["area_mm2"],0)
                self.assertEqual(len(c),len(geo["study_segment_labels"]))
                self.assertEqual(len(m.gm.sharp_corners(c)),0)
                self.assertEqual(ph["sampling"]["step_mm"],0.05)
                self.assertTrue(all(m.gm.dist(s.b,t.a)<1e-3 for s,t in zip(c,c[1:]+c[:1])))
                if shape=="double":
                    self.assertEqual(len(c),4)
                    for s,rad in zip(c,(R,r,R,r)):
                        self.assertAlmostEqual(s.r,rad,places=3)
                    self.assertTrue(all(isinstance(s,m.gm.Arc) for s in c))
                else:
                    ref=g.dimensions(g.prepare("double",r,R)[0])
                    self.assertAlmostEqual(d["height_mm"],ref["height_mm"],places=3)
                    self.assertAlmostEqual(d["screen_separation_mm"],ref["screen_separation_mm"],places=3)

    def test_analytic_tangency(self):
        for r,R in m.cases("full"):
            c=g.two_arc(r,R)
            for a,b in zip(c,c[1:]+c[:1]):
                self.assertLess(m.gm.dist(a.b,b.a),1e-9)
                self.assertAlmostEqual(math.cos(a.start+a.sweep-b.start),1,places=10)

    def test_refinement_preserves_exact_coarse_mask(self):
        ph={"sampling":{"step_mm":0.025,"region":{"x0":0,"y0":0}}}
        original=[(0.1,0.1),(0.05,0.05)]
        dense=[(0.1,0.1),(0.025,0.025),(0.15,0.15)]
        with patch.object(m.femm_lua,"sampling_points",return_value=dense):
            got=m.refined_points({},ph,original)
        self.assertEqual(got,[(0.025,0.025),(0.05,0.05),(0.1,0.1)])

    def test_diagnostic_uses_fixed_pitch(self):
        geo,ph=m.prepare(4,120)
        pts=[(0,-19.8),(0,0.2),(-20.1,-6.8),(20.1,-6.8),(20.125,-6.8)]
        # Deliberately put the highest field on a 0.025-only point.
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"fake.out"
            p.write_text("".join(f"p {x} {y} 0 {i*1e6} 0\n" for i,(x,y) in enumerate(pts,1)))
            maxima,n,coarse_n=m.diagnostic(p,geo,ph,pts)
        self.assertEqual(n,5)
        self.assertEqual(coarse_n,4)
        self.assertEqual(maxima["fine"]["E_kV_mm"],4)
        self.assertEqual(maxima["refined"]["E_kV_mm"],5)


if __name__=="__main__":
    unittest.main()
