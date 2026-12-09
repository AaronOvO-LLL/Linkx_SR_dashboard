"""将已确认的首页和项目特点页写入实际PPT模板，移除旧智慧化现状页。"""
from io import BytesIO
from pathlib import Path
import sys
from zipfile import ZipFile

from lxml import etree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import pptx
from services import project_overview

FOLDER = ROOT / 'templates/proposal_ppt'
KEYS = ('site_address', 'business_type', 'building_area', 'project_owner', 'fee_mode',
        'mgmt_scope', 'project_fire_status', 'video_construction', 'video_coverage',
        'energy_systems', 'energy_usage')


def load(source, key):
    part = pptx.slide_index(source)[key]
    return part, ET.fromstring(source.read(part)), ET.fromstring(source.read(pptx.rels_path(part)))


def build():
    # 已固化的模板原地刷新，不重复导入母版或扩大文件。
    paths = ((FOLDER / 'safety.pptx', ''), (FOLDER / 'energy/energy.pptx', 'energy.'))
    ready = True
    for path, prefix in paths:
        with ZipFile(path) as source:
            _, cover, _ = load(source, prefix + 'cover')
            _, project, _ = load(source, prefix + 'project')
            ready &= any(pptx.shape_name(s) == 'field.cover.title' for s in cover.findall('p:cSld/p:spTree/*', pptx.NS))
            ready &= any(pptx.shape_name(s) == 'overview.space.heading' for s in project.findall('p:cSld/p:spTree/*', pptx.NS))
    if ready:
        for path, prefix in paths:
            with ZipFile(path) as source:
                slides = []
                for key in pptx.slide_index(source):
                    if key in ('guide', 'project.smart_status'):
                        continue
                    part, root, rels = load(source, key)
                    if key == prefix + 'project':
                        project_overview.render(root, '{{project.name}}', {k: '{{overview.' + k + '}}' for k in KEYS})
                    slides.append((part, root, rels))
                output = pptx.render_package(source, slides, allow_template_tokens=True).getvalue()
            path.write_bytes(output)
            print(f'{path.name}: {len(slides)} slides (refreshed)')
        return
    with ZipFile(FOLDER / 'safety.pptx') as source:
        part, root, rels = load(source, 'project')
        project_overview.render(root, '{{project.name}}', {key: '{{overview.' + key + '}}' for key in KEYS})
        root.find('p:cSld', pptx.NS).set('name', 'project.standard')
        overview = pptx.render_package(source, [(part, root, rels)], allow_template_tokens=True).getvalue()
    for path, prefix in paths:
        with ZipFile(path) as original, ZipFile(FOLDER / 'cover.pptx') as cover:
            original_keys = list(pptx.slide_index(original))
            merged = pptx.merge_template(original, cover, 'standard_cover_')
        with ZipFile(merged) as source, ZipFile(BytesIO(overview)) as project:
            merged = pptx.merge_template(source, project, 'standard_project_')
        with ZipFile(merged) as source:
            slides = []
            for key, final in (('brand.cover', prefix + 'cover'), ('project.standard', prefix + 'project')):
                part, root, rels = load(source, key)
                root.find('p:cSld', pptx.NS).set('name', final)
                slides.append((part, root, rels))
            for key in original_keys:
                if key in ('guide', prefix + 'cover', prefix + 'project', 'project.smart_status'):
                    continue
                slides.append(load(source, key))
            output = pptx.render_package(source, slides, allow_template_tokens=True).getvalue()
        path.write_bytes(output)
        print(f'{path.name}: {len(slides)} slides')


if __name__ == '__main__':
    build()
