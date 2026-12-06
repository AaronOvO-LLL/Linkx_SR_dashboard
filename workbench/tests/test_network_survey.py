"""Network survey uses real project-shared fields, exports and access boundaries."""
import json
import unittest
from openpyxl import load_workbook
from core import repo
from core.config import field_config, field_map
from core.generate import build_context
from core.validate import validate
from services import survey_export
from tests.test_input_modes import InputModeTests


class NetworkSurveyTests(unittest.TestCase):
    def setUp(self):
        self.fixture = InputModeTests()
        self.fixture.setUp()
        self.client = self.fixture.client
        self.project = self.fixture.project
        self.safety = repo.ensure_product(self.project['id'], 'safety_butler')

    def tearDown(self):
        self.fixture.tearDown()

    def save(self, pp, key, value, status=200):
        r = self.client.post('/p/%s/field' % pp['id'], json={'key': key, 'value': value})
        self.assertEqual(r.status_code, status, r.get_data(as_text=True))
        return r

    def test_share_across_all_butlers_and_isolate_projects(self):
        self.save(self.safety, 'net_mode', '一体机部署（纯内网）')
        self.save(self.safety, 'net_smart_distance', 12.5)
        self.save(self.safety, 'net_restrictions', ['内网属于受控网络'])
        for product in ('safety_butler','fire_butler','device_butler','energy_butler','asset_butler'):
            pp = repo.ensure_product(self.project['id'], product)
            values = repo.field_values(pp['id'])
            self.assertEqual(json.loads(values['net_smart_distance']['value_json']), 12.5)
            self.assertEqual(values['net_mode']['protected'], 1)
            self.assertEqual(field_map(product)['net_mode']['value_scope'], 'project')
            self.assertEqual([s['key'] for s in field_config(product)['sections']][:2], ['project','pre_network'])
            html = self.client.get('/p/%s/review' % pp['id']).get_data(as_text=True)
            self.assertIn('network-survey.js', html)
            self.assertIn('id="field-net_mode"', html)
        other = repo.create_project('dept1', {'name':'other'})
        pp = repo.ensure_product(other['id'], 'safety_butler')
        self.assertNotIn('net_mode', repo.field_values(pp['id']))
        self.save(pp, 'net_mode', '常规部署（通外网）')
        self.assertEqual(json.loads(repo.field_values(self.safety['id'])['net_mode']['value_json']), '一体机部署（纯内网）')

    def test_refresh_export_clear_and_shared_revision(self):
        before = repo.project_fields_revision(self.project['id'])
        self.save(self.safety, 'net_engineer', '网络王工')
        fire = repo.ensure_product(self.project['id'], 'fire_butler')
        self.assertGreater(repo.project_fields_revision(self.project['id']), before)
        self.assertIn('网络王工', self.client.get('/p/%s/review' % fire['id']).get_data(as_text=True))
        stream, _ = survey_export.export_survey(fire)
        wb = load_workbook(stream)
        self.assertTrue(any(r[0]=='前期网络踏勘' and r[3]=='网络王工' for r in wb['调研结果'].values))
        wb.close()
        self.save(fire, 'net_engineer', '')
        self.assertEqual(json.loads(repo.field_values(self.safety['id'])['net_engineer']['value_json']), '')

    def test_reject_bad_choices_and_unauthorized_project_access(self):
        self.save(self.safety, 'net_mode', 'unsupported', 400)
        self.save(self.safety, 'net_restrictions', 'bad shape', 400)
        foreign = repo.create_project('dept2', {'name':'restricted'})
        pp = repo.ensure_product(foreign['id'], 'safety_butler')
        self.assertEqual(self.client.get('/p/%s/review' % pp['id']).status_code, 403)
        self.save(pp, 'net_engineer', 'forbidden', 403)

    def test_inactive_drafts_preserved_but_not_validated_or_exported_as_current(self):
        self.save(self.safety, 'net_mode', '常规部署（通外网）')
        self.save(self.safety, 'net_wan_distance', -5)
        self.assertTrue(any(i['field']=='net_wan_distance' for i in validate(self.safety['id'],'safety_butler')[1]))
        self.save(self.safety, 'net_mode', '一体机部署（纯内网）')
        self.assertFalse(any(i['field']=='net_wan_distance' for i in validate(self.safety['id'],'safety_butler')[1]))
        context = build_context(self.safety['id'], 'safety_butler')
        self.assertIsNone(context['data']['net_wan_distance'])
        self.assertFalse(context['detail']['net_wan_distance']['applicable'])
        self.assertEqual(json.loads(repo.field_values(self.safety['id'])['net_wan_distance']['value_json']), -5)
        stream, _ = survey_export.export_survey(self.safety)
        wb = load_workbook(stream)
        values = [r for r in wb['调研结果'].values if r[2]=='外网交换机距离（米）']
        self.assertIn('不适用', values[0][3])
        wb.close()


if __name__ == '__main__':
    unittest.main()
