"""产品阶段进度及分部管理员的人工方案评审。"""

import hashlib
import json

from core import db, generate, repo
from core.config import product_config
from core.validate import is_empty, parse_value, validate


STAGES = ('产品创建', '踏勘阶段', '方案阶段', '方案评审')
DECISIONS = {
    'approved': ('方案评审通过', 'green'),
    'changes_requested': ('方案需修改', 'orange'),
    'rejected': ('方案不通过', 'red'),
}


def digest(data):
    payload = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def preview_digest(ctx):
    project = ctx['project']
    return digest([
        {key: project[key] for key in ('id', 'name', 'customer_name', 'category', 'location', 'owner', 'contact')},
        ctx['groups'], ctx['datasets'], ctx['meta']['field_template_version'], ctx['meta']['rules_version'],
    ])


def proposal_inputs(project_id, selected):
    return {pp['id']: preview_digest(generate.build_context(pp['id'], pp['product_type']))
            for pp in repo.list_products(project_id) if pp['id'] in selected}


def record_proposal(inputs):
    version = repo.new_id('proposal')
    db.executemany('''INSERT INTO solution_proposal_versions (project_product_id, version_id, input_digest)
                      VALUES (?, ?, ?) ON CONFLICT(project_product_id) DO UPDATE SET
                      version_id=excluded.version_id, input_digest=excluded.input_digest''',
                   [(pp_id, version, value) for pp_id, value in inputs.items()])


def product_state(pp, include_preview=False):
    pp_id, ptype = pp['id'], pp['product_type']
    proposal = db.query_one('SELECT * FROM solution_proposal_versions WHERE project_product_id=?', (pp_id,))
    review = db.query_one('SELECT * FROM solution_reviews WHERE project_product_id=? ORDER BY id DESC LIMIT 1',
                          (pp_id,))
    ctx = generate.build_context(pp_id, ptype) if include_preview or proposal or review else None
    input_digest = preview_digest(ctx) if ctx else ''
    latest_version = proposal['version_id'] if proposal else ''
    version = latest_version if proposal and proposal['input_digest'] == input_digest else ''
    reviewed = review and (review['input_digest'], review['proposal_version']) == (input_digest, version)
    if reviewed:
        label, color = DECISIONS[review['decision']]
        stage = 2 if review['decision'] == 'changes_requested' else 3
    else:
        label, color = ('待复审', 'orange') if review else ('', '')
        if version:
            stage = 3
            if not review:
                label, color = '待评审', 'blue'
        else:
            started = repo.latest_source(pp_id) or any(
                row['updated_by'] != 'system' and not is_empty(parse_value(row['value_json']))
                for row in repo.field_values(pp_id).values()
            )
            if not started:
                stage = 0
            else:
                stage = 2 if validate(pp_id, ptype)[0] else 1
    state = dict(id=pp_id, name=product_config(ptype)['name'], stage=stage, label=label, color=color,
                 approved=bool(reviewed and review['decision'] == 'approved'))
    if include_preview:
        review_id = review['id'] if review else None
        state.update(groups=ctx['groups'], input_digest=input_digest, version=version,
                     latest_version=latest_version, review_id=review_id,
                     token=digest([pp_id, input_digest, latest_version, review_id]))
    return state


def record_decision(state, decision, reviewer):
    """同一预览最多提交一次，防止多标签页覆盖更新后的结论。"""
    pp_id = state['id']
    result = db.execute('''INSERT INTO solution_reviews
        (project_product_id, input_digest, proposal_version, decision, reviewer_id, reviewed_at)
        SELECT ?, ?, ?, ?, ?, ? WHERE
        (SELECT id FROM solution_reviews WHERE project_product_id=? ORDER BY id DESC LIMIT 1) IS ?
        AND COALESCE((SELECT version_id FROM solution_proposal_versions WHERE project_product_id=?), '') = ?
        AND EXISTS (SELECT 1 FROM project_products pp JOIN projects p ON p.id=pp.project_id
                    WHERE pp.id=? AND p.deleted=0 AND p.dept_key=?)''',
        (pp_id, state['input_digest'], state['version'], decision, reviewer['id'], repo.now_iso(),
         pp_id, state['review_id'], pp_id, state['latest_version'], pp_id, reviewer['dept_key']))
    return result.rowcount == 1
