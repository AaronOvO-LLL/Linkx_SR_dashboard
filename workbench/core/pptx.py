"""保留原生部件的 PPTX 填充、选页与分页。页面标识使用 cSld.name。"""

from copy import deepcopy
from io import BytesIO
import posixpath
import re
import math
import unicodedata
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree as ET


NS = {
    'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
    'p': 'http://schemas.openxmlformats.org/presentationml/2006/main',
    'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
    'rel': 'http://schemas.openxmlformats.org/package/2006/relationships',
    'ct': 'http://schemas.openxmlformats.org/package/2006/content-types',
}
TOKEN = re.compile(r'\{\{([^{}]+)\}\}')


def tag(prefix, name):
    return f'{{{NS[prefix]}}}{name}'


def xml(root):
    return ET.tostring(root, encoding='utf-8', xml_declaration=True, standalone=True)


def rels_path(part):
    return posixpath.join(posixpath.dirname(part), '_rels', posixpath.basename(part) + '.rels')


def resolve(part, target):
    return target.lstrip('/') if target.startswith('/') else posixpath.normpath(
        posixpath.join(posixpath.dirname(part), target))


def text_of(root):
    return ''.join(node.text or '' for node in root.findall('.//a:t', NS))


def set_paragraph(paragraph, value):
    """用原有首个 run 的样式填充，显式输出 PowerPoint 支持的换行。"""
    original = paragraph.find('a:r', NS)
    properties = original.find('a:rPr', NS) if original is not None else None
    for child in list(paragraph):
        if child.tag != tag('a', 'pPr'):
            paragraph.remove(child)
    for index, line in enumerate(str(value).split('\n')):
        if index:
            ET.SubElement(paragraph, tag('a', 'br'))
        run = ET.SubElement(paragraph, tag('a', 'r'))
        if properties is not None:
            run.append(deepcopy(properties))
        ET.SubElement(run, tag('a', 't')).text = line


def set_text(shape, value):
    body = shape.find('p:txBody', NS)
    if body is None:
        body = shape.find('a:txBody', NS)
    paragraphs = body.findall('a:p', NS)
    for paragraph in paragraphs[1:]:
        body.remove(paragraph)
    set_paragraph(paragraphs[0], value)


def fill_tokens(root, values):
    for paragraph in root.findall('.//a:p', NS):
        text = text_of(paragraph)
        if TOKEN.search(text):
            set_paragraph(paragraph, TOKEN.sub(
                lambda match: str(values.get(match[1]) or '待确认'), text))
            owner = next((item for item in paragraph.iterancestors()
                          if item.tag == tag('p', 'sp')), None)
            if owner is not None and shape_name(owner) == 'title':
                continue
            for color in paragraph.findall('.//a:rPr/a:solidFill/a:srgbClr', NS):
                if color.get('val', '').upper() == '085BFA':
                    color.set('val', '3D3D3D')


def fit_dynamic_text(root):
    """在模板固定区域内为填入内容适配字号，不改变标准能力页的排版。"""
    def fit(body, width, height, margins):
        properties = body.find('a:bodyPr', NS)
        width -= int(properties.get('lIns', margins[0])) + int(properties.get('rIns', margins[0]))
        height -= int(properties.get('tIns', margins[1])) + int(properties.get('bIns', margins[1]))
        runs = body.findall('.//a:r/a:rPr', NS)
        sizes = [int(run.get('sz')) for run in runs if run.get('sz')]
        if not sizes:
            return
        size = max(sizes)
        lines = text_of(body).split('\n')
        units = [sum(1 if unicodedata.east_asian_width(char) in 'WF' else .6
                     for char in line) for line in lines]
        # EMU/127 gives hundredths of a point, matching rPr.sz.
        while size > 900:
            count = sum(max(1, math.ceil(unit * size / (width / 127 * .96))) for unit in units)
            if count * size * 1.25 <= height / 127:
                break
            size -= 25
        for run in runs:
            if int(run.get('sz', size)) > size:
                run.set('sz', str(size))

    for shape in root.findall('.//p:sp', NS):
        if not shape_name(shape).startswith(('field.', 'title')):
            continue
        body = shape.find('p:txBody', NS)
        extent = shape.find('p:spPr/a:xfrm/a:ext', NS)
        if body is not None and extent is not None:
            fit(body, int(extent.get('cx')), int(extent.get('cy')), ('91440', '45720'))
    for table in root.findall('.//a:tbl', NS):
        widths = [int(col.get('w')) for col in table.find('a:tblGrid', NS)]
        for row in table.findall('a:tr', NS)[1:]:
            for cell, width in zip(row.findall('a:tc', NS), widths):
                fit(cell.find('a:txBody', NS), width, int(row.get('h')), ('91440', '45720'))


def shape_name(shape):
    properties = shape.find('.//p:cNvPr', NS)
    return properties.get('name', '') if properties is not None else ''


def named_shape(root, name):
    shape = next((shape for shape in root.find('p:cSld/p:spTree', NS)
                  if shape_name(shape) == name), None)
    if shape is None:
        raise ValueError(f'模板缺少对象 {name}')
    return shape


def fill_table(root, rows, table_index=0):
    frames = [frame for frame in root.findall('.//p:graphicFrame', NS)
              if frame.find('.//a:tbl', NS) is not None]
    frame = frames[table_index]
    table = frame.find('.//a:tbl', NS)
    header, seed = table.findall('a:tr', NS)
    table.remove(seed)
    for values in rows:
        row = deepcopy(seed)
        for cell, value in zip(row.findall('a:tc', NS), values):
            set_text(cell, value or '待确认')
            for color in cell.findall('.//a:rPr/a:solidFill/a:srgbClr', NS):
                if color.get('val', '').upper() == '085BFA':
                    color.set('val', '3D3D3D')
        table.append(row)
    height = sum(int(row.get('h')) for row in [header, *table.findall('a:tr', NS)[1:]])
    frame.find('p:xfrm/a:ext', NS).set('cy', str(height))


def slide_index(source):
    presentation = ET.fromstring(source.read('ppt/presentation.xml'))
    relations = ET.fromstring(source.read('ppt/_rels/presentation.xml.rels'))
    targets = {rel.get('Id'): resolve('ppt/presentation.xml', rel.get('Target'))
               for rel in relations}
    index = {}
    for entry in presentation.find('p:sldIdLst', NS):
        part = targets[entry.get(tag('r', 'id'))]
        root = ET.fromstring(source.read(part))
        index[root.find('p:cSld', NS).get('name')] = part
    return index


def add_images(root, relationships, placeholder, images):
    """images 为受信模板素材的 (部件路径, 宽, 高) 清单。"""
    shape = named_shape(root, placeholder)
    frame = shape.find('p:spPr/a:xfrm', NS)
    offset, extent = frame.find('a:off', NS), frame.find('a:ext', NS)
    left, top = int(offset.get('x')), int(offset.get('y'))
    width, height = int(extent.get('cx')), int(extent.get('cy'))
    if not images:
        set_text(shape, '当前算法暂无标准示例图，待补充。')
        return
    tree = root.find('p:cSld/p:spTree', NS)
    tree.remove(shape)
    shape_id = max(int(item.get('id')) for item in root.findall('.//p:cNvPr', NS)) + 1
    relationship_ids = {item.get('Id') for item in relationships}
    gap = 12 * 9525
    cell_width = (width - gap * (len(images) - 1)) // len(images)
    for index, (part, image_width, image_height) in enumerate(images):
        relation_id = 'rIdAlgorithm' + str(index)
        while relation_id in relationship_ids:
            relation_id += '_'
        relationship_ids.add(relation_id)
        ET.SubElement(relationships, tag('rel', 'Relationship'), {
            'Id': relation_id, 'Type': NS['r'] + '/image',
            'Target': posixpath.relpath(part, 'ppt/slides'),
        })
        scale = min(cell_width / image_width, height / image_height)
        w, h = round(image_width * scale), round(image_height * scale)
        picture = ET.SubElement(tree, tag('p', 'pic'))
        nv = ET.SubElement(picture, tag('p', 'nvPicPr'))
        ET.SubElement(nv, tag('p', 'cNvPr'), id=str(shape_id + index), name='asset.algorithm.' + str(index))
        ET.SubElement(nv, tag('p', 'cNvPicPr'))
        ET.SubElement(nv, tag('p', 'nvPr'))
        fill = ET.SubElement(picture, tag('p', 'blipFill'))
        ET.SubElement(fill, tag('a', 'blip')).set(tag('r', 'embed'), relation_id)
        stretch = ET.SubElement(fill, tag('a', 'stretch'))
        ET.SubElement(stretch, tag('a', 'fillRect'))
        properties = ET.SubElement(picture, tag('p', 'spPr'))
        transform = ET.SubElement(properties, tag('a', 'xfrm'))
        ET.SubElement(transform, tag('a', 'off'), x=str(left + index * (cell_width + gap) + (cell_width - w) // 2),
                      y=str(top + (height - h) // 2))
        ET.SubElement(transform, tag('a', 'ext'), cx=str(w), cy=str(h))
        geometry = ET.SubElement(properties, tag('a', 'prstGeom'), prst='rect')
        ET.SubElement(geometry, tag('a', 'avLst'))


def render_package(source, slides, extra_parts=None, *, allow_template_tokens=False):
    """每项为 (源页路径, 编辑后根元素, 编辑后关系)。只写入可达部件。

    allow_template_tokens 仅供离线构建模板；业务生成保持默认并拒绝未填标记。
    """
    replacements = {}
    extra_parts = extra_parts or {}
    presentation = ET.fromstring(source.read('ppt/presentation.xml'))
    relations = ET.fromstring(source.read('ppt/_rels/presentation.xml.rels'))
    for rel in list(relations):
        if rel.get('Type').rsplit('/', 1)[-1] in ('slide', 'notesMaster'):
            relations.remove(rel)
    for child in list(presentation):
        if child.tag in (tag('p', 'notesMasterIdLst'), tag('p', 'custShowLst'), tag('p', 'extLst')):
            presentation.remove(child)
    listing = presentation.find('p:sldIdLst', NS)
    listing.clear()
    next_id = 1 + max((int(rel.get('Id')[3:]) for rel in relations
                       if re.fullmatch(r'rId\d+', rel.get('Id', ''))), default=0)
    for index, (part, root, rels) in enumerate(slides):
        tree = root.find('p:cSld/p:spTree', NS)
        for shape in list(tree):
            if shape_name(shape).startswith('tpl.meta.'):
                tree.remove(shape)
        for rel in list(rels):
            if rel.get('Type').rsplit('/', 1)[-1] in ('notesSlide', 'tags'):
                rels.remove(rel)
        # 删除标签部件时同步清理正文引用，否则 PowerPoint 会拒绝打开含标签的原生页。
        for tags in root.findall('.//p:tags', NS):
            parent = tags.getparent()
            parent.remove(tags)
            if not len(parent) and parent.tag == tag('p', 'custDataLst'):
                parent.getparent().remove(parent)
        if not allow_template_tokens and (TOKEN.search(text_of(root)) or '[[INSERT:' in text_of(root)):
            raise ValueError('方案仍有未填充的模板标记。')
        target = f'ppt/slides/proposal{index + 1}.xml'
        replacements[target] = xml(root)
        replacements[rels_path(target)] = xml(rels)
        ref = f'rId{next_id + index}'
        ET.SubElement(listing, tag('p', 'sldId'), {'id': str(256 + index), tag('r', 'id'): ref})
        ET.SubElement(relations, tag('rel', 'Relationship'), {
            'Id': ref, 'Type': NS['r'] + '/slide', 'Target': posixpath.relpath(target, 'ppt'),
        })
    replacements['ppt/presentation.xml'] = xml(presentation)
    replacements['ppt/_rels/presentation.xml.rels'] = xml(relations)
    root_rels = ET.fromstring(source.read('_rels/.rels'))
    for rel in list(root_rels):
        if rel.get('Type').endswith(('/core-properties', '/extended-properties')):
            root_rels.remove(rel)
    replacements['_rels/.rels'] = xml(root_rels)
    replacements.update({part: data for part, (data, _) in extra_parts.items()})
    keep = {'_rels/.rels'}
    pending = [('', '_rels/.rels')]
    while pending:
        part, relationship_part = pending.pop()
        data = replacements.get(relationship_part)
        rels = ET.fromstring(data if data is not None else source.read(relationship_part))
        for rel in rels:
            if rel.get('TargetMode') == 'External':
                continue
            target = resolve(part, rel.get('Target'))
            if target not in keep:
                keep.add(target)
                child_rels = rels_path(target)
                if child_rels in replacements or child_rels in source.NameToInfo:
                    keep.add(child_rels)
                    pending.append((target, child_rels))
    # 合并模板后，母版与版式 ID 共用一套不重复的编号。
    identifier = 2147483648
    for master in presentation.find('p:sldMasterIdLst', NS):
        master.set('id', str(identifier))
        identifier += 1
    replacements['ppt/presentation.xml'] = xml(presentation)
    for part in sorted(keep):
        if posixpath.dirname(part) == 'ppt/slideMasters' and part.endswith('.xml'):
            master = ET.fromstring(source.read(part))
            for layout in master.findall('p:sldLayoutIdLst/p:sldLayoutId', NS):
                layout.set('id', str(identifier))
                identifier += 1
            replacements[part] = xml(master)
    content_types = ET.fromstring(source.read('[Content_Types].xml'))
    for item in list(content_types):
        if item.get('PartName') and item.get('PartName').lstrip('/') not in keep:
            content_types.remove(item)
    for part in keep - source.NameToInfo.keys():
        content_type = extra_parts[part][1] if part in extra_parts else (
            'application/vnd.openxmlformats-officedocument.presentationml.slide+xml'
            if not part.endswith('.rels') else None)
        if content_type:
            ET.SubElement(content_types, tag('ct', 'Override'), PartName='/' + part, ContentType=content_type)
    stream = BytesIO()
    with ZipFile(stream, 'w', ZIP_DEFLATED) as output:
        output.writestr('[Content_Types].xml', xml(content_types))
        for part in sorted(keep):
            output.writestr(part, replacements[part] if part in replacements else source.read(part))
    stream.seek(0)
    return stream


def merge_template(base, addition, prefix):
    """合入受信模板的原生部件，重映射全部关系，保留各自的母版与主题。"""
    def renamed(part):
        return posixpath.join(posixpath.dirname(part), prefix + posixpath.basename(part))

    parts = {name: base.read(name) for name in base.namelist()}
    imported = {}
    for name in addition.namelist():
        if name == '[Content_Types].xml' or name.endswith('/'):
            continue
        if name.endswith('.rels'):
            original = '' if name == '_rels/.rels' else name.replace('/_rels/', '/')[:-5]
            if not original:
                continue
            target_part = renamed(original)
            root = ET.fromstring(addition.read(name))
            for rel in root:
                if rel.get('TargetMode') != 'External':
                    rel.set('Target', posixpath.relpath(renamed(resolve(original, rel.get('Target'))),
                                                      posixpath.dirname(target_part)))
            imported[rels_path(target_part)] = xml(root)
        else:
            imported[renamed(name)] = addition.read(name)
    if parts.keys() & imported.keys():
        raise ValueError('方案模板部件名称冲突。')
    parts.update(imported)
    types = ET.fromstring(parts['[Content_Types].xml'])
    extra_types = ET.fromstring(addition.read('[Content_Types].xml'))
    defaults = {item.get('Extension'): item.get('ContentType') for item in extra_types if item.get('Extension')}
    overrides = {item.get('PartName').lstrip('/'): item.get('ContentType')
                 for item in extra_types if item.get('PartName')}
    for name in addition.namelist():
        if name.endswith(('.rels', '/')) or name == '[Content_Types].xml':
            continue
        content_type = overrides.get(name) or defaults.get(name.rsplit('.', 1)[-1])
        ET.SubElement(types, tag('ct', 'Override'), PartName='/' + renamed(name), ContentType=content_type)
    presentation = ET.fromstring(parts['ppt/presentation.xml'])
    rels = ET.fromstring(parts['ppt/_rels/presentation.xml.rels'])
    extra_presentation = ET.fromstring(addition.read('ppt/presentation.xml'))
    extra_rels = ET.fromstring(addition.read('ppt/_rels/presentation.xml.rels'))
    base_size, extra_size = presentation.find('p:sldSz', NS), extra_presentation.find('p:sldSz', NS)
    if any(base_size.get(key) != extra_size.get(key) for key in ('cx', 'cy')):
        raise ValueError('方案模板画布尺寸不一致。')
    targets = {rel.get('Id'): renamed(resolve('ppt/presentation.xml', rel.get('Target'))) for rel in extra_rels}
    used = {rel.get('Id') for rel in rels}
    for kind, child in (('slideMaster', 'sldMasterId'), ('slide', 'sldId')):
        listing = presentation.find('p:' + child + 'Lst', NS)
        for entry in extra_presentation.find('p:' + child + 'Lst', NS):
            ref = prefix + entry.get(tag('r', 'id'))
            while ref in used:
                ref += '_'
            used.add(ref)
            ET.SubElement(rels, tag('rel', 'Relationship'), Id=ref, Type=NS['r'] + '/' + kind,
                          Target=posixpath.relpath(targets[entry.get(tag('r', 'id'))], 'ppt'))
            ET.SubElement(listing, tag('p', child), {'id': str(256 + len(listing)), tag('r', 'id'): ref})
    parts['ppt/presentation.xml'] = xml(presentation)
    parts['ppt/_rels/presentation.xml.rels'] = xml(rels)
    parts['[Content_Types].xml'] = xml(types)
    stream = BytesIO()
    with ZipFile(stream, 'w', ZIP_DEFLATED) as output:
        for name, data in parts.items():
            output.writestr(name, data)
    stream.seek(0)
    return stream
