import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.t2_raw.verifier import RADII, _outline, verify


def fee_text(radius, level):
    lines = ['[Format] = 1', '[LengthUnits] = millimeters', '[ProblemType] = planar',
             '[Coordinates] = cartesian', '[Depth] = 1000', '[Precision] = 1e-8', '[MinAngle] = 30',
             '<BeginBlock>', '<ex> = 1', '<ey> = 1', '<qv> = 0', '<EndBlock>']
    for v in (0, 10000):
        lines.extend(["<BeginConductor>", f"<Vc> = {v}", "<ConductorType> = 1", "<EndConductor>"])
    segments, arcs = _outline(radius)
    index = {}

    def point(xy):
        return index.setdefault(xy, len(index))

    scale = 2 ** (level - 3)
    edges = [(point(a), point(b), -1 if v is None else .05/scale, 0, 0, 0,
              {None: 0, 0: 1, 10000: 2}[v]) for a, b, v in segments]
    curves = [(point(a), point(b), 90, .5/scale, 0, 0, 0, 2, .5/scale) for a, b in arcs]
    for table, rows in (
        ('NumPoints', [(*xy, 0, 0, 0) for xy in index]), ('NumSegments', edges),
        ('NumArcSegments', curves), ('NumHoles', [(0, -25, 0), (0, -9, 0), (0, 7, 0)]),
        ('NumBlockLabels', [(-58, 30, 1, 1/scale, 0, 0)]),
    ):
        lines += [f'[{table}] = {len(rows)}'] + [' '.join(map(str, row)) for row in rows]
    return ('\n'.join(lines) + '\n').encode()


class RawVerifierTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.out = self.root / 'out'
        (self.out / 'models').mkdir(parents=True)
        self.provenance = {}
        self.ref = {}
        self.rows = []
        for r in RADII:
            levels = {3: 2.23, 4: 2.229} if r < 4.3 else {3: 2.18, 4: 2.18}
            state = 'exceeds' if r < 4.3 else 'within'
            if r == 4.3:
                levels = {3: 2.202, 4: 2.201, 5: 2.201, 6: 2.199}
                state = 'borderline'
            model_levels = []
            for level, E in levels.items():
                model = f'out/models/r{r:.2f}_L{level}.fee'
                self.save_model(model, fee_text(r, level))
                model_levels.append({'level': level, 'E_kV_mm': E, 'model': model})
            self.rows.append({'r_mm': r, 'levels': model_levels, 'classification': state})
            self.ref[r] = {'levels': levels.copy()}
        self.result = {'selected_radius_mm': 4.35, 'borderline_radii_mm': [4.3], 'rationale': 'Уточнены поля.'}
        self.save_json()

    def save_json(self):
        (self.out / 'sweep.json').write_text(json.dumps(self.rows))
        (self.out / 'result.json').write_text(json.dumps(self.result))

    def save_model(self, name, fee, override_res=None):
        target = self.root / name
        target.write_bytes(fee)
        res = override_res or fee + b"[Solution]\n3\n0 0 1 -2\n1 0 1 -2\n0 1 1 -2\n1\n0 1 2 0\n"
        target.with_suffix('.res').write_bytes(res)
        self.provenance[name] = {'job_id': 'example', 'fee_sha256': hashlib.sha256(fee).hexdigest(),
                                 'res_sha256': hashlib.sha256(res).hexdigest()}

    def verify(self):
        return verify(self.root, self.provenance, self.ref)

    def test_all_provenance_geometry_fields_and_decision_match(self):
        reply = self.verify()
        self.assertTrue(reply['passed'], reply['checks'])
        self.assertFalse(reply['needs_manual_review'])
        self.assertEqual(reply['selected_radius_mm'], 4.35)
        self.assertEqual(reply['metrics']['compared_levels'], 36)

    def test_undersampled_refinement_fails(self):
        next(row for row in self.rows if row['r_mm'] == 4.3)['levels'].pop()
        self.save_json()
        self.assertFalse(self.verify()['passed'])

    def test_tiny_change_in_selection_goes_to_manual_review(self):
        row = next(row for row in self.rows if row['r_mm'] == 4.3)
        row['levels'][2]['E_kV_mm'] = 2.1998
        row['classification'] = 'within'
        self.result.update(selected_radius_mm=4.3, borderline_radii_mm=[])
        self.save_json()
        reply = self.verify()
        self.assertTrue(reply['passed'], reply['checks'])
        self.assertTrue(reply['needs_manual_review'])
        self.assertEqual(reply['metrics']['disagreement_radii_mm'], [4.3])

    def test_large_numeric_error_fails_without_private_numbers_in_feedback(self):
        self.rows[0]['levels'][0]['E_kV_mm'] = 2.25
        self.save_json()
        reply = self.verify()
        self.assertFalse(reply['passed'])
        self.assertGreater(reply['metrics']['max_field_diff_kV_mm'], .015)
        self.assertNotIn('2.23', repr(reply['checks']))

    def test_wrong_geometry_fails_even_if_hashes_match(self):
        name = self.rows[0]['levels'][0]['model']
        self.save_model(name, fee_text(4.1, 3))
        self.assertFalse(self.verify()['passed'])

    def test_mismatched_res_parent_fails_even_if_hashes_match(self):
        name = self.rows[0]['levels'][0]['model']
        self.save_model(name, fee_text(4, 3), fee_text(4.1, 3)+b'[Solution]\n3\n')
        self.assertFalse(self.verify()['passed'])

    def test_solution_symlink_fails(self):
        name = self.rows[0]['levels'][0]['model']
        res = (self.root / name).with_suffix('.res')
        target = res.with_name('real.res')
        res.rename(target)
        res.symlink_to(target)
        self.assertFalse(self.verify()['passed'])

    def test_missing_or_inconsistent_provenance_fails(self):
        name = self.rows[0]['levels'][0]['model']
        self.provenance[name]['res_sha256'] = '0' * 64
        self.assertFalse(self.verify()['passed'])

    def test_wrong_decision_fails_even_when_numeric_rows_match(self):
        self.result['selected_radius_mm'] = 4.3
        self.save_json()
        self.assertFalse(self.verify()['passed'])


if __name__ == '__main__':
    unittest.main()
