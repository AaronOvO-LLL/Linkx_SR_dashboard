"""Versioned product/field configuration, shared by admin HTTP and runtime.

Disk configs remain the seed and keep specialized renderers/rules. Changes are
transactional SQLite releases. Project instances read immutable field snapshots.
"""
import copy
import json
import math
import re
import sqlite3
from datetime import datetime, timezone

from . import db, fieldmodel

SECTIONS = [('project', '项目基础信息'), ('delivery', '产品交付条件踏勘'), ('interview', '相关业务访谈')]
KEY = re.compile(r'^[a-z][a-z0-9_]{0,79}$')
MAX_BYTES = 10 * 1024 * 1024


class CatalogError(ValueError):
    pass


class CatalogConflict(CatalogError):
    pass


def _dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _row():
    try:
        row = db.connect().execute('SELECT * FROM product_catalog WHERE id=1').fetchone()
    except sqlite3.OperationalError as exc:
        if 'no such table' not in str(exc):
            raise
        return None
    return dict(row) if row else None


def published_products():
    row = _row()
    if not row:
        return None
    products = json.loads(row['published_json'])
    # 方案装配能力随部署代码发布，字段发布记录及历史字段快照保持原样。
    from .config import disk_products
    seeds = {p['product_type']: p for p in disk_products()}
    for product in products:
        seed = seeds.get(product['product_type'])
        if seed is None:
            continue
        capabilities = [c for c in product.get('capabilities', []) if c != 'proposal_ppt']
        if 'proposal_ppt' in seed.get('capabilities', []):
            capabilities.append('proposal_ppt')
        product['capabilities'] = capabilities
        product['proposal_ppt'] = copy.deepcopy(seed.get('proposal_ppt', {}))
    return products


def published_product(key):
    products = published_products()
    return next((p for p in products if p['product_type'] == key), None) if products is not None else None


def seed_products():
    from .config import disk_products
    result = []
    for p in disk_products():
        model = fieldmodel.load_field_model(p['product_type'])
        result.append(dict(copy.deepcopy(p), **{k: copy.deepcopy(model.get(k, [])) for k in
                       ('fields', 'groups', 'sections', 'legacy_fields')}, template_version=model['template_version']))
    return result


def model_for(product):
    return {k: copy.deepcopy(product.get(k, [])) for k in ('fields', 'groups', 'sections', 'legacy_fields')} | {
        'template_version': product['template_version'], 'product_type': product['product_type'], 'source': 'manifest'}


def snapshot(pp):
    row = db.query_one('SELECT model_json FROM project_field_templates WHERE project_product_id=?', (pp['id'],))
    return json.loads(row['model_json']) if row else None


def bind_snapshot(pp_id, model):
    db.execute('INSERT OR IGNORE INTO project_field_templates VALUES (?,?,?)', (pp_id, _dump(model), _now()))


def _normalize(product):
    p = copy.deepcopy(product)
    old_sections = p.get('sections', [])
    for i, g in enumerate(p['groups']):
        key = g.get('section_key') or next((s['key'] for s in old_sections if any(
            sg['key'] == g['key'] for sg in s.get('groups', []))), 'project')
        g['section_key'] = 'delivery' if key == 'pre_network' else key
        if g['section_key'] not in dict(SECTIONS):
            raise CatalogError('分组 %s 的板块无效。' % g['key'])
        g.update(section_name=dict(SECTIONS)[g['section_key']], order=i + 1)
    p['sections'] = []
    for si, (key, name) in enumerate(SECTIONS, 1):
        groups = [g for g in p['groups'] if g['section_key'] == key]
        for gi, g in enumerate(groups, 1):
            g.update(section_number=si, number='%d.%d' % (si, gi))
        p['sections'].append(dict(key=key, name=name, groups=[dict(key=g['key'], name=g['name'],
            fields=[f['key'] for f in p['fields'] if f['group'] == g['key']]) for g in groups]))
    order = {g['key']: i for i, g in enumerate(p['groups'])}
    p['fields'].sort(key=lambda f: order[f['group']])
    p['version'] = str(p.get('version', '1.0.0'))
    p['template_version'] = str(p.get('template_version', '1.0.0'))
    return p


def read():
    db.init_db()
    if not _row():
        seed = seed_products()
        draft = {'products': [_normalize(p) for p in seed], 'logs': []}
        db.execute('INSERT OR IGNORE INTO product_catalog VALUES (1,?,?,0,0,?,?)',
                   (_dump(draft), _dump(seed), _now(), 'system'))
    row = _row()
    state = json.loads(row['draft_json'])
    return dict(state=state, revision=row['revision'], release=row['release'],
                updated_at=row['updated_at'], updated_by=row['updated_by'])


def _validate_shapes(products):
    if not isinstance(products, list) or not 1 <= len(products) <= 100:
        raise CatalogError('需要 1～100 个产品。')
    seen = set()
    def key(value):
        return isinstance(value, str) and KEY.fullmatch(value) is not None
    def text(value):
        return isinstance(value, str) and bool(value.strip()) and len(value) <= 200
    def fields(items, depth=0):
        if not isinstance(items, list) or len(items) > 3000 or depth > 2:
            raise CatalogError('字段/表格列数量或嵌套层级超限。')
        keys = set()
        for f in items:
            if not isinstance(f, dict) or not key(f.get('key')) or f['key'] in keys or not text(f.get('label')):
                raise CatalogError('字段/表格列名称或标识无效、重复。')
            keys.add(f['key'])
            if f.get('type', 'text') not in ('text', 'textarea', 'number', 'select', 'multiselect', 'table', 'attachment'):
                raise CatalogError('不支持的字段类型。')
            for attr in ('required', 'allow_custom', 'require_other_detail'):
                if attr in f and not isinstance(f[attr], bool):
                    raise CatalogError('%s 必须是布尔值。' % attr)
            for attr in ('help', 'ai_hint', 'placeholder', 'unit'):
                if attr in f and not isinstance(f[attr], str):
                    raise CatalogError('%s 必须是文字。' % attr)
            if f.get('value_scope', 'product') not in ('product', 'project'):
                raise CatalogError('答案归属无效。')
            if not isinstance(f.get('extract', {}), dict) or not isinstance(f.get('validate', {}), dict):
                raise CatalogError('提取/验证配置必须是对象。')
            v = f.get('validate', {})
            for bound in ('min', 'max'):
                if bound in v and (type(v[bound]) not in (int, float) or not math.isfinite(v[bound])):
                    raise CatalogError('数值范围必须是有限数字。')
            if 'min' in v and 'max' in v and v['min'] > v['max']:
                raise CatalogError('最小值不能大于最大值。')
            for pattern in ('pattern',):
                if pattern in v and (not isinstance(v[pattern], str) or len(v[pattern]) > 500):
                    raise CatalogError('正则校验规则无效或过长。')
            options = f.get('options', [])
            if not isinstance(options, list) or any(not isinstance(o, dict) or not text(o.get('value')) or
                    not isinstance(o.get('synonyms', []), list) or any(not isinstance(s, str) for s in o.get('synonyms', [])) for o in options):
                raise CatalogError('选项应包含 value 和可选的文字同义词列表。')
            if f.get('type') in ('select', 'multiselect') and (not options or len({o['value'] for o in options}) != len(options)):
                raise CatalogError('候选项为空或重复。')
            for attr in ('ui', 'upload'):
                if attr in f and not isinstance(f[attr], dict):
                    raise CatalogError('%s 必须是对象。' % attr)
            if f.get('type') == 'table':
                if not f.get('columns'):
                    raise CatalogError('表格缺少列。')
                fields(f['columns'], depth + 1)
        return keys
    for p in products:
        if not isinstance(p, dict) or not key(p.get('product_type')) or p['product_type'] in seen or not text(p.get('name')):
            raise CatalogError('产品名称或标识无效、重复。')
        seen.add(p['product_type'])
        if p.get('status') not in ('active', 'inactive'):
            raise CatalogError('产品状态无效。')
        if not isinstance(p.get('short_desc', ''), str):
            raise CatalogError('产品说明必须是文字。')
        groups = p.get('groups')
        if not isinstance(groups, list) or len(groups) > 300 or any(not isinstance(g, dict) or
                not key(g.get('key')) or not text(g.get('name')) for g in groups):
            raise CatalogError('分组配置无效。')
        group_keys = {g['key'] for g in groups}
        if len(group_keys) != len(groups):
            raise CatalogError('分组标识重复。')
        keys = fields(p.get('fields'))
        if any(f.get('group') not in group_keys for f in p['fields']):
            raise CatalogError('字段引用了不存在的分组。')
        if not isinstance(p.get('sections', []), list):
            raise CatalogError('板块配置必须是列表。')
        for s in p.get('sections', []):
            if not isinstance(s, dict) or s.get('key') not in dict(SECTIONS) | {'pre_network': ''} or not isinstance(s.get('groups'), list):
                raise CatalogError('板块配置无效。')
            if any(not isinstance(g, dict) or g.get('key') not in group_keys for g in s['groups']):
                raise CatalogError('板块引用了不存在的分组。')
        for f in p['fields']:
            c = f.get('required_if')
            if c is not None and (not isinstance(c, dict) or c.get('field') not in keys):
                raise CatalogError('条件规则引用了不存在的字段。')


def validate_products(products, published):
    _validate_shapes(products)
    old = {p['product_type']: p for p in published}
    seeds = {p['product_type']: p for p in seed_products()}
    normalized = []
    for raw in products:
        p = _normalize(raw)
        key = p['product_type']
        # Runtime capabilities, specialized rules and templates cannot be uploaded
        # or forged through a JSON configuration file.
        base = copy.deepcopy(old.get(key) or seeds.get(key) or {})
        if not base:
            base = dict(product_type=key, version='1.0.0', capabilities=[
                'text_input', 'audio_asr', 'field_extraction', 'artifact_generation'], managed=True)
            if any(f['type'] == 'attachment' for f in p['fields']):
                base['capabilities'].append('field_attachments')
        base.update({k: p[k] for k in ('name', 'status', 'groups', 'fields', 'sections')})
        base['short_desc'] = p.get('short_desc', '')[:2000]
        base['template_version'] = (old.get(key) or {}).get('template_version', '1.0.0')
        base['legacy_fields'] = copy.deepcopy((old.get(key) or seeds.get(key) or {}).get('legacy_fields', []))
        errors = [i['message'] for i in fieldmodel.validate_field_model(key, model_for(base)) if i['level'] == 'error']
        if errors:
            raise CatalogError('%s：%s' % (p['name'], '；'.join(errors[:5])))
        previous = old.get(key) or seeds.get(key)
        if previous:
            prev_fields = {f['key']: f for f in previous['fields']}
            new_fields = {f['key']: f for f in base['fields']}
            for k in prev_fields.keys() & new_fields.keys():
                before, after = prev_fields[k], new_fields[k]
                if before['type'] != after['type'] or before.get('value_scope', 'product') != after.get('value_scope', 'product'):
                    raise CatalogError('%s：已有字段的类型和答案归属不可直接修改。' % k)
                if before['type'] in ('table', 'attachment') and any(before.get(a) != after.get(a) for a in ('columns', 'ui', 'upload', 'extract', 'required_if')):
                    raise CatalogError('%s：复杂表格/附件结构需专项升级，不能直接替换。' % k)
            # Built-in templates and business computations have field dependencies.
            if key in seeds:
                protected = {f['key'] for f in seeds[key]['fields'] if f['type'] in ('table', 'attachment')}
                protected |= {r['field'] for r in seeds[key].get('eligibility_rules', [])}
                if not protected <= new_fields.keys():
                    raise CatalogError('仍被材料模板或业务规则引用的表格/准入字段不能删除，请停用产品或先调整专项配置。')
        normalized.append(base)
    # A shared key must keep its schema across products and historical templates.
    contracts = {}
    for p in list(seeds.values()) + published + normalized:
        for f in p['fields']:
            if f.get('value_scope') == 'project':
                signature = json.dumps({'type': f['type'], 'options': sorted(o['value'] for o in f.get('options', [])),
                                        'columns': f.get('columns')}, ensure_ascii=False, sort_keys=True)
                if f['key'] in contracts and contracts[f['key']] != signature:
                    raise CatalogError('%s：项目共享字段的类型、选项或列结构必须保持一致。' % f['key'])
                contracts[f['key']] = signature
    for p in normalized:
        for f in p['fields']:
            if f['key'] in contracts and f.get('value_scope', 'product') != 'project':
                raise CatalogError('%s：已有项目共享标识不能另存为产品独立答案，请使用新的字段标识。' % f['key'])
    return normalized


def save(products, expected_revision, actor, message='保存产品字段配置'):
    initial = read()
    row = _row()
    normalized = validate_products(products, json.loads(row['published_json']))
    logs = initial['state']['logs'][:199]
    logs.insert(0, dict(message=str(message)[:300], product='产品配置', time=_now(), actor=actor))
    draft = dict(products=normalized, logs=logs)
    conn = db.init_db()
    with conn:
        cur = conn.execute('UPDATE product_catalog SET draft_json=?,revision=revision+1,updated_at=?,updated_by=? WHERE id=1 AND revision=?',
                           (_dump(draft), _now(), actor, expected_revision))
        if cur.rowcount != 1:
            raise CatalogConflict('配置已被其他管理员修改，请刷新页面后重试。')
    return read()


def publish(expected_revision, actor):
    initial = read()
    row = _row()
    old = json.loads(row['published_json'])
    products = validate_products(initial['state']['products'], old)
    new_types = {p['product_type'] for p in products}
    old_models = {p['product_type']: model_for(p) for p in seed_products() + old}
    conn = db.init_db()
    conn.execute('BEGIN IMMEDIATE')
    try:
        current = conn.execute('SELECT * FROM product_catalog WHERE id=1').fetchone()
        if current['revision'] != expected_revision:
            raise CatalogConflict('配置已变化，请刷新后检查再发布。')
        used = {r[0] for r in conn.execute('SELECT DISTINCT product_type FROM project_products')}
        if used - new_types:
            raise CatalogError('有历史项目引用的产品不能删除，请将产品停用。')
        # Capture the effective pre-release model before changing any runtime data.
        for pp in conn.execute('SELECT id,product_type FROM project_products').fetchall():
            model = old_models.get(pp['product_type'])
            if model is None:
                raise CatalogError('历史项目缺少可还原的产品模板，停止发布。')
            conn.execute('INSERT OR IGNORE INTO project_field_templates VALUES (?,?,?)', (pp['id'], _dump(model), _now()))
        release = current['release'] + 1
        old_by_key = {p['product_type']: p for p in old}
        for p in products:
            before = old_by_key.get(p['product_type'])
            if before != p:
                p['template_version'] = 'catalog-%d' % release
                p['version'] = 'catalog-%d' % release
        logs = initial['state']['logs'][:199]
        logs.insert(0, dict(message='发布配置版本 %d；已有项目保留字段快照' % release, product='产品配置', time=_now(), actor=actor))
        draft = dict(products=products, logs=logs)
        conn.execute('INSERT INTO product_catalog_history VALUES (?,?,?,?)', (release, _dump(products), _now(), actor))
        conn.execute('UPDATE product_catalog SET draft_json=?,published_json=?,revision=revision+1,release=?,updated_at=?,updated_by=? WHERE id=1',
                     (_dump(draft), _dump(products), release, _now(), actor))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return read()
