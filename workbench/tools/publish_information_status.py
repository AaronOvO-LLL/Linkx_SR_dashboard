"""Publish only the three requested optional fields, preserving project snapshots.

Run from workbench: python tools/publish_information_status.py [--apply]
Unpublished admin edits or conflicting keys stop the release. Default: preview.
"""
import argparse
import copy
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import db, product_catalog as catalog

KEYS = ('project_video_status', 'project_fire_status', 'project_energy_status')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    doc = catalog.read()
    row = db.query_one('SELECT published_json FROM product_catalog WHERE id=1')
    published = json.loads(row['published_json'])
    if doc['state']['products'] != published:
        raise RuntimeError('存在未发布的后台修改，请先处理，避免连带发布。')
    products = copy.deepcopy(published)
    seeds = {p['product_type']: p for p in catalog.seed_products()}
    changes = []
    for product in products:
        if product['product_type'] not in seeds:
            continue
        fields = {f['key']: f for f in product['fields']}
        source = {f['key']: f for f in seeds[product['product_type']]['fields']}
        group = next(g for g in product['groups'] if g['section_key'] == 'project')['key']
        for key in KEYS:
            expected = dict(copy.deepcopy(source[key]), group=group)
            if key in fields:
                if fields[key] != expected:
                    raise RuntimeError('字段标识冲突：%s / %s' % (product['product_type'], key))
                continue
            product['fields'].append(expected)
            changes.append('%s / %s' % (product['product_type'], key))
    catalog.validate_products(products, published)
    print(json.dumps({'additions': changes, 'apply': args.apply}, ensure_ascii=False))
    if not args.apply or not changes:
        return
    backup = Path(db.db_path()).with_name('workbench.pre-information-status-%s.db' % datetime.now().strftime('%Y%m%d-%H%M%S'))
    with sqlite3.connect(backup) as dest:
        db.connect().backup(dest)
    before = db.query('SELECT * FROM project_field_templates ORDER BY project_product_id')
    saved = catalog.save(products, doc['revision'], 'user-request-2026-12-09', '新增三项选填多选的项目信息化建设现状')
    result = catalog.publish(saved['revision'], 'user-request-2026-12-09')
    after = db.query('SELECT * FROM project_field_templates ORDER BY project_product_id')
    assert all(row in after for row in before), '历史字段快照发生变化'
    print(json.dumps({'release': result['release'], 'backup': str(backup), 'existing_snapshots_preserved': len(before)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
