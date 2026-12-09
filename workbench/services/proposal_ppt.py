
"""项目方案装配。项目事实、各产品内容与原生母版分别处理。"""

from collections import OrderedDict
from contextlib import ExitStack
from copy import deepcopy
from datetime import date
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import struct
import unicodedata
from zipfile import ZipFile

from lxml import etree as ET

from core import pptx, repo
from core.config import field_map
from core.generate import table_cell_text
from core.paths import ROOT
from core.validate import parse_value


PRODUCT_TYPE = 'safety_butler'
MIME_TYPE = 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
TEMPLATE = Path(ROOT) / 'templates' / 'proposal_ppt' / 'safety.pptx'
CONFIG = TEMPLATE.with_suffix('.json')
COVER_TEMPLATE = TEMPLATE.parent / 'cover.pptx'
ROWS_PER_SLIDE = 4
MAX_ROWS = 90
TEXT_LIMITS = {
    'title': 40, 'overview': 100, 'current': 70, 'solution': 70,
    'business_type': 30, 'address': 70, 'building_area': 30,
    'location': 22, 'algorithm': 60, 'period': 20,
    'description': 56, 'pain': 56, 'action': 56,
    'system_current': 55, 'system_issues': 55,
}
ROW_KEYS = ('location', 'algorithm', 'period')
DETAIL_KEYS = ('description', 'pain', 'action')
TEXT_FIELDS = {
    'title': '方案项目名称', 'business_type': '项目业态', 'address': '项目地址',
    'building_area': '建筑面积', 'overview': '项目基础情况',
    'current': '安全管理现状', 'solution': '拟实施方案',
}
SECTIONS = {
    'analysis': ('项目分析', ('project',)),
    'delivery': ('落地实施', ('delivery',)),
}
SYSTEMS = (
    ('monitor', '监控系统'), ('hvac', '空调系统'), ('lighting', '照明系统'),
    ('access', '门禁系统'), ('parking', '停车系统'), ('patrol', '电子巡更系统'),
    ('fire_alarm', '火灾自动报警系统'), ('bas', '楼宇自控'),
    ('property', '物业管理系统'), ('integration', '智能化集成系统'),
    ('metering', '建筑能效监管系统'),
)
DEMO_SLIDES = {
    '周界入侵': 'perimeter_intrusion.png',
    '机动车违停': 'illegal_parking_motor.png',
}
NS = pptx.NS


def _clean(value):
    return ' '.join(re.sub(
        r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]', '', str(value or '')).split())


def _algorithms(value):
    return list(dict.fromkeys(item.strip() for item in re.split(r'[、，,；;\n]', value) if item.strip()))


def defaults(pp, project):
    from services import project_overview
    fields = field_map(pp)
    saved = repo.field_values(pp['id'])

    def value(key, confirmed=True):
        row = saved.get(key)
        if row and key in fields and (not confirmed or repo.field_status(row, fields[key]) == 'confirmed'):
            return parse_value(row['value_json'])
        return None

    def display(key):
        raw = value(key)
        return table_cell_text(fields[key], raw) if raw is not None else ''

    area = display('building_area')
    if area:
        area += fields['building_area'].get('unit', '')
    monitor = []
    for room in value('monitor_room_survey') or []:
        if not isinstance(room, dict):
            continue
        devices = [
            f"摄像头{room['camera_count']}台" if room.get('camera_count') is not None else '',
            table_cell_text({}, room.get('storage_brand')),
            table_cell_text({}, room.get('storage_model')),
        ]
        if any(devices):
            monitor.append(f"{room.get('room_name') or '监控室'}：{' '.join(filter(None, devices))}")
    current = []
    mode = display('current_mode')
    if mode:
        current.append('管理方式：' + mode)
    current.extend(monitor)
    rows = []
    for focus in value('security_focus_survey', confirmed=False) or []:
        if not isinstance(focus, dict):
            continue
        algorithms = focus.get('algorithms') or []
        if isinstance(algorithms, str):
            algorithms = _algorithms(algorithms)
        algorithms = [item for item in algorithms if isinstance(item, str) and item != '其他']
        if focus.get('algorithm_other'):
            algorithms.append(table_cell_text({}, focus['algorithm_other']))
        rows.append({
            'location': _clean(focus.get('room_name')),
            'algorithm': '、'.join(dict.fromkeys(algorithms)), 'period': '',
            'description': '', 'pain': _clean(focus.get('events')), 'action': '',
        })
    return {
        'title': _clean(project['name']), 'business_type': display('business_type'),
        'address': display('site_address'), 'building_area': area,
        'overview': '', 'current': '；'.join(current), 'solution': '',
        'project_features': project_overview.from_project(pp),
        'sections': list(SECTIONS), 'demo': True,
        'rows': rows or [dict.fromkeys((*ROW_KEYS, *DETAIL_KEYS), '')],
        'systems': {key: {'current': '；'.join(monitor) if key == 'monitor' else '', 'issues': ''}
                    for key, _ in SYSTEMS},
    }


def read_form(form):
    columns = [form.getlist(key) for key in ROW_KEYS]
    rows = [dict(zip(ROW_KEYS, map(_clean, values))) for values in zip(*columns)]
    for key in DETAIL_KEYS:
        values = form.getlist(key)
        for index, row in enumerate(rows):
            row[key] = _clean(values[index]) if index < len(values) else ''
    draft = {
        **{key: _clean(form.get(key, '')) for key in TEXT_FIELDS},
        'sections': [key for key in SECTIONS if key in form.getlist('sections')],
        'demo': 'demo' in form,
        'rows': rows or [dict.fromkeys((*ROW_KEYS, *DETAIL_KEYS), '')],
        'systems': {key: {part: _clean(form.get(f'system_{key}_{part}', ''))
                          for part in ('current', 'issues')} for key, _ in SYSTEMS},
    }
    errors = []
    if len({len(column) for column in columns}) != 1 or any(
            key in form and len(form.getlist(key)) != len(rows) for key in DETAIL_KEYS):
        errors.append('重点位置字段不完整，请检查各项。')
    if not draft['title']:
        errors.append('请填写方案项目名称。')
    for key, label in TEXT_FIELDS.items():
        if len(draft[key]) > TEXT_LIMITS[key]:
            errors.append(f'{label}请控制在 {TEXT_LIMITS[key]} 字以内。')
    active = [row for row in rows if any(row.values())]
    if len(active) > MAX_ROWS:
        errors.append(f'每次最多导出 {MAX_ROWS} 条位置记录，请缩小本次范围。')
    if any(len(row[key]) > TEXT_LIMITS[key] for row in active for key in (*ROW_KEYS, *DETAIL_KEYS)):
        errors.append('重点位置内容超出字数限制，请缩短后重试。')
    if any(not row['location'] for row in active):
        errors.append('已填写位置详情的记录须填写重点位置名称。')
    if any(len(row[key]) > TEXT_LIMITS[key] for row in _locations(active)
           for key in (*ROW_KEYS, *DETAIL_KEYS)):
        errors.append('同名位置合并后的内容过长，请合并并精简后重试。')
    for system in draft['systems'].values():
        if (len(system['current']) > TEXT_LIMITS['system_current'] or
                len(system['issues']) > TEXT_LIMITS['system_issues']):
            errors.append('智慧化系统的现状和问题分别请控制在55字以内。')
            break
    return draft, errors


def _locations(rows):
    """兼容旧表单中同一位置按算法分行的记录，详情页仍按位置生成。"""
    locations = OrderedDict()
    for row in rows:
        if not any(row.values()):
            continue
        location = locations.setdefault(row['location'], dict.fromkeys((*ROW_KEYS, *DETAIL_KEYS), ''))
        for key in (*ROW_KEYS, *DETAIL_KEYS):
            values = [value for value in (location[key], row.get(key, '')) if value]
            location[key] = '；'.join(dict.fromkeys(values))
    return list(locations.values())


def _architecture(root, products):
    from core.config import product_config
    scenes = [product_config(product)['proposal_ppt']['scene'] for product in products]
    tree = root.find('p:cSld/p:spTree', NS)
    if 'energy' in scenes:
        for part, text in (('title', '场景 3：能源管理'), ('product', '能源管家')):
            shape = deepcopy(pptx.named_shape(root, f'scene.safety.{part}'))
            metadata = shape.find('.//p:cNvPr', NS)
            metadata.set('id', str(1 + max(int(node.get('id')) for node in root.findall('.//p:cNvPr', NS))))
            metadata.set('name', f'scene.energy.{part}')
            pptx.set_text(shape, text)
            tree.append(shape)
    for shape in list(tree):
        name = pptx.shape_name(shape)
        if name.startswith('option.cockpit.') or (name.startswith('scene.') and name.split('.')[1] not in scenes):
            tree.remove(shape)
    width = (982 - 12 * (len(scenes) - 1)) / len(scenes)
    for number, scene in enumerate(scenes):
        for part in ('title', 'product'):
            shape = pptx.named_shape(root, f'scene.{scene}.{part}')
            transform = shape.find('p:spPr/a:xfrm', NS)
            transform.find('a:off', NS).set('x', str(round((201 + number * (width + 12)) * 9525)))
            transform.find('a:ext', NS).set('cx', str(round(width * 9525)))
            if part == 'title':
                pptx.set_text(shape, re.sub(r'场景\s*\d+', f'场景{number + 1}', pptx.text_of(shape)))
    for table in root.findall('.//a:tbl', NS):
        for row in table.findall('a:tr', NS):
            cells = row.findall('a:tc', NS)
            for index, cell in reversed(list(enumerate(cells))):
                if pptx.text_of(cell) == '消防改造' and 'fire' not in scenes:
                    row.remove(cell)
                    grid = table.find('a:tblGrid', NS)
                    grid.remove(list(grid)[index])
                    width = sum(int(col.get('w')) for col in grid)
                    for col in grid:
                        col.set('w', str(round(width / len(grid))))


def _location_values(row):
    return {
        'location.name': row['location'],
        'location.description': row.get('description'), 'location.pain_points': row.get('pain'),
        'location.actions': row.get('action'), 'location.algorithms': row.get('algorithm'),
        'location.schedule': row.get('period'),
    }


def _fit_cover(root):
    """标题保持参考页的两段结构，长项目名先按半磅缩放，避免括号孤行。"""
    shape = pptx.named_shape(root, 'field.cover.title')
    width = int(shape.find('p:spPr/a:xfrm/a:ext', NS).get('cx')) - 182880
    paragraphs = shape.findall('p:txBody/a:p', NS)
    units = max(sum(1 if unicodedata.east_asian_width(c) in 'WF' else .6
                    for c in pptx.text_of(p)) for p in paragraphs)
    size = max(2000, min(3600, math.floor(width / 127 / max(units, 1) / 1.06 / 50) * 50))
    for run in shape.findall('.//a:rPr', NS):
        run.set('sz', str(size))


def generate(draft):
    """以稳定页面标识装配所选产品方案，导出过程不改写踏勘数据。"""
    with CONFIG.open(encoding='utf-8') as config_file:
        config = json.load(config_file)
    locations = _locations(draft['rows'])
    plan_rows = locations or [dict.fromkeys((*ROW_KEYS, *DETAIL_KEYS), '')]
    products = draft.get('products', [PRODUCT_TYPE])
    from services import energy_proposal
    energy = draft.get('energy')
    modules = [item for product in products for item in sorted(
        (item for item in config['slides'] if item.get('product') == product), key=lambda item: item['order'])]
    values = {
        'project.name': draft['title'], 'proposal.date': f'{date.today():%Y年%m月%d日} · 内部草稿',
        'proposal.month': datetime.now(timezone(timedelta(hours=8))).strftime('%Y.%m'),
        'project.business_type': draft.get('business_type'), 'project.address': draft.get('address'),
        'project.building_area_display': draft.get('building_area'),
        'project.basic_summary': draft.get('overview'),
        'architecture.summary': '以灵石边缘计算平台为底座，建设本次选用的智慧化管理场景。',
        'scope.scene_count': str(len(products)),
        'security.current_summary': draft.get('current'), 'security.plan_summary': draft.get('solution'),
    }
    for key, _ in SYSTEMS:
        for part in ('current', 'issues'):
            values[f'systems.{key}.{part}'] = draft.get('systems', {}).get(key, {}).get(part)
    selected = ['cover']
    if 'analysis' in draft['sections']:
        selected.extend(SECTIONS['analysis'][1])
    selected.append('architecture')
    for product in products:
        if product == energy_proposal.PRODUCT_TYPE:
            if energy is None or not energy_proposal.enabled():
                raise ValueError('能源方案数据或模板未就绪。')
            selected.extend(energy_proposal.selected_slides(energy))
        else:
            selected.extend(item['id'] for item in modules if item['product'] == product)
    if 'delivery' in draft['sections']:
        selected.append('delivery')
    selected.append('close')
    extra_parts = {}
    slides = []
    with ExitStack() as stack:
        source = stack.enter_context(ZipFile(TEMPLATE))
        cover = stack.enter_context(ZipFile(COVER_TEMPLATE))
        source = stack.enter_context(ZipFile(pptx.merge_template(source, cover, 'brand_')))
        if energy_proposal.PRODUCT_TYPE in products:
            addition = stack.enter_context(ZipFile(energy_proposal.TEMPLATE))
            source = stack.enter_context(ZipFile(pptx.merge_template(source, addition, 'energy_')))
        index = pptx.slide_index(source)

        def load(key):
            part = index['brand.cover' if key == 'cover' else key]
            root = ET.fromstring(source.read(part))
            if key == 'cover':
                root.find('p:cSld', NS).set('name', 'cover')
            rels = ET.fromstring(source.read(pptx.rels_path(part)))
            for shape in list(root.find('p:cSld/p:spTree', NS)):
                if pptx.shape_name(shape) == 'asset.project.site_plan':
                    shape.getparent().remove(shape)
            return part, root, rels

        def append(part, root, rels, content):
            pptx.fill_tokens(root, content)
            if key == 'cover':
                _fit_cover(root)
            elif key.startswith('energy.') or key in ('project', 'security.plan', 'security.location', 'delivery'):
                pptx.fit_dynamic_text(root)
            slides.append((part, root, rels))

        for key in selected:
            if key.startswith('energy.'):
                part, root, rels = load(key)
                pages = energy_proposal.equipment_pages(root, energy) if key == 'energy.equipment' else [root]
                for page in pages:
                    append(part, page, deepcopy(rels), {**values, **energy['values']})
                continue
            if key == 'security.plan':
                for offset in range(0, len(plan_rows), ROWS_PER_SLIDE):
                    part, root, rels = load(key)
                    rows = plan_rows[offset:offset + ROWS_PER_SLIDE]
                    pptx.fill_table(root, [[row['location'], row['algorithm'], row['period']] for row in rows])
                    if len(plan_rows) > ROWS_PER_SLIDE:
                        pptx.set_text(pptx.named_shape(root, 'title'),
                                      f'安全管家 | 项目落地方案（{offset // ROWS_PER_SLIDE + 1}）')
                    append(part, root, rels, values)
                continue
            if key == 'security.location':
                for row in locations:
                    part, root, rels = load(key)
                    images = []
                    if draft.get('demo'):
                        for algorithm in _algorithms(row['algorithm']):
                            filename = DEMO_SLIDES.get(algorithm)
                            if not filename:
                                continue
                            data = (TEMPLATE.parent / 'assets' / filename).read_bytes()
                            # PNG 的 IHDR 固定保存原图宽高，避免引入图片处理依赖。
                            width, height = struct.unpack('>II', data[16:24])
                            asset = 'ppt/media/proposal_' + filename
                            extra_parts[asset] = (data, 'image/png')
                            images.append((asset, width, height))
                    pptx.add_images(root, rels, 'asset.location.algorithm', images)
                    if not draft.get('demo'):
                        pptx.set_text(pptx.named_shape(root, 'asset.location.algorithm'), '本次未选用算法示例图。')
                    append(part, root, rels, {**values, **_location_values(row)})
                continue
            part, root, rels = load(key)
            if key == 'project':
                from services import project_overview
                features = draft.get('project_features', dict(site_address=draft.get('address'),
                    business_type=draft.get('business_type'), building_area=draft.get('building_area')))
                project_overview.render(root, draft['title'], features)
            if key == 'architecture':
                _architecture(root, products)
            if key == 'delivery':
                from core.config import product_config
                pptx.fill_table(root, [[product_config(product)['name'],
                    product_config(product).get('coverage', '按本次选用范围交付'), '待确认'] for product in products])
            append(part, root, rels, values)
        return pptx.render_package(source, slides, extra_parts)
