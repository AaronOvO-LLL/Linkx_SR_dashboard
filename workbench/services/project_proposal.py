"""项目级方案范围、资料就绪校验与完整 PPT 装配。"""
import json

from core import repo
from core.capabilities import has_capability
from core.config import field_map, product_config
from core.field_conditions import required_now
from core.network_survey import field_active
from core.validate import validate
from services import proposal_ppt, energy_proposal


def options(project_id):
    with proposal_ppt.CONFIG.open(encoding='utf-8') as stream:
        supported = {item.get('product') for item in json.load(stream)['slides']}
    if energy_proposal.enabled():
        supported.add(energy_proposal.PRODUCT_TYPE)
    result = []
    for pp in repo.list_products(project_id):
        cfg = product_config(pp['product_type'])
        reasons = []
        enabled = (has_capability(pp['product_type'], 'proposal_ppt') and
                   pp['product_type'] in supported and cfg.get('proposal_ppt', {}).get('scene'))
        if not enabled:
            reasons.append('标准方案模板尚未配置')
        else:
            _, issues = validate(pp['id'], pp['product_type'])
            reasons.extend(item['message'] for item in issues if item['level'] == 'error')
            invalid_fields = {item['field'] for item in issues if item['level'] == 'error'}
            values = repo.field_values(pp['id'])
            for key, field in field_map(pp).items():
                if (key not in invalid_fields and field_active(key, values) and required_now(field, values) and
                        repo.field_status(values.get(key), field) != 'confirmed'):
                    reasons.append('【%s】尚未确认' % field['label'])
        result.append(dict(id=pp['id'], product_type=pp['product_type'], name=cfg['name'],
                           ready=not reasons, reasons=list(dict.fromkeys(reasons))))
    return result


def build(project, selection):
    """下载前重新校验归属、必填确认状态及业务规则，不采信浏览器按钮状态。"""
    choices = {item['id']: item for item in options(project['id'])}
    ids = list(dict.fromkeys(selection))
    if not ids:
        raise ValueError('请至少选择一个资料已就绪的管家。')
    if any(identifier not in choices for identifier in ids):
        raise ValueError('所选管家不属于本项目，请刷新后重试。')
    selected = [choices[identifier] for identifier in choices if identifier in ids]
    blocked = [item for item in selected if not item['ready']]
    if blocked:
        raise ValueError('以下管家尚未就绪，请先补全并确认资料：' + '、'.join(item['name'] for item in blocked))
    # 产品顺序遵循项目中的顺序；安全位置资料仅来自安全产品。
    primary = next((item for item in selected if item['product_type'] == proposal_ppt.PRODUCT_TYPE), selected[0])
    draft = proposal_ppt.defaults(primary, project)
    draft['products'] = [item['product_type'] for item in selected]
    energy = next((item for item in selected if item['product_type'] == energy_proposal.PRODUCT_TYPE), None)
    if energy:
        draft['energy'] = energy_proposal.defaults(energy)
    draft['sections'] = ['analysis', 'delivery']
    # 摘要页控制长度，完整踏勘记录仍由调研 Excel 保留。
    for key in proposal_ppt.TEXT_FIELDS:
        value = draft[key]
        limit = proposal_ppt.TEXT_LIMITS[key]
        draft[key] = value if len(value) <= limit else value[:limit - 1] + '…'
    return proposal_ppt.generate(draft)
