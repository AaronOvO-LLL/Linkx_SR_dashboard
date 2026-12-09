"""第二页公共字段分组、确认状态及历史字段快照适配。"""
import json
import unittest
from zipfile import ZipFile
from lxml import etree as ET

from core import db, pptx, repo
from services import project_overview, proposal_ppt, survey
from tests import test_input_modes


class ProjectOverviewTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_input_modes.InputModeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.pp = repo.ensure_product(self.fixture.project['id'], 'energy_butler')

    def save(self, key, value):
        survey.save_field_value(self.pp, self.fixture.project, {'key': key, 'value': value})

    def test_groups_are_independent_and_only_confirmed_facts_are_displayed(self):
        self.save('project_video_status', ['多轮多品牌建成'])
        self.save('project_energy_status', ['已有BA系统', '已有BMS系统', '带故障使用'])
        self.save('project_fire_status', ['已经具备智慧消防系统', '已经接入城市消防远程监控系统'])
        self.save('project_owner', '虚构项目业主')
        self.save('building_area', 0)
        values = project_overview.from_project(self.pp)
        self.assertEqual(values['video_construction'], '多轮多品牌建成')
        self.assertEqual(values['video_coverage'], '')
        self.assertEqual(values['energy_systems'], '已有BA系统、已有BMS系统')
        self.assertEqual(values['energy_usage'], '带故障使用')
        self.assertIn('城市消防远程监控系统', values['project_fire_status'])
        self.assertEqual(values['building_area'], '0m²')
        project = repo.create_project('dept1', {'name': '仅提取未确认'})
        pp = repo.ensure_product(project['id'], 'energy_butler')
        repo.upsert_field_value(pp['id'], 'project_video_status', '["多轮多品牌建成"]',
                                'extracted', None, '', 'ai', pp['template_version'])
        self.assertEqual(project_overview.from_project(pp)['video_construction'], '')

    def test_history_snapshot_is_not_silently_upgraded_or_filled_from_product_specific_fields(self):
        self.save('energy_automation_systems', ['BA'])
        row = db.query_one('SELECT model_json FROM project_field_templates WHERE project_product_id=?', (self.pp['id'],))
        model = json.loads(row['model_json'])
        model['fields'] = [f for f in model['fields'] if f['key'] not in
                           ('project_video_status', 'project_fire_status', 'project_energy_status')]
        original = json.dumps(model, ensure_ascii=False)
        db.execute('UPDATE project_field_templates SET model_json=? WHERE project_product_id=?', (original, self.pp['id']))
        self.assertEqual(project_overview.from_project(self.pp)['energy_systems'], '')
        self.assertEqual(db.query_one('SELECT model_json FROM project_field_templates WHERE project_product_id=?',
                                     (self.pp['id'],))['model_json'], original)

    def test_native_page_contains_project_name_and_three_sections_without_technical_keys(self):
        self.save('project_video_status', ['一次性建成', '覆盖完全'])
        self.save('project_energy_status', ['已有IBMS系统', '正常使用'])
        draft = proposal_ppt.defaults(self.pp, self.fixture.project)
        with ZipFile(proposal_ppt.generate(draft)) as deck:
            part = pptx.slide_index(deck)['project']
            root = ET.fromstring(deck.read(part))
            text = pptx.text_of(root)
            for expected in ('项目空间特点', '项目业务特点', '项目信息化建设现状',
                             '视频监控', '消防系统', '能源管理', '已有IBMS系统', '正常使用', '覆盖完全', '待确认'):
                self.assertIn(expected, text)
            for technical in ('project_video_status', 'site_address', '{{', '项目基础情况'):
                self.assertNotIn(technical, text)
            names = [node.get('name') for node in root.findall('.//p:cNvPr', pptx.NS)]
            self.assertIn('overview.video_construction', names)
            ids = [node.get('id') for node in root.findall('.//p:cNvPr', pptx.NS)]
            self.assertEqual(len(ids), len(set(ids)))

    def test_actual_templates_contain_approved_front_pages_and_no_obsolete_page(self):
        from services import energy_proposal
        for path, prefix in ((proposal_ppt.TEMPLATE, ''), (energy_proposal.TEMPLATE, 'energy.')):
            with self.subTest(template=path), ZipFile(path) as deck:
                index = pptx.slide_index(deck)
                self.assertEqual(list(index)[:2], [prefix + 'cover', prefix + 'project'])
                self.assertNotIn('project.smart_status', index)
                root = ET.fromstring(deck.read(index[prefix + 'project']))
                text = pptx.text_of(root)
                for expected in ('项目空间特点', '项目业务特点', '项目信息化建设现状',
                                 '{{overview.project_owner}}', '{{overview.video_construction}}',
                                 '{{overview.project_fire_status}}', '{{overview.energy_usage}}'):
                    self.assertIn(expected, text)
                rels = ET.fromstring(deck.read(pptx.rels_path(index[prefix + 'project'])))
                with self.assertRaisesRegex(ValueError, '模板标记'):
                    pptx.render_package(deck, [(index[prefix + 'project'], root, rels)])


if __name__ == '__main__':
    unittest.main()
