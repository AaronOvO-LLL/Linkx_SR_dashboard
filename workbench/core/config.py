import json
import os
import re
from . import paths

_CACHE = {}


def load_json(path, use_cache=True):
    if use_cache and path in _CACHE:
        return _CACHE[path]
    with open(path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    if use_cache:
        _CACHE[path] = data
    return data


def reload_all():
    _CACHE.clear()
    from . import fieldmodel
    fieldmodel.reload_all()


def app_config():
    return load_json(os.path.join(paths.CONFIG_DIR, 'app.json'))


def asr_config():
    return load_json(os.path.join(paths.CONFIG_DIR, 'asr.json'))


def asr_terms_config():
    """项目级 ASR 热词与术语纠错词表。

    转写发生在选择产品之前，此时无法确定产品类型，所以词表必须是项目级的
    一份合并结果，而不是各产品目录下的 asr_terms.json。文件缺失时返回空配置，
    让转写退化为"不带热词、不做纠错"，而不是直接失败。
    """
    path = os.path.join(paths.CONFIG_DIR, 'asr_terms.json')
    return load_json(path) if os.path.isfile(path) else {}


def disk_products():
    """扫描 config/products/ 下所有产品定义。

    以 ``_`` 开头的目录（如 _template 脚手架）不视为产品。
    """
    out = []
    if not os.path.isdir(paths.PRODUCTS_DIR):
        return out
    for name in sorted(os.listdir(paths.PRODUCTS_DIR)):
        if name.startswith('_'):
            continue
        p = os.path.join(paths.PRODUCTS_DIR, name, 'product.json')
        if os.path.isfile(p):
            out.append(load_json(p))
    return out


def list_products():
    from .product_catalog import published_products
    published = published_products()
    return published if published is not None else disk_products()


def product_config(product_type):
    if not isinstance(product_type, str) or not re.fullmatch(r'[a-z][a-z0-9_]*', product_type):
        raise ValueError('无效的产品标识')
    from .product_catalog import published_product
    managed = published_product(product_type)
    if managed:
        return managed
    return load_json(os.path.join(paths.product_dir(product_type), 'product.json'))


def field_config(product_type):
    """产品标识读取当前发布模型；项目产品字典读取已绑定的字段快照。

    尚未启用后台目录时，由字段包及产品组装清单提供初始配置。
    """
    from . import fieldmodel
    from .product_catalog import snapshot, published_product, model_for
    if isinstance(product_type, dict):
        saved = snapshot(product_type)
        if saved:
            return saved
        product_type = product_type['product_type']
    if not isinstance(product_type, str) or not re.fullmatch(r'[a-z][a-z0-9_]*', product_type):
        raise ValueError('无效的产品标识')
    managed = published_product(product_type)
    if managed:
        return model_for(managed)
    return fieldmodel.load_field_model(product_type)


def artifacts_config(product_type):
    if product_config(product_type).get('managed'):
        return {'template_version': '1.0.0', 'artifacts': [{
            'key': 'survey_result', 'name': '踏勘结果', 'purpose': '按已保存字段生成事实型踏勘结果',
            'template': 'survey_result.md.j2', 'formats': ['md', 'html'],
            'folder_key': 'survey_result', 'required_groups': [], 'order': 1}]}
    return load_json(os.path.join(paths.product_dir(product_type), 'artifacts.json'))


def rules_config(product_type):
    """产品规则库（可选配置）。没有 rules.json 的产品返回 None。

    规则库承载「一组录入行 → 一组派生结果行」的业务换算规则（如设备管家的
    传感器配置）。它是只读配置，与字段模型分离：字段模型描述用户填什么，
    规则库描述填完之后怎么算。消费方是 core/rules.py，公共代码不解读其内容。
    """
    path = os.path.join(paths.product_dir(product_type), 'rules.json')
    return load_json(path) if os.path.isfile(path) else None


def fields_by_group(product_type):
    """返回 [(group, [field,...]), ...]，按分组顺序与字段顺序排列。"""
    cfg = field_config(product_type)
    # 组装清单已按 group_order 排序，不能再按各包局部 order 重排。
    groups = cfg['groups'] if cfg.get('source') == 'manifest' else sorted(cfg['groups'], key=lambda g: g['order'])
    bucket = {g['key']: [] for g in groups}
    for f in cfg['fields']:
        bucket.setdefault(f['group'], []).append(f)
    return [(g, bucket.get(g['key'], [])) for g in groups]


def field_map(product_type):
    return {f['key']: f for f in field_config(product_type)['fields']}


def required_fields(product_type):
    return [f for f in field_config(product_type)['fields'] if f.get('required')]


def artifact_map(product_type):
    return {a['key']: a for a in artifacts_config(product_type)['artifacts']}
