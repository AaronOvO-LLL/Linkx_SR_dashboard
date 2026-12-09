"""项目特点页：公共确认字段适配与可编辑原生版式，不升级历史字段快照。"""
import math
import unicodedata

from lxml import etree as ET

from core import pptx, repo
from core.config import field_map
from core.generate import table_cell_text
from core.validate import parse_value

BLUE = '085BFA'
INK = '333F50'
MUTED = '617188'
PALE = 'EAF2FF'
NS = pptx.NS


def from_project(pp):
    fields, saved = field_map(pp), repo.field_values(pp['id'])

    def raw(key):
        row = saved.get(key)
        if key in fields and row and repo.field_status(row, fields[key]) == 'confirmed':
            return parse_value(row['value_json'])
        return None

    def display(key):
        value = raw(key)
        text = table_cell_text(fields[key], value) if value is not None else ''
        if text and fields[key].get('unit'):
            text += fields[key]['unit']
        return text

    def group(key, name):
        selected = raw(key) or []
        options = fields.get(key, {}).get('options', [])
        return '、'.join(option['value'] for option in options
                        if option.get('group') == name and option['value'] in selected)

    return {
        **{key: display(key) for key in ('site_address', 'business_type', 'building_area',
                                        'project_owner', 'fee_mode', 'mgmt_scope', 'project_fire_status')},
        'video_construction': group('project_video_status', '建设方式'),
        'video_coverage': group('project_video_status', '覆盖情况'),
        'energy_systems': group('project_energy_status', '已有系统'),
        'energy_usage': group('project_energy_status', '使用状态'),
    }


def render(root, title, values):
    """上半页两栏项目事实，下半页三行建设现状，沿用已有品牌页眉。"""
    tree = root.find('p:cSld/p:spTree', NS)
    keep = {'title', 'summary', 'layout.header_rule', 'layout.brand_rule',
            'layout.takeaway_background'}
    for item in list(tree):
        if item.tag in (pptx.tag('p', 'nvGrpSpPr'), pptx.tag('p', 'grpSpPr'), pptx.tag('p', 'pic')):
            continue
        if pptx.shape_name(item) not in keep:
            tree.remove(item)
    pptx.set_text(pptx.named_shape(root, 'title'), f'项目分析 | {title}概况')
    pptx.set_text(pptx.named_shape(root, 'summary'), '汇总项目空间、业务特点与信息化建设现状。')
    next_id = 1 + max(int(node.get('id')) for node in root.findall('.//p:cNvPr', NS))

    def shape(name, x, y, w, h, text='', size=18, color=INK, bold=False, fill=None):
        nonlocal next_id
        item = ET.SubElement(tree, pptx.tag('p', 'sp'))
        nv = ET.SubElement(item, pptx.tag('p', 'nvSpPr'))
        ET.SubElement(nv, pptx.tag('p', 'cNvPr'), id=str(next_id), name='overview.' + name)
        next_id += 1
        ET.SubElement(nv, pptx.tag('p', 'cNvSpPr'), txBox='1')
        ET.SubElement(nv, pptx.tag('p', 'nvPr'))
        props = ET.SubElement(item, pptx.tag('p', 'spPr'))
        transform = ET.SubElement(props, pptx.tag('a', 'xfrm'))
        ET.SubElement(transform, pptx.tag('a', 'off'), x=str(round(x * 9525)), y=str(round(y * 9525)))
        ET.SubElement(transform, pptx.tag('a', 'ext'), cx=str(round(w * 9525)), cy=str(round(h * 9525)))
        geometry = ET.SubElement(props, pptx.tag('a', 'prstGeom'), prst='rect')
        ET.SubElement(geometry, pptx.tag('a', 'avLst'))
        paint = ET.SubElement(props, pptx.tag('a', 'solidFill' if fill else 'noFill'))
        if fill:
            ET.SubElement(paint, pptx.tag('a', 'srgbClr'), val=fill)
        line = ET.SubElement(props, pptx.tag('a', 'ln'))
        ET.SubElement(line, pptx.tag('a', 'noFill'))
        body = ET.SubElement(item, pptx.tag('p', 'txBody'))
        ET.SubElement(body, pptx.tag('a', 'bodyPr'), wrap='square', lIns='0', rIns='0',
                      tIns='0', bIns='0', anchor='ctr')
        ET.SubElement(body, pptx.tag('a', 'lstStyle'))
        if not text:
            ET.SubElement(body, pptx.tag('a', 'p'))
            return
        # 用独立段落测量，长选项与项目名在固定区域内按半磅适配。
        paragraphs = text.split('\n')
        points = size
        while points > 10:
            lines = sum(max(1, math.ceil(sum(1 if unicodedata.east_asian_width(c) in 'WF' else .6
                                             for c in t) * points * 4 / 3 / (w * .94))) for t in paragraphs)
            if lines * points * 4 / 3 * 1.2 <= h:
                break
            points -= .5
        for text_line in paragraphs:
            paragraph = ET.SubElement(body, pptx.tag('a', 'p'))
            ppr = ET.SubElement(paragraph, pptx.tag('a', 'pPr'))
            ET.SubElement(ppr, pptx.tag('a', 'buNone'))
            run = ET.SubElement(paragraph, pptx.tag('a', 'r'))
            rpr = ET.SubElement(run, pptx.tag('a', 'rPr'), lang='zh-CN', sz=str(round(points * 100)), b='1' if bold else '0')
            ET.SubElement(ET.SubElement(rpr, pptx.tag('a', 'solidFill')), pptx.tag('a', 'srgbClr'), val=color)
            ET.SubElement(rpr, pptx.tag('a', 'latin'), typeface='微软雅黑')
            ET.SubElement(rpr, pptx.tag('a', 'ea'), typeface='微软雅黑')
            ET.SubElement(run, pptx.tag('a', 't')).text = text_line

    def value(key):
        return str(values.get(key) or '待确认')

    for name, x, heading, rows in (
        ('space', 40, '项目空间特点', [('项目地址', 'site_address'), ('项目业态', 'business_type'), ('建筑面积', 'building_area')]),
        ('business', 660, '项目业务特点', [('项目业主', 'project_owner'), ('收费模式', 'fee_mode'), ('管理范围', 'mgmt_scope')]),
    ):
        shape(name + '.heading', x, 137, 580, 34, heading, 22, BLUE, True)
        shape(name + '.background', x, 183, 580, 168, fill=PALE)
        for number, (label, key) in enumerate(rows):
            y = 194 + number * 50
            shape(key + '.label', x + 18, y, 96, 44, label, 15, MUTED)
            shape(key, x + 126, y, 436, 44, value(key), 18)
    shape('status.heading', 40, 382, 1200, 36, '项目信息化建设现状', 22, BLUE, True)
    for name, label, y, height in (('video', '视频监控', 438, 64), ('fire', '消防系统', 510, 82), ('energy', '能源管理', 600, 64)):
        shape(name + '.background', 40, y, 1200, height, fill=PALE)
        shape(name + '.label', 58, y, 140, height, label, 19, BLUE, True)
        if name == 'fire':
            shape('fire.value', 220, y + 8, 994, height - 16, value('project_fire_status'), 18)
            continue
        groups = [('建设方式', 'video_construction'), ('覆盖情况', 'video_coverage')] if name == 'video' else [
            ('已有系统', 'energy_systems'), ('使用状态', 'energy_usage')]
        for (label, key), x in zip(groups, (220, 760)):
            shape(key + '.label', x, y + 7, 440, 18, label, 12, MUTED)
            shape(key, x, y + 27, 440, height - 32, value(key), 17)
