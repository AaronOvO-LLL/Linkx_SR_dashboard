"""Applicability of network branches; stored answers survive switching branches."""
import json


def field_active(key, values):
    if not key.startswith('net_'):
        return True

    def get(name):
        row = values.get('net_' + name)
        try:
            return json.loads(row['value_json']) if row else None
        except (ValueError, TypeError):
            return None

    if key.startswith('net_wan_') and get('mode') == '一体机部署（纯内网）':
        return False
    if key == 'net_internet_other':
        return get('internet') == '其他'
    if key == 'net_restriction_details':
        return bool(get('restrictions'))
    for endpoint in ('smart', 'wan', 'pc'):
        if key in ('net_' + endpoint + '_route', 'net_' + endpoint + '_floor'):
            return get(endpoint + '_connected') == '否'
    return True
