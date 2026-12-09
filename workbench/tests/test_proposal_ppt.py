
"""方案入口、授权、最新母版及动态位置页回归。"""

from io import BytesIO
import posixpath
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from werkzeug.datastructures import MultiDict

from core import repo
from services import proposal_ppt, project_proposal
from core.config import field_map
from tests.survey_helpers import sample_value
from tests import test_input_modes


class ProposalPptTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_input_modes.InputModeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.client = self.fixture.client
        self.pp = repo.ensure_product(self.fixture.project['id'], proposal_ppt.PRODUCT_TYPE)
        self.base = f"/p/{self.pp['id']}"
        self.url = '/projects/' + self.fixture.project['id'] + '/proposal-ppt'
        self.assertEqual(self.client.get('/projects/' + self.fixture.project['id']).status_code, 200)
        with self.client.session_transaction() as session:
            self.csrf = session['csrf_token']

    def form(self):
        return MultiDict([('csrf_token', self.csrf), ('title', '测试 & 园区')])

    def export(self, form):
        draft, errors = proposal_ppt.read_form(form)
        self.assertFalse(errors, errors)
        return ZipFile(proposal_ppt.generate(draft))

    def slides(self, deck):
        ns = proposal_ppt.NS
        presentation = ET.fromstring(deck.read('ppt/presentation.xml'))
        rels = ET.fromstring(deck.read('ppt/_rels/presentation.xml.rels'))
        targets = {r.get('Id'): 'ppt/' + r.get('Target') for r in rels}
        return [ET.fromstring(deck.read(targets[item.get('{'+ns['r']+'}id')]))
                for item in presentation.find('p:sldIdLst', ns)]

    def text(self, root):
        return ''.join(run.text or '' for run in root.findall('.//a:t', proposal_ppt.NS))

    def key(self, root):
        return root.find('p:cSld', proposal_ppt.NS).get('name')

    def test_entry_is_project_level_and_incomplete_products_are_disabled(self):
        html = self.client.get('/projects/' + self.fixture.project['id']).get_data(as_text=True)
        self.assertIn('生成完整方案 PPT', html)
        self.assertIn('disabled', html.split('name="products"')[1].split('>')[0])
        self.assertIn('查看待补充内容', html)
        for endpoint in ('preview', 'result'):
            self.assertNotIn('配置安全方案 PPT', self.client.get(f'{self.base}/{endpoint}').get_data(as_text=True))
        legacy = self.client.get(self.base + '/proposal-ppt')
        self.assertEqual(legacy.status_code, 303)
        self.assertTrue(legacy.location.endswith('#proposal'))

    def fill(self, pp):
        for key, field in field_map(pp['product_type']).items():
            response = self.client.post('/p/' + pp['id'] + '/field', json={'key': key, 'value': sample_value(field)})
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:300])

    def test_ready_selection_downloads_one_combined_project_deck(self):
        fire = repo.ensure_product(self.fixture.project['id'], 'fire_butler')
        self.fill(self.pp)
        self.fill(fire)
        ready = project_proposal.options(self.fixture.project['id'])
        self.assertTrue(all(item['ready'] for item in ready), ready)
        response = self.client.post(self.url, data=MultiDict([
            ('csrf_token', self.csrf), ('products', self.pp['id']), ('products', fire['id'])]))
        self.assertEqual(response.status_code, 200, response.data[:300])
        self.assertEqual(response.mimetype, proposal_ppt.MIME_TYPE)
        with ZipFile(BytesIO(response.data)) as deck:
            keys = [self.key(root) for root in self.slides(deck)]
            self.assertEqual(keys.count('cover'), 1)
            self.assertEqual(keys.count('project'), 1)
            self.assertEqual(keys.count('architecture'), 1)
            self.assertEqual(keys.count('delivery'), 1)
            self.assertEqual(keys.count('close'), 1)
            self.assertIn('security.workflow', keys)
            self.assertIn('fire.maintenance', keys)
            self.assertEqual(sum(key.startswith('fire.') for key in keys), 7)
            self.assertFalse(any('{{' in self.text(root) for root in self.slides(deck)))
        # A completed project may still choose only one product.
        response = self.client.post(self.url, data={'csrf_token':self.csrf, 'products':fire['id']})
        with ZipFile(BytesIO(response.data)) as deck:
            keys = [self.key(root) for root in self.slides(deck)]
            self.assertTrue(any(key.startswith('fire.') for key in keys))
            self.assertFalse(any(key.startswith('security.') for key in keys))

    def test_export_respects_sections_and_paginates_positions(self):
        focus = [{'room_name': '入口', 'algorithms': ['周界入侵']}]
        self.assertEqual(self.client.post(self.base + '/field', json={
            'key': 'security_focus_survey', 'value': focus,
        }).status_code, 200)
        data = self.form()
        data.add('demo', '1')
        for number in range(1, 6):
            for key, value in zip(proposal_ppt.ROW_KEYS, (f'测试位置{number}', '周界入侵', '夜间')):
                data.add(key, value)
        with self.export(data) as deck:
            self.assertIsNone(deck.testzip())
            slides = self.slides(deck)
            keys = [self.key(root) for root in slides]
            self.assertEqual(len(slides), 16)
            self.assertNotIn('project', keys)
            self.assertNotIn('delivery', keys)
            self.assertNotIn('cockpit.overview', keys)
            self.assertFalse(any(key.startswith('fire.') for key in keys))
            self.assertEqual(keys.count('security.plan'), 2)
            self.assertEqual(keys.count('security.location'), 5)
            self.assertEqual(keys[keys.index('security.overview') + 1], 'security.workflow')
            self.assertIn('测试 & 园区', self.text(slides[0]))
            plans = [root for root in slides if self.key(root) == 'security.plan']
            self.assertIn('测试位置4', self.text(plans[0]))
            self.assertIn('测试位置5', self.text(plans[1]))
            self.assertEqual(sum(name.endswith('proposal_perimeter_intrusion.png')
                                 for name in deck.namelist()), 1)
            self.assertFalse(any('{{' in self.text(root) for root in slides))
            self.assertFalse(any(name.lower().endswith('.gif') for name in deck.namelist()))

    def test_full_outline_and_no_reference_project_data(self):
        data = self.form()
        data.add('sections', 'analysis')
        data.add('sections', 'delivery')
        data.add('overview', '已核实园区客观基础信息')
        data.add('system_monitor_current', '已有网络摄像头')
        for key, value in zip(proposal_ppt.ROW_KEYS, ('北门', '其他算法', '全天')):
            data.add(key, value)
        data.add('pain', '测试现场问题')
        data.add('action', '现场核查')
        with self.export(data) as deck:
            slides = self.slides(deck)
            keys = [self.key(root) for root in slides]
            self.assertEqual(len(slides), 13)
            self.assertEqual(keys[keys.index('project') + 1], 'architecture')
            self.assertNotIn('project.smart_status', keys)
            all_text = ''.join(self.text(root) for root in slides)
            self.assertNotIn('各学院', all_text)
            self.assertNotIn('9号楼', all_text)
            self.assertIn('测试现场问题', all_text)
            project = next(root for root in slides if self.key(root) == 'project')
            self.assertNotIn('需求', self.text(project))
            architecture = next(root for root in slides if self.key(root) == 'architecture')
            self.assertNotIn('消防', self.text(architecture))
            self.assertNotIn('驾驶舱', self.text(architecture))

    def test_all_product_decks_use_editable_shared_reference_cover(self):
        from services import energy_proposal
        for products in (['safety_butler'], ['fire_butler'], ['energy_butler'],
                         ['safety_butler', 'fire_butler', 'energy_butler']):
            with self.subTest(products=products):
                draft, errors = proposal_ppt.read_form(self.form())
                self.assertFalse(errors)
                draft['products'] = products
                draft['sections'] = ['analysis', 'delivery']
                if 'energy_butler' in products:
                    draft['energy'] = dict(values={}, rows=[], automation=False)
                with ZipFile(proposal_ppt.generate(draft)) as deck:
                    pages = self.slides(deck)
                    self.assertEqual([self.key(p) for p in pages[:3]], ['cover', 'project', 'architecture'])
                    self.assertNotIn('project.smart_status', [self.key(p) for p in pages])
                    root = pages[0]
                    self.assertEqual(self.key(root), 'cover')
                    self.assertIn('测试 & 园区', self.text(root))
                    self.assertIn('灵石系统-方案汇报', self.text(root))
                    self.assertNotIn('行政学院', self.text(root))
                    self.assertNotIn('{{', self.text(root))
                    names = [node.get('name') for node in root.findall('.//p:cNvPr', proposal_ppt.NS)]
                    self.assertIn('field.cover.title', names)
                    self.assertIn('field.cover.month', names)
                    self.assertTrue(any(name.startswith('ppt/media/brand_') for name in deck.namelist()))

    def test_legacy_rows_merge_to_one_location_with_multiple_images(self):
        data = self.form()
        data.add('demo', '1')
        for algorithm in ('周界入侵', '机动车违停'):
            for key, value in zip(proposal_ppt.ROW_KEYS, ('入口', algorithm, '全天')):
                data.add(key, value)
        with self.export(data) as deck:
            locations = [root for root in self.slides(deck) if self.key(root) == 'security.location']
            self.assertEqual(len(locations), 1)
            self.assertIn('周界入侵；机动车违停', self.text(locations[0]))
            names = [p.get('name') for p in locations[0].findall('.//p:cNvPr', proposal_ppt.NS)]
            self.assertEqual(sum(n.startswith('asset.algorithm.') for n in names), 2)

    def test_package_references_and_ids_remain_valid(self):
        with self.export(self.form()) as deck:
            ids = []
            for name in deck.namelist():
                if name.startswith('ppt/slideMasters/') and name.endswith('.xml') and '/_rels/' not in name:
                    root = ET.fromstring(deck.read(name))
                    ids.extend(item.get('id') for item in root.findall('p:sldLayoutIdLst/p:sldLayoutId', proposal_ppt.NS))
                if not name.endswith('.rels'):
                    continue
                root = ET.fromstring(deck.read(name))
                relationship_ids = [rel.get('Id') for rel in root]
                self.assertEqual(len(relationship_ids), len(set(relationship_ids)))
                part = '' if name == '_rels/.rels' else name.replace('/_rels/', '/')[:-5]
                for rel in root:
                    if rel.get('TargetMode') == 'External':
                        continue
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(part), rel.get('Target'))).lstrip('/')
                    self.assertIn(target, deck.namelist())
            self.assertEqual(len(ids), len(set(ids)))

    def test_requires_project_access_readiness_selection_and_csrf(self):
        self.assertEqual(self.client.post(self.url, data={'products': self.pp['id']}).status_code, 403)
        for ids in ([], [self.pp['id']], ['foreign-product']):
            response = self.client.post(self.url, data=MultiDict([('csrf_token', self.csrf)] + [('products', v) for v in ids]))
            self.assertEqual(response.status_code, 303)
        with self.client.session_transaction() as session:
            session['dept_key'] = 'dept2'
        self.assertEqual(self.client.post(self.url, data={'csrf_token': self.csrf}).status_code, 403)

    def test_readiness_is_rechecked_after_data_changes_and_unsupported_template_is_disabled(self):
        self.fill(self.pp)
        self.assertTrue(project_proposal.options(self.fixture.project['id'])[0]['ready'])
        self.client.post(self.base + '/field', json={'key':'site_address', 'value':''})
        response = self.client.post(self.url, data={'csrf_token':self.csrf, 'products':self.pp['id']})
        self.assertEqual(response.status_code, 303)
        self.assertFalse(project_proposal.options(self.fixture.project['id'])[0]['ready'])
        asset = repo.ensure_product(self.fixture.project['id'], 'asset_butler')
        option = next(item for item in project_proposal.options(self.fixture.project['id']) if item['id'] == asset['id'])
        self.assertFalse(option['ready'])
        self.assertIn('标准方案模板尚未配置', option['reasons'])

    def test_filled_but_unconfirmed_required_field_cannot_generate(self):
        self.fill(self.pp)
        fields = field_map(self.pp['product_type'])
        key = next(key for key, field in fields.items() if field.get('required') and field.get('value_scope') != 'project')
        row = repo.field_values(self.pp['id'])[key]
        repo.upsert_field_value(self.pp['id'], key, row['value_json'], 'extracted', None, '',
                                'ai', row['template_version'])
        option = project_proposal.options(self.fixture.project['id'])[0]
        self.assertFalse(option['ready'])
        self.assertTrue(any('尚未确认' in reason for reason in option['reasons']))


if __name__ == '__main__':
    unittest.main()
