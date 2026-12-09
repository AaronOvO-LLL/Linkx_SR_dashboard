"""复用共用模板的原生页眉，统一能源正文页；保留可编辑正文及其纵横比。"""
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import sys
from zipfile import ZipFile

from lxml import etree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import pptx

FOLDER = ROOT / 'templates/proposal_ppt'
TITLES = {
    'energy.equipment': '空调系统与管理现状', 'energy.automation': '已有自控系统现状',
    'energy.consumption': '能耗现状', 'energy.pain_points': '项目痛点',
    'energy.strategy': '方案思路', 'energy.architecture': '系统架构（示意）',
    'energy.technology': '中央空调冷站智控技术', 'energy.metering': '用能分析与报表',
    'energy.diagnosis': '冷站能效诊断', 'energy.control': '全局AI智控：动态优化',
    'energy.advantages': '方案优势', 'energy.forecast': '节能收益测算',
    'energy.case.hotel': '项目案例', 'energy.case.hotel.evidence': '案例验证',
    'energy.case.office': '项目案例', 'energy.case.office.evidence': '案例验证',
}
HEADER_NAMES = {'title', 'layout.header_rule', 'layout.brand_rule'}


def transform(shape):
    for path in ('p:spPr/a:xfrm', 'p:xfrm', 'p:grpSpPr/a:xfrm'):
        node = shape.find(path, pptx.NS)
        if node is not None:
            return node


def box(shape):
    node = transform(shape)
    if node is None:
        return None
    off, extent = node.find('a:off', pptx.NS), node.find('a:ext', pptx.NS)
    if off is None or extent is None:
        return None
    return tuple(int(n.get(k)) for n, k in ((off, 'x'), (off, 'y'), (extent, 'cx'), (extent, 'cy')))


def load(source, part):
    return part, ET.fromstring(source.read(part)), ET.fromstring(source.read(pptx.rels_path(part)))


def build():
    with ZipFile(FOLDER / 'safety.pptx') as shared:
        part, root, rels = load(shared, pptx.slide_index(shared)['project'])
        root.find('p:cSld', pptx.NS).set('name', 'energy.header')
        tree = root.find('p:cSld/p:spTree', pptx.NS)
        for shape in list(tree):
            if shape.tag in (pptx.tag('p', 'nvGrpSpPr'), pptx.tag('p', 'grpSpPr')):
                continue
            if pptx.shape_name(shape) not in HEADER_NAMES and shape.tag != pptx.tag('p', 'pic'):
                tree.remove(shape)
        pptx.set_text(pptx.named_shape(root, 'title'), '能源管家')
        header_package = pptx.render_package(shared, [(part, root, rels)])
    path = FOLDER / 'energy/energy.pptx'
    with ZipFile(path) as original:
        keys = list(pptx.slide_index(original))
        # 已统一的模板直接复用其中的页眉，重复运行不重复导入母版。
        first = ET.fromstring(original.read(pptx.slide_index(original)['energy.equipment']))
        ready = any(pptx.shape_name(s) == 'energy.content' for s in first.find('p:cSld/p:spTree', pptx.NS))
        if ready:
            print('能源模板页眉已统一，无需重复导入。')
            return
        with ZipFile(header_package) as header:
            merged = pptx.merge_template(original, header, 'energy_header_')
    with ZipFile(merged) as source:
        index = pptx.slide_index(source)
        _, header, header_rels = load(source, index['energy.header'])
        header_shapes = list(header.find('p:cSld/p:spTree', pptx.NS))[2:]
        slides = []
        for key in keys:
            part, root, rels = load(source, index[key])
            if key not in TITLES:
                slides.append((part, root, rels))
                continue
            tree = root.find('p:cSld/p:spTree', pptx.NS)
            root.set('showMasterSp', '0')
            body = []
            for shape in list(tree)[2:]:
                b = box(shape)
                tree.remove(shape)
                # 旧的主标题、箭头/竖条均位于78px以上；保留较低的正文说明。
                if b is not None and b[1] + b[3] <= 78 * 9525:
                    continue
                body.append(shape)
            bounds = [box(s) for s in body if box(s) is not None]
            x = min(b[0] for b in bounds); y = min(b[1] for b in bounds)
            width = max(b[0] + b[2] for b in bounds) - x
            height = max(b[1] + b[3] for b in bounds) - y
            top = max(110 * 9525, y)
            scale = min(1, 1200 * 9525 / width, (690 * 9525 - top) / height)
            group = ET.SubElement(tree, pptx.tag('p', 'grpSp'))
            nv = ET.SubElement(group, pptx.tag('p', 'nvGrpSpPr'))
            ET.SubElement(nv, pptx.tag('p', 'cNvPr'), id='1', name='energy.content')
            ET.SubElement(nv, pptx.tag('p', 'cNvGrpSpPr'))
            ET.SubElement(nv, pptx.tag('p', 'nvPr'))
            xf = ET.SubElement(ET.SubElement(group, pptx.tag('p', 'grpSpPr')), pptx.tag('a', 'xfrm'))
            ET.SubElement(xf, pptx.tag('a', 'off'), x=str(round((12192000 - width * scale) / 2)), y=str(round(top)))
            ET.SubElement(xf, pptx.tag('a', 'ext'), cx=str(round(width * scale)), cy=str(round(height * scale)))
            ET.SubElement(xf, pptx.tag('a', 'chOff'), x=str(x), y=str(y))
            ET.SubElement(xf, pptx.tag('a', 'chExt'), cx=str(width), cy=str(height))
            group.extend(body)
            used = {r.get('Id') for r in rels}
            remap = {}
            for rel in header_rels:
                if rel.get('Type').endswith('/slideLayout'):
                    continue
                copied = deepcopy(rel)
                ref = 'header_' + rel.get('Id')
                while ref in used:
                    ref += '_'
                used.add(ref); remap[rel.get('Id')] = ref; copied.set('Id', ref)
                rels.append(copied)
            for shape in header_shapes:
                copied = deepcopy(shape)
                for node in copied.iter():
                    for attr, value in list(node.attrib.items()):
                        if attr.startswith('{' + pptx.NS['r'] + '}') and value in remap:
                            node.set(attr, remap[value])
                tree.append(copied)
            title = pptx.named_shape(root, 'title')
            pptx.set_text(title, '能源管家 | ' + TITLES[key])
            for run in title.findall('.//a:rPr', pptx.NS):
                run.set('sz', '2500'); run.set('b', '1')
                for font in run.findall('a:latin', pptx.NS) + run.findall('a:ea', pptx.NS):
                    font.set('typeface', '微软雅黑')
            body_nodes = group.findall('.//p:cNvPr', pptx.NS)[1:]
            old_body_ids = {id(node): node.get('id') for node in body_nodes}
            remapped_ids = {}
            for number, node in enumerate(root.findall('.//p:cNvPr', pptx.NS), 1):
                if id(node) in old_body_ids:
                    remapped_ids[old_body_ids[id(node)]] = str(number)
                node.set('id', str(number))
            for node in root.iter():
                for attr, value in list(node.attrib.items()):
                    if value in remapped_ids and (attr in ('spid', 'spId') or
                            (attr == 'id' and node.tag in (pptx.tag('a', 'stCxn'), pptx.tag('a', 'endCxn')))):
                        node.set(attr, remapped_ids[value])
            slides.append((part, root, rels))
        output = pptx.render_package(source, slides, allow_template_tokens=True).getvalue()
    path.write_bytes(output)
    print(f'已统一{len(TITLES)}页能源正文标题。')


if __name__ == '__main__':
    build()
