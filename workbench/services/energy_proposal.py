"""能源方案的确认数据适配、条件页与设备分页，不生成无依据的收益断言。"""
import json
from pathlib import Path

from core import pptx, repo
from core.config import field_map
from core.generate import table_cell_text
from core.paths import ROOT
from core.validate import parse_value

PRODUCT_TYPE = 'energy_butler'
TEMPLATE = Path(ROOT) / 'templates/proposal_ppt/energy/energy.pptx'
CONFIG = TEMPLATE.with_suffix('.json')
ROW_FIELDS = ('index', 'station', 'area', 'building', 'equipment', 'brand',
              'power_kw', 'cooling_kw', 'quantity', 'frequency', 'remark')


def manifest():
    with CONFIG.open(encoding='utf-8') as stream:
        return json.load(stream)


def enabled():
    config = manifest()
    return (config['status'] == 'published' and config['policy']['enableInProjectGenerator']
            and TEMPLATE.is_file())


def defaults(pp):
    fields, saved = field_map(pp), repo.field_values(pp['id'])

    def value(key):
        row = saved.get(key)
        if key in fields and row and repo.field_status(row, fields[key]) == 'confirmed':
            return parse_value(row['value_json'])
        return None

    def display(key):
        raw = value(key)
        return table_cell_text(fields[key], raw) if raw is not None else ''

    def summary(keys):
        text = '\n'.join(fields[key]['label'] + '：' + display(key)
                         for key in keys if key in fields and display(key))
        return text if len(text) <= 260 else text[:240] + '…（详见踏勘记录）'

    rows = []
    for station in value('energy_station_survey') or []:
        for equipment in station.get('energy_equipment_list') or []:
            row = {key: table_cell_text({}, equipment.get(key)) for key in
                   ('building', 'equipment', 'brand', 'power_kw', 'cooling_kw', 'quantity', 'remark')}
            row.update(index=str(len(rows) + 1), station=station.get('room_name', ''),
                       area=equipment.get('supply_area', ''), frequency=equipment.get('freq_type', ''))
            rows.append(row)
    systems = value('energy_automation_systems') or []
    automation = [system for system in systems if system in ('BA', 'BMS', 'IBMS')]
    values = {
        'energy.management_summary': summary(('energy_scope', 'energy_supply_scope', 'energy_schedule', 'energy_season_combination',
            'energy_pump_frequency', 'energy_chiller_adjust', 'energy_pump_adjust')),
        'energy.scope': display('energy_scope') or display('energy_supply_scope'),
        'energy.consumption_summary': summary(('energy_consumption_history', 'energy_metering_boundary')),
        'energy.automation_system_name': '、'.join(automation),
        'energy.system_integrity': '待确认', 'energy.system_issues': '待确认',
        'energy.reuse_conclusion': '待工程核实接入条件及利旧范围',
        'energy.pain_title_1': '舒适度与投诉记录',
        'energy.pain_body_1': summary(('energy_complaints',)),
        'energy.pain_title_2': '运行管理记录',
        'energy.pain_body_2': summary(('energy_other_difficulties', 'energy_terminal_management')),
        'energy.strategy_1': '拟结合投诉记录核实舒适度约束，具体控制策略待工程确认',
        'energy.strategy_2': '拟结合运行记录评估控制方式及设备组合，实施范围待工程确认',
    }
    return dict(values=values, rows=rows, automation=bool(automation))


def selected_slides(data):
    """公共章节去重；工程审批页在审批链路接通前不导出。"""
    return [item['id'] for item in manifest()['slides']
            if not item.get('requiresApproval')
            and item['id'] not in ('energy.cover', 'energy.project', 'energy.close')
            and not item['id'].endswith('.divider')
            and (item['defaultInclude'] or (item['id'] == 'energy.automation' and data['automation']))]


def equipment_pages(root, data):
    """保留模板表头、单元格样式与位置，每页最多八条，不丢弃设备。"""
    from copy import deepcopy
    limit = next(item['repeatRows']['maxRowsPerSlide'] for item in manifest()['slides']
                 if item['id'] == 'energy.equipment')
    rows = data['rows'] or [dict.fromkeys(ROW_FIELDS, '')]
    for offset in range(0, len(rows), limit):
        page = deepcopy(root)
        pptx.fill_table(page, [[row[key] for key in ROW_FIELDS] for row in rows[offset:offset + limit]])
        if len(rows) > limit:
            pptx.set_text(pptx.named_shape(page, 'title'), f'能源管家 | 空调系统与管理现状（{offset // limit + 1}）')
        yield page
