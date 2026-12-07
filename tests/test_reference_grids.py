import itertools
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from reference_grids import T2_RADII, T5_RADII, T5_SWEEPS, inputs
from femm_lua import sampling_points
import geomodel as gm


class ReferenceGridsTest(unittest.TestCase):
    def test_grids_preserve_previous_coordinates(self):
        self.assertEqual(len(T2_RADII), 17)
        self.assertEqual(set(round(b - a, 8) for a, b in zip(T2_RADII, T2_RADII[1:])), {0.05})
        self.assertTrue({4.25, 4.4, 4.6} <= set(T2_RADII))
        pairs = set(itertools.product(T5_RADII, T5_SWEEPS))
        self.assertEqual(len(pairs), 288)
        self.assertTrue(set(itertools.product([1, 2, 3, 4], [30, 50, 80, 120])) <= pairs)
        self.assertEqual(set(b - a for a, b in zip(T5_RADII, T5_RADII[1:])), {1})
        self.assertEqual(set(b - a for a, b in zip(T5_SWEEPS, T5_SWEEPS[1:])), {10})

    def test_t5_domain_gaps_and_sampling_envelope_for_all_shapes(self):
        domains = set()
        for r, R in itertools.product(T5_RADII, T5_SWEEPS):
            with self.subTest(r=r, R=R):
                geo, ph = inputs("T5", r, R)
                contours = gm.objects_contours(geo)
                outer = gm.bbox(contours["air_region"])
                domains.add(outer)
                _, bot, _, top = gm.bbox(contours["strip_conductor"])
                top_plane = gm.bbox(contours["ground_plane_top"])
                bottom_plane = gm.bbox(contours["ground_plane_bottom"])
                self.assertGreaterEqual(outer[3] - top_plane[3], 10)
                # SVG export rounds the coordinates before parsing the arcs back.
                self.assertAlmostEqual(top_plane[1] - top, 6, delta=1e-4)
                self.assertAlmostEqual(bot - bottom_plane[3], 6, delta=1e-4)
                region = ph["sampling"]["region"]
                self.assertLessEqual(region["y0"] - bottom_plane[3], 0.2 + 1e-8)
                self.assertGreaterEqual(region["y1"], top_plane[1] - 1e-8)
        self.assertEqual(len(domains), 1)

    def test_sampler_reaches_both_gaps_even_when_top_moves_beyond_old_window(self):
        geo, ph = inputs("T5", 18, 30)
        pts = [y for x, y in sampling_points(geo, ph) if x == 0]
        self.assertTrue(any(-19 < y < -15 for y in pts))
        self.assertTrue(any(23 < y < 27 for y in pts))
        self.assertFalse(any(-13 < y < 22 for y in pts))


if __name__ == "__main__":
    unittest.main()
