// Browser requests are bridged into a real Flask test client and isolated SQLite.
// This avoids requiring a loopback exception in managed desktop environments.
const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const {spawn}=require('node:child_process');
const readline=require('node:readline'),path=require('node:path'),fs=require('node:fs'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),out=path.join(root,'.verify-temp');fs.mkdirSync(out,{recursive:true});
const python=spawn(process.env.NETWORK_TEST_PYTHON||path.join(root,'.venv/Scripts/python.exe'),['-u','-c',`
import sys,json,base64
from tests.test_input_modes import InputModeTests
from core import repo
case=InputModeTests();case.setUp()
a=repo.ensure_product(case.project['id'],'safety_butler')
b=repo.ensure_product(case.project['id'],'fire_butler')
print(json.dumps({'safety':a['id'],'fire':b['id']}),flush=True)
try:
 for line in sys.stdin:
  cmd=json.loads(line)
  r=case.client.open(cmd['path'],method=cmd['method'],data=cmd.get('body'),headers=cmd.get('headers',{}))
  print(json.dumps({'status':r.status_code,'type':r.content_type,'body':base64.b64encode(r.data).decode()}),flush=True)
finally: case.tearDown()
`],{cwd:root,env:{...process.env,PYTHONUTF8:'1',TEMP:out,TMP:out},stdio:['pipe','pipe','pipe']});
const pending=[];let metaResolve,metaReject;let stderr='';python.stderr.on('data',x=>stderr+=x);const metadata=new Promise((r,j)=>{metaResolve=r;metaReject=j});
readline.createInterface({input:python.stdout}).on('line',line=>{try{const data=JSON.parse(line);if(data.safety)metaResolve(data);else pending.shift()?.resolve(data)}catch(e){pending.shift()?.reject(e)}});
python.on('exit',code=>{const e=new Error('Fixture exit '+code+': '+stderr);metaReject(e);pending.splice(0).forEach(p=>p.reject(e))});
function rpc(cmd){return new Promise((resolve,reject)=>{pending.push({resolve,reject});python.stdin.write(JSON.stringify(cmd)+'\n')})}
(async()=>{let browser;try{
const meta=await metadata;browser=await chromium.launch({channel:'chrome',headless:true});const page=await browser.newPage({viewport:{width:1440,height:1000}});const errors=[];page.on('pageerror',e=>errors.push(e.message));
await page.route('http://survey.test/**',async route=>{const req=route.request(),url=new URL(req.url());const res=await rpc({path:url.pathname+url.search,method:req.method(),body:req.postData(),headers:req.headers()});await route.fulfill({status:res.status,contentType:res.type,body:Buffer.from(res.body,'base64')})});
const visit=async id=>page.goto('http://survey.test/p/'+id+'/review');const ctl=k=>page.locator('[data-key="net_'+k+'"]');
async function select(k,v){const done=page.waitForResponse(r=>r.url().endsWith('/field')&&r.request().postDataJSON().key==='net_'+k);await ctl(k).getByRole('radio',{name:v,exact:true}).check();assert.equal((await done).status(),200)}
async function fill(k,v){const done=page.waitForResponse(r=>r.url().endsWith('/field')&&r.request().postDataJSON().key==='net_'+k);await ctl(k).fill(v);assert.equal((await done).status(),200)}
await visit(meta.safety);assert.equal(await page.locator('.net-link').count(),3);assert.equal(await page.locator('h2[data-section]').nth(1).getAttribute('data-section'),'pre_network');
await fill('engineer','浏览器王工');await select('mode','常规部署（通外网）');await select('wan_connected','否');assert.equal(await page.locator('[data-link="wan"] .net-link-follow').isVisible(),true);await select('wan_route','是');await select('wan_floor','是');await fill('wan_distance','65');
await page.locator('.net-graph').scrollIntoViewIfNeeded();await page.screenshot({path:path.join(out,'network-integrated-desktop.png')});
await select('mode','一体机部署（纯内网）');assert.equal(await ctl('wan_distance').isVisible(),false);assert.doesNotMatch(await page.locator('.net-assessment').innerText(),/外网交换机尚未通网|外网交换机距离/);
const saved=page.waitForResponse(r=>r.url().endsWith('/field')&&r.request().postDataJSON().key==='net_restrictions');await ctl('restrictions').getByRole('checkbox',{name:'内网属于受控网络',exact:true}).check();assert.equal((await saved).status(),200);assert.equal(await ctl('restriction_details').isVisible(),true);await fill('restriction_details','已向甲方申请策略');
await select('internet','其他');await fill('internet_other','现场待核查');await select('internet','部署位置已有可用外网网口');assert.equal(await ctl('internet_other').isVisible(),false);
await visit(meta.fire);assert.equal(await ctl('engineer').inputValue(),'浏览器王工');assert.equal(await ctl('restriction_details').inputValue(),'已向甲方申请策略');assert.equal(await ctl('wan_distance').isVisible(),false);
await select('mode','常规部署（通外网）');assert.equal(await ctl('wan_distance').inputValue(),'65');assert.equal(await page.locator('[data-link="wan"] .net-link-follow').isVisible(),true);await select('wan_connected','是');assert.equal(await page.locator('[data-link="wan"] .net-link-follow').isVisible(),false);
await select('final','红：存在否决项，暂停排期');await visit(meta.safety);assert.equal(await ctl('final').getByRole('radio',{name:'红：存在否决项，暂停排期',exact:true}).isChecked(),true);
await page.setViewportSize({width:390,height:844});await page.locator('.net-graph').scrollIntoViewIfNeeded();await page.screenshot({path:path.join(out,'network-integrated-mobile.png')});assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
assert.deepEqual(errors,[]);console.log('PASS: real Flask/SQLite autosave, cross-butler shared refresh, conditional graph, pure intranet exception, persisted manual conclusion and mobile layout.');
}finally{await browser?.close();python.stdin.end()}})().catch(e=>{console.error(e);process.exitCode=1;python.kill()});
