"""产品进度与人工评审的权限和版本回归。"""

import re
import unittest

from core import accounts, db, repo
from services import solution_review, survey
from tests import test_input_modes


class SolutionReviewTests(unittest.TestCase):
    def setUp(self):
        fixture = test_input_modes.InputModeTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        self.app = fixture.client.application
        self.project = fixture.project
        self.pid = self.project['id']
        self.url = f'/projects/{self.pid}/solution-review'
        self.fire = repo.add_product(self.pid, 'fire_butler')
        self.device = repo.add_product(self.pid, 'device_butler')
        self.client = self.client_as('dept_admin')

    def client_as(self, role, dept='dept1'):
        user = accounts.create_user(f'{dept}_{role}', role, dept, 'test-secret-123', role)
        client = self.app.test_client()
        with client.session_transaction() as session:
            session.update(user_id=user['id'], auth_version=user['auth_version'], csrf_token='test-token')
        return client

    def open_review(self):
        return self.client.post(self.url, data={'csrf_token': 'test-token'})

    def fill_fire(self, value):
        survey.save_field_value(self.fire, self.project, {'key': 'fire_duty_shifts', 'value': value})

    def decision_form(self, decision):
        page = self.open_review()
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        product_id = self.fire['id']
        fields = html.split(f'name="product_id" value="{product_id}"', 1)[1]
        token = re.search(r'name="review_token" value="([a-f0-9]+)"', fields)[1]
        return dict(csrf_token='test-token', product_id=product_id, decision=decision, review_token=token)

    def test_independent_stages_and_preview_match(self):
        self.fill_fire('现场两班两岗')
        rows = self.client.get('/projects').get_data(as_text=True)
        self.assertEqual(rows.count('class="product-stages'), 2)
        self.assertRegex(rows, r'aria-current="step"\s*>踏勘阶段')
        self.assertRegex(rows, r'aria-current="step"\s*>产品创建')
        self.assertNotIn('class="proj-prog"', rows)

        preview = self.client.get(f'/p/{self.fire["id"]}/preview').get_data(as_text=True)
        response = self.open_review()
        self.assertEqual(response.status_code, 200)
        review = response.get_data(as_text=True)
        self.assertIn('现场两班两岗', review)
        table = r'<table class="tbl summary-table">.*?</table>'
        preview_tables = re.findall(table, preview, re.S)
        self.assertTrue(preview_tables)
        self.assertEqual(preview_tables, re.findall(table, review, re.S)[:len(preview_tables)])

    def test_entry_requires_own_department_admin_and_csrf(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertEqual(self.client.post(self.url).status_code, 403)
        for role, dept in (('user', 'dept1'), ('admin', 'dept1'), ('dept_admin', 'dept2')):
            with self.subTest(role=role, dept=dept):
                client = self.client_as(role, dept)
                self.assertNotIn(self.url, client.get('/projects').get_data(as_text=True))
                self.assertEqual(client.post(self.url, data={'csrf_token': 'test-token'}).status_code, 403)
        legacy = self.app.test_client()
        with legacy.session_transaction() as session:
            session['dept_key'] = 'dept1'
        self.assertEqual(legacy.post(self.url).status_code, 403)
        self.assertIn(self.url, self.client.get('/projects').get_data(as_text=True))

    def test_decisions_are_versioned_and_only_affect_selected_product(self):
        self.fill_fire('现场两班两岗')
        solution_review.record_proposal(solution_review.proposal_inputs(self.pid, {self.fire['id']}))
        self.assertEqual(solution_review.product_state(self.fire)['label'], '待评审')
        for decision, label, stage in (
                ('approved', '方案评审通过', 3), ('changes_requested', '方案需修改', 2),
                ('rejected', '方案不通过', 3)):
            with self.subTest(decision=decision):
                form = self.decision_form(decision)
                self.assertEqual(self.client.post(self.url, data=form).status_code, 303)
                self.assertEqual(self.client.post(self.url, data=form).status_code, 409)
                state = solution_review.product_state(self.fire)
                self.assertEqual((state['label'], state['stage']), (label, stage))
                self.assertEqual(solution_review.product_state(self.device)['label'], '')
        stale = self.decision_form('approved')
        self.fill_fire('改为三班轮值')
        self.assertEqual(self.client.post(self.url, data=stale).status_code, 409)
        self.assertEqual(solution_review.product_state(self.fire)['label'], '待复审')
        solution_review.record_proposal(solution_review.proposal_inputs(self.pid, {self.fire['id']}))
        self.assertEqual(solution_review.product_state(self.fire)['stage'], 3)
        self.assertEqual(len(db.query('SELECT id FROM solution_reviews')), 3)
