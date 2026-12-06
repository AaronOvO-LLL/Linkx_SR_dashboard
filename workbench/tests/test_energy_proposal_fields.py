"""能源设备踏勘新增字段：排序、真实读写及发布后的历史快照保护。"""
import copy
import unittest
from unittest.mock import patch
from core import fieldmodel,product_catalog as catalog,repo
from core.config import field_config
from services import survey
from tests.test_input_modes import InputModeTests

KEYS=['energy_scope','energy_consumption_history','energy_metering_boundary','energy_automation_systems','energy_savings_assumptions']

class EnergyProposalFieldsTests(unittest.TestCase):
 def setUp(self):
  self.fixture=InputModeTests();self.fixture.setUp();self.addCleanup(self.fixture.tearDown)

 def test_new_fields_are_before_station_and_use_the_same_saved_data(self):
  pp=repo.ensure_product(self.fixture.project['id'],'energy_butler')
  model=field_config(pp)
  fields=[f for f in model['fields'] if f['group']=='delivery_2']
  self.assertEqual([f['key'] for f in fields],KEYS+['energy_station_survey'])
  self.assertTrue(all(not f['required'] for f in fields[:5]))
  values=['主冷站及A栋办公区，改造冷冻泵','主冷站2025年120万kWh，来源为独立电表','仅主冷站能耗，不含末端和非空调设备',['BA','BMS'],'工程评估预计8%至12%，按2025年基准，待工程复核']
  for key,value in zip(KEYS,values):
   response=self.fixture.client.post('/p/'+pp['id']+'/field',json={'key':key,'value':value})
   self.assertEqual(response.status_code,200,response.data[:200])
  saved=repo.field_values(pp['id'])
  for key,value in zip(KEYS,values):self.assertEqual(repo.json.loads(saved[key]['value_json']),value)
  html=self.fixture.client.get('/p/'+pp['id']+'/review').get_data(as_text=True)
  offsets=[html.index('data-key="'+f['key']+'"') for f in fields]
  self.assertEqual(offsets,sorted(offsets))
  self.assertIn('120万kWh',html)

 def test_publishing_does_not_change_old_project_schema_or_answers(self):
  loader=fieldmodel.load_field_model
  new=loader('energy_butler');old=copy.deepcopy(new)
  old['fields']=[f for f in old['fields'] if f['key'] not in KEYS]
  for section in old['sections']:
   for group in section['groups']:group['fields']=[k for k in group['fields'] if k not in KEYS]
  old['template_version']='0.5.1'
  with patch.object(fieldmodel,'load_field_model',side_effect=lambda key:copy.deepcopy(old) if key=='energy_butler' else loader(key)):
   state=catalog.read()
   pp=repo.ensure_product(self.fixture.project['id'],'energy_butler')
   survey.save_field_value(pp,self.fixture.project,{'key':'energy_schedule','value':'工作日8点至18点'})
  products=copy.deepcopy(state['state']['products'])
  target=next(p for p in products if p['product_type']=='energy_butler')
  for attr in ['fields','groups','sections','legacy_fields']:target[attr]=copy.deepcopy(new.get(attr,[]))
  state=catalog.save(products,state['revision'],'test')
  catalog.publish(state['revision'],'test')
  self.assertFalse(set(KEYS)&{f['key'] for f in field_config(pp)['fields']})
  self.assertEqual(repo.json.loads(repo.field_values(pp['id'])['energy_schedule']['value_json']),'工作日8点至18点')
  project=repo.create_project('dept1',{'name':'新版本字段测试'})
  fresh=repo.ensure_product(project['id'],'energy_butler')
  self.assertTrue(set(KEYS)<={f['key'] for f in field_config(fresh)['fields']})

if __name__=='__main__':unittest.main()
