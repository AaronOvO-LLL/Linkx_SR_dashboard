"""能源入口、确认状态、模板原生合并及条件页回归。"""
from io import BytesIO
import json
import unittest
from zipfile import ZipFile

from werkzeug.datastructures import MultiDict

from core import db, pptx, product_catalog, repo
from services import project_proposal
from tests import test_proposal_ppt


class EnergyProposalPptTests(unittest.TestCase):
    def test_energy_template_body_headers_share_style_geometry_and_branding(self):
        from lxml import etree as ET
        from services import energy_proposal
        from tools.unify_energy_headers import TITLES
        expected = None
        with ZipFile(energy_proposal.TEMPLATE) as deck:
            index = pptx.slide_index(deck)
            for key in TITLES:
                root = ET.fromstring(deck.read(index[key]))
                title = pptx.named_shape(root, 'title')
                self.assertTrue(pptx.text_of(title).startswith('能源管家 | '))
                signature = (ET.tostring(title.find('p:spPr/a:xfrm', pptx.NS)),
                             [(r.get('sz'), r.get('b')) for r in title.findall('.//a:rPr', pptx.NS)])
                if expected is None:
                    expected = signature
                self.assertEqual(signature, expected, key)
                self.assertEqual(signature[1], [('2500', '1')])
                self.assertIsNotNone(pptx.named_shape(root, 'layout.header_rule'))
                ids = {node.get('id') for node in root.findall('.//p:cNvPr', pptx.NS)}
                for ref in root.findall('.//a:stCxn', pptx.NS) + root.findall('.//a:endCxn', pptx.NS):
                    self.assertIn(ref.get('id'), ids, key)

    def setUp(self):
        self.fixture = test_proposal_ppt.ProposalPptTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.client = self.fixture.client
        self.energy = repo.ensure_product(self.fixture.fixture.project['id'], 'energy_butler')

    def save(self, key, value):
        result = self.client.post('/p/' + self.energy['id'] + '/field', json={'key': key, 'value': value})
        self.assertEqual(result.status_code, 200, result.data[:300])

    def option(self):
        return next(item for item in project_proposal.options(self.energy['project_id'])
                    if item['id'] == self.energy['id'])

    def download(self, ids):
        response = self.client.post(self.fixture.url, data=MultiDict(
            [('csrf_token', self.fixture.csrf)] + [('products', identifier) for identifier in ids]))
        self.assertEqual(response.status_code, 200, response.data[:300])
        return ZipFile(BytesIO(response.data))

    def test_entry_is_available_but_incomplete_or_ineligible_data_is_blocked(self):
        self.assertNotIn('标准方案模板尚未配置', self.option()['reasons'])
        self.assertFalse(self.option()['ready'])
        self.fixture.fill(self.energy)
        self.assertTrue(self.option()['ready'], self.option())
        html = self.client.get('/projects/' + self.energy['project_id']).get_data(as_text=True)
        checkbox = html.split('value="' + self.energy['id'] + '"')[-1].split('>')[0]
        self.assertNotIn('disabled', checkbox)
        self.save('energy_system_types', ['其他系统（风冷机组等）'])
        self.assertFalse(self.option()['ready'])
        result = self.client.post(self.fixture.url, data={
            'csrf_token': self.fixture.csrf, 'products': self.energy['id']})
        self.assertEqual(result.status_code, 303)

    def test_energy_only_paginates_and_omits_unapproved_and_other_products(self):
        self.fixture.fill(self.energy)
        equipment = [dict(supply_area='区域' + str(i), building='测试楼', equipment='制冷主机',
                          brand='测试品牌', quantity=1, power_kw=0, cooling_kw=100, freq_type='定频', remark='')
                     for i in range(17)]
        self.save('energy_station_survey', [dict(room_name='测试冷站', energy_fee_over_1m='是',
                                                energy_equipment_list=equipment)])
        self.save('energy_consumption_history', '2025年测试冷站120万kWh，来源为独立电表')
        self.save('energy_metering_boundary', '仅测试冷站，不包含末端')
        self.save('energy_schedule', '每日八点至十八点')
        self.save('energy_scope', '仅改造冷站主机与冷冻泵')
        self.save('energy_automation_systems', ['未建设'])
        before = repo.field_values(self.energy['id'])
        with self.download([self.energy['id']]) as deck:
            roots = self.fixture.slides(deck)
            keys = [self.fixture.key(root) for root in roots]
            text = ''.join(self.fixture.text(root) for root in roots)
            self.assertEqual(keys.count('energy.equipment'), 3)
            self.assertIn('区域16', text)
            self.assertIn('120万kWh', text)
            self.assertIn('不包含末端', text)
            self.assertIn('每日八点至十八点', text)
            self.assertIn('仅改造冷站主机与冷冻泵', text)
            self.assertNotIn('{{', text)
            for key in ('energy.cover', 'energy.project', 'energy.close', 'energy.architecture',
                        'energy.forecast', 'energy.automation'):
                self.assertNotIn(key, keys)
            self.assertFalse(any(key.startswith(('security.', 'fire.', 'energy.case.')) for key in keys))
            architecture = roots[keys.index('architecture')]
            self.assertIn('能源管家', self.fixture.text(architecture))
            self.assertNotIn('安全管家', self.fixture.text(architecture))
            self.assertNotIn('消防', self.fixture.text(architecture))
            cells = roots[keys.index('energy.equipment')].findall('.//a:tbl/a:tr', pptx.NS)[1]
            self.assertEqual(pptx.text_of(cells.findall('a:tc', pptx.NS)[6]), '0')
            self.check_package(deck)
        self.assertEqual(before, repo.field_values(self.energy['id']))

    def check_package(self, deck):
        from lxml import etree as ET
        self.assertIsNone(deck.testzip())
        identifiers = []
        for name in deck.namelist():
            if '/slideMasters/' in name and name.endswith('.xml') and '/_rels/' not in name:
                root = ET.fromstring(deck.read(name))
                identifiers.extend(node.get('id') for node in root.findall('p:sldLayoutIdLst/p:sldLayoutId', pptx.NS))
            if not name.endswith('.rels'):
                continue
            root = ET.fromstring(deck.read(name))
            ids = [rel.get('Id') for rel in root]
            self.assertEqual(len(ids), len(set(ids)))
            part = '' if name == '_rels/.rels' else name.replace('/_rels/', '/')[:-5]
            if part.startswith('ppt/slides/') and part.endswith('.xml'):
                slide = ET.fromstring(deck.read(part))
                for element in slide.iter():
                    for attribute, value in element.attrib.items():
                        if attribute.startswith('{' + pptx.NS['r'] + '}'):
                            self.assertIn(value, ids, (part, attribute, value))
            for rel in root:
                if rel.get('TargetMode') != 'External':
                    self.assertIn(pptx.resolve(part, rel.get('Target')), deck.namelist())
        self.assertEqual(len(identifiers), len(set(identifiers)))

    def test_three_products_share_public_chapters_and_keep_original_themes(self):
        fire = repo.ensure_product(self.energy['project_id'], 'fire_butler')
        for pp in (self.fixture.pp, fire, self.energy):
            self.fixture.fill(pp)
        self.save('energy_automation_systems', ['BA', 'BMS'])
        with self.download([self.fixture.pp['id'], fire['id'], self.energy['id']]) as deck:
            roots = self.fixture.slides(deck)
            keys = [self.fixture.key(root) for root in roots]
            for key in ('cover', 'project', 'architecture', 'delivery', 'close'):
                self.assertEqual(keys.count(key), 1)
            for key in ('security.workflow', 'fire.maintenance', 'energy.equipment', 'energy.automation'):
                self.assertIn(key, keys)
            architecture = self.fixture.text(roots[keys.index('architecture')])
            for product in ('安全管家', '消防管家', '能源管家'):
                self.assertIn(product, architecture)
            self.assertTrue(any(name.startswith('ppt/theme/energy_') for name in deck.namelist()))
            self.check_package(deck)

    def test_unconfirmed_optional_values_are_not_used_and_required_confirmation_is_rechecked(self):
        self.fixture.fill(self.energy)
        for key, raw in (('energy_consumption_history', '不应导出的电量'), ('energy_automation_systems', ['BA'])):
            repo.upsert_field_value(self.energy['id'], key, json.dumps(raw, ensure_ascii=False),
                                    'extracted', None, '', 'ai', '1.0.0')
        with self.download([self.energy['id']]) as deck:
            roots = self.fixture.slides(deck)
            self.assertNotIn('energy.automation', [self.fixture.key(root) for root in roots])
            self.assertNotIn('不应导出的电量', ''.join(self.fixture.text(root) for root in roots))
        saved = repo.field_values(self.energy['id'])['energy_station_survey']
        repo.upsert_field_value(self.energy['id'], 'energy_station_survey', saved['value_json'],
                                'extracted', None, '', 'ai', saved['template_version'])
        self.assertFalse(self.option()['ready'])

    def test_previously_published_catalog_gets_runtime_capability_without_field_republication(self):
        state = product_catalog.read()
        row = db.query_one('SELECT published_json FROM product_catalog WHERE id=1')
        products = json.loads(row['published_json'])
        old = next(p for p in products if p['product_type'] == 'energy_butler')
        old['capabilities'] = [c for c in old['capabilities'] if c != 'proposal_ppt']
        old.pop('proposal_ppt', None)
        db.execute('UPDATE product_catalog SET published_json=? WHERE id=1', (json.dumps(products),))
        snapshot = product_catalog.snapshot(self.energy)
        self.fixture.fill(self.energy)
        self.assertTrue(self.option()['ready'], self.option())
        self.assertEqual(snapshot, product_catalog.snapshot(self.energy))
        self.assertEqual(state['revision'], product_catalog.read()['revision'])


if __name__ == '__main__':
    unittest.main()
