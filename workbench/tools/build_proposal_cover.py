"""从已提供的原生参考页构建各产品共用封面，保留原母版、标志及曲线素材。"""
from copy import deepcopy
from pathlib import Path
import sys
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import pptx

SOURCE = ROOT.parents[1] / '资料输入区/自动生成-方案模板/总体类型页面.pptx'
OUTPUT = ROOT / 'templates/proposal_ppt/cover.pptx'


def build():
    with ZipFile(SOURCE) as source:
        part = 'ppt/slides/slide1.xml'
        root = ET.fromstring(source.read(part))
        rels = ET.fromstring(source.read(pptx.rels_path(part)))
        stream = pptx.render_package(source, [(part, root, rels)])
    with ZipFile(stream) as package:
        parts = {name: package.read(name) for name in package.namelist()}
    part = 'ppt/slides/proposal1.xml'
    root = ET.fromstring(parts[part])
    root.find('p:cSld', pptx.NS).set('name', 'brand.cover')
    title = pptx.named_shape(root, '文本框 11')
    title.find('.//p:cNvPr', pptx.NS).set('name', 'field.cover.title')
    pptx.set_text(title, '{{project.name}}')
    body = title.find('p:txBody', pptx.NS)
    subtitle = deepcopy(body.find('a:p', pptx.NS))
    pptx.set_paragraph(subtitle, '灵石系统-方案汇报')
    body.append(subtitle)
    # 文字仍是原生可编辑对象。预留项目名换行空间，不侵入右侧曲线。
    title.find('p:spPr/a:xfrm/a:ext', pptx.NS).set('cy', '2200000')
    date_shape = pptx.named_shape(root, '文本框 15')
    date_shape.find('.//p:cNvPr', pptx.NS).set('name', 'field.cover.month')
    pptx.set_text(date_shape, '{{proposal.month}}')
    parts[part] = pptx.xml(root)
    with ZipFile(OUTPUT, 'w', ZIP_DEFLATED) as output:
        for name, data in parts.items():
            output.writestr(name, data)
    print(OUTPUT)


if __name__ == '__main__':
    build()
