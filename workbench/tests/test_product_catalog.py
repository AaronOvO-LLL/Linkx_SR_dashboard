"""Real admin persistence, release contracts and project snapshot boundaries."""
import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import app as web
from core import accounts, db, paths, product_catalog as catalog, repo
from core.config import field_config, field_map, list_products
from core.generate import build_context, render_artifact
from core.validate import validate
from services import survey
from tests import test_input_modes


class ProductCatalogTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_input_modes.InputModeTests()
        self.fixture.setUp()
        self.output_patch = patch.object(paths, 'OUTPUT_DIR', str(Path(self.fixture.tmp.name) / 'outputs'))
        self.output_patch.start()
        self.admin = accounts.create_user('catalog_admin', '配置管理员', 'dept1', 'test-secret-123', 'admin')
        self.normal = accounts.create_user('catalog_user', '普通用户', 'dept1', 'test-secret-123')
        self.dept_admin = accounts.create_user('catalog_dept', '分部管理员', 'dept1', 'test-secret-123', 'dept_admin')
        self.client = self.login('catalog_admin')

    def tearDown(self):
        self.output_patch.stop()
        self.fixture.tearDown()

    def login(self, name):
        c = web.app.test_client()
        c.get('/login')
        with c.session_transaction() as s:
            token = s['csrf_token']
        c.post('/login', data={'username': name, 'password': 'test-secret-123', 'csrf_token': token})
        return c

    def post(self, action, body, client=None):
        c = client or self.client
        with c.session_transaction() as s:
            token = s.get('csrf_token', '')
        return c.post('/admin/products/config/' + action, json=body, headers={'X-CSRF-Token': token})

    def state(self):
        r = self.client.get('/admin/products/config')
        self.assertEqual(r.status_code, 200)
        return r.json

    def save(self, products, revision=None):
        if revision is None:
            revision = self.state()['revision']
        r = self.post('save', {'products': products, 'revision': revision})
        self.assertEqual(r.status_code, 200, r.json)
        return r.json

    def publish(self, revision=None):
        r = self.post('publish', {'revision': self.state()['revision'] if revision is None else revision})
        self.assertEqual(r.status_code, 200, r.json)
        return r.json

    def test_admin_only_csrf_and_navigation(self):
        self.assertEqual(self.client.get('/admin/products').status_code, 200)
        self.assertIn('/admin/products', self.client.get('/projects').get_data(as_text=True))
        self.assertEqual(self.client.post('/admin/products/config/save', json={}).status_code, 403)
        for c in (self.fixture.client, self.login('catalog_user'), self.login('catalog_dept')):
            for route in ('/admin/products', '/admin/products/config'):
                self.assertEqual(c.get(route).status_code, 403)
            self.assertEqual(self.post('save', {'revision': 0, 'products': []}, c).status_code, 403)
            self.assertEqual(self.post('publish', {'revision': 0}, c).status_code, 403)

    def test_draft_then_publish_keeps_old_project_contract_and_answers(self):
        old = repo.add_product(self.fixture.project['id'], 'safety_butler')
        survey.save_field_value(old, self.fixture.project, {'key': 'project_name', 'value': '历史项目名称'})
        old_model = field_config(old)
        doc = self.state()
        p = next(p for p in doc['state']['products'] if p['product_type'] == 'safety_butler')
        p['fields'].append({'key': 'custom_rule', 'label': '新增必填数字', 'group': p['groups'][0]['key'],
                            'type': 'number', 'unit': '台', 'required': True, 'validate': {'min': 2, 'max': 9, 'integer': True}, 'extract': {'mode': 'manual'}})
        # Unreferenced simple fields may be removed; historical model stays intact.
        p['fields'] = [f for f in p['fields'] if f['key'] != 'highlights']
        saved = self.save(doc['state']['products'])
        self.assertNotIn('custom_rule', field_map('safety_butler'))
        self.assertEqual(self.client.get('/admin/products/config').json['revision'], saved['revision'])
        published = self.publish()
        self.assertEqual(published['release'], 1)
        self.assertEqual(field_config(old), old_model)
        self.assertIn('highlights', field_map(old))
        self.assertNotIn('custom_rule', field_map(old))
        self.assertEqual(json.loads(repo.field_values(old['id'])['project_name']['value_json']), '历史项目名称')
        new_project = repo.create_project('dept1', {'name': '新版项目'})
        new = repo.add_product(new_project['id'], 'safety_butler')
        self.assertIn('custom_rule', field_map(new))
        self.assertNotIn('highlights', field_map(new))
        self.assertEqual(new['template_version'], 'catalog-1')
        self.assertIn('custom_rule', {x['field'] for x in validate(new['id'], 'safety_butler')[1]})
        survey.save_field_value(new, new_project, {'key': 'custom_rule', 'value': 1})
        self.assertTrue(any(i['field'] == 'custom_rule' for i in validate(new['id'], 'safety_butler')[1]))
        ctx = build_context(new['id'], 'safety_butler')
        self.assertEqual(ctx['meta']['field_template_version'], 'catalog-1')
        self.assertIn('custom_rule', ctx['detail'])
        self.assertEqual(self.client.get('/p/'+old['id']+'/review').status_code, 200)
        self.assertEqual(self.client.get('/p/'+new['id']+'/review').status_code, 200)

    def test_invalid_and_concurrent_saves_are_atomic(self):
        doc = self.state()
        invalid = copy.deepcopy(doc['state']['products'])
        invalid[0]['fields'].append(invalid[0]['fields'][0])
        response = self.post('save', {'products': invalid, 'revision': doc['revision']})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.state(), doc)
        p = doc['state']['products']
        p[0]['name'] = '修改后的名称'
        saved = self.save(p)
        stale = self.post('save', {'products': p, 'revision': doc['revision']})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.post('publish', {'revision': doc['revision']}).status_code, 409)
        self.assertEqual(self.state(), saved)
        bad = copy.deepcopy(p)
        bad[0]['product_type'] = '../../other'
        self.assertEqual(self.post('save', {'products': bad, 'revision': saved['revision']}).status_code, 400)

    def test_first_release_freezes_legacy_instances_without_snapshots(self):
        old = repo.add_product(self.fixture.project['id'], 'asset_butler')
        before = field_config(old)
        db.execute('DELETE FROM project_field_templates WHERE project_product_id=?', (old['id'],))
        self.state()
        self.publish()
        after = field_config(old)
        for key in ('fields', 'groups', 'sections', 'template_version'):
            self.assertEqual(after[key], before[key])
        self.assertEqual(len(field_config('asset_butler')['sections']), 3)

    def test_shared_schema_and_cross_field_references_cannot_be_broken(self):
        doc = self.state()
        products = copy.deepcopy(doc['state']['products'])
        p = next(p for p in products if p['product_type'] == 'safety_butler')
        field = next(f for f in p['fields'] if f['key'] == 'project_source')
        field['options'].append({'value': '破坏共享选项'})
        self.assertEqual(self.post('save', {'products': products, 'revision': doc['revision']}).status_code, 400)
        products = copy.deepcopy(doc['state']['products'])
        clone_product = copy.deepcopy(products[0])
        clone_product['product_type'] = 'invalid_private_copy'
        next(f for f in clone_product['fields'] if f.get('value_scope') == 'project')['value_scope'] = 'product'
        products.append(clone_product)
        self.assertEqual(self.post('save', {'products': products, 'revision': doc['revision']}).status_code, 400)
        products = copy.deepcopy(doc['state']['products'])
        products[0]['fields'][0]['required_if'] = {'field': 'missing_field', 'operator': 'equals', 'value': '是'}
        self.assertEqual(self.post('save', {'products': products, 'revision': doc['revision']}).status_code, 400)
        self.assertEqual(self.state(), doc)

    def test_copied_product_is_usable_and_cannot_import_capabilities(self):
        doc = self.state()
        source = next(p for p in doc['state']['products'] if p['product_type'] == 'asset_butler')
        p = copy.deepcopy(source)
        p.update(product_type='managed_copy', name='新产品', status='active', capabilities=['proposal_ppt'])
        doc['state']['products'].append(p)
        self.save(doc['state']['products'])
        self.publish()
        actual = next(p for p in list_products() if p['product_type'] == 'managed_copy')
        self.assertNotIn('proposal_ppt', actual['capabilities'])
        pp = repo.add_product(self.fixture.project['id'], 'managed_copy')
        self.assertEqual(len(field_config(pp)['fields']), len(p['fields']))
        self.assertEqual(self.client.get('/p/'+pp['id']+'/review').status_code, 200)
        files = render_artifact(pp['id'], 'managed_copy', 'survey_result')
        self.assertEqual({f['format'] for f in files}, {'md', 'html'})
        survey.save_field_value(pp, self.fixture.project, {'key': 'asset_customer_name', 'value': '新产品客户'})
        self.assertEqual(json.loads(repo.field_values(pp['id'])['asset_customer_name']['value_json']), '新产品客户')

    def test_used_product_cannot_be_deleted_and_disabled_cannot_be_added(self):
        pp = repo.add_product(self.fixture.project['id'], 'safety_butler')
        doc = self.state()
        self.save([p for p in doc['state']['products'] if p['product_type'] != 'safety_butler'])
        r = self.post('publish', {'revision': self.state()['revision']})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.state()['release'], 0)
        self.assertEqual(self.post('discard', {'revision': self.state()['revision']}).status_code, 200)
        products = self.state()['state']['products']
        next(p for p in products if p['product_type'] == 'safety_butler')['status'] = 'inactive'
        self.save(products)
        self.publish()
        with self.assertRaises(ValueError):
            repo.add_product(self.fixture.project['id'], 'safety_butler')
        self.assertEqual(self.client.get('/p/'+pp['id']+'/review').status_code, 200)
        copied = repo.copy_project(self.fixture.project['id'])
        self.assertEqual(field_config(repo.list_products(copied['id'])[0]), field_config(pp))


if __name__ == '__main__':
    unittest.main()
