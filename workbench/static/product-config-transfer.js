'use strict';
// Imported data is inert configuration. Never evaluate code or dereference URLs.
const keyPattern=/^[a-z][a-z0-9_]*$/;
const plain=x=>x!==null&&typeof x==='object'&&!Array.isArray(x);
function validateImport(data){
 let products;
 if(plain(data)&&['lingshi-product-demo-draft','lingshi-product-config'].includes(data.format)){
  if(![1,2].includes(data.version))throw Error('暂不支持此草稿版本。');products=data.products;
 }else if(plain(data)&&Array.isArray(data.products))products=data.products;
 else if(plain(data)&&data.product_type)products=[data];
 else throw Error('请选择产品管理 导出的 JSON，或包含 product_type、groups、fields 的单产品配置。');
 if(!Array.isArray(products)||!products.length||products.length>100)throw Error('配置需包含 1～100 个产品。');
 const ids=new Set();
 for(const p of products){
  if(!plain(p)||!keyPattern.test(p.product_type)||ids.has(p.product_type))throw Error('产品标识格式无效或文件内重复。');ids.add(p.product_type);
  if(typeof p.name!=='string'||!p.name.trim()||p.name.length>80)throw Error(p.product_type+'：产品名称不能为空，且最多 80 字。');
  if(!Array.isArray(p.groups)||!Array.isArray(p.fields)||p.groups.length>300||p.fields.length>3000)throw Error(p.name+'：缺少 groups / fields 或数量超限。只含字段包引用的清单需要先展开。');
  const groups=new Set(),fields=new Set();
  for(const g of p.groups){if(!plain(g)||!keyPattern.test(g.key)||groups.has(g.key)||typeof g.name!=='string'||!g.name.trim())throw Error(p.name+'：分组名称或标识无效、重复。');groups.add(g.key);
   if(g.section_key&&!sectionKey(g.section_key))throw Error(p.name+'：分组 '+g.name+' 的板块不受支持。');}
  for(const f of p.fields){
   if(!plain(f)||!keyPattern.test(f.key)||fields.has(f.key)||typeof f.label!=='string'||!f.label.trim()||!groups.has(f.group))throw Error(p.name+'：字段标识重复、名称缺失或引用了不存在的分组。');fields.add(f.key);
   if(!Object.hasOwn(types,f.type))throw Error(p.name+' / '+f.key+'：不支持的字段类型 '+f.type);
   if(f.required!=null&&typeof f.required!=='boolean')throw Error(f.key+'：required 应为布尔值。');
   if(f.value_scope!=null&&!['project','product'].includes(f.value_scope))throw Error(f.key+'：答案归属无效。');
   if(f.validate!=null){if(!plain(f.validate))throw Error(f.key+'：validate 应为对象。');for(const k of ['min','max'])if(f.validate[k]!=null&&(typeof f.validate[k]!=='number'||!Number.isFinite(f.validate[k])))throw Error(f.key+'：数值边界无效。');if(f.validate.min!=null&&f.validate.max!=null&&f.validate.min>f.validate.max)throw Error(f.key+'：最小值不能大于最大值。');if(f.validate.integer!=null&&typeof f.validate.integer!=='boolean')throw Error(f.key+'：integer 应为布尔值。');}
   if(['select','multiselect'].includes(f.type)){if(!Array.isArray(f.options)||!f.options.length)throw Error(f.key+'：缺少候选项。');const vs=values(f);if(vs.some(v=>typeof v!=='string'||!v.trim())||new Set(vs).size!==vs.length)throw Error(f.key+'：候选项无效或重复。');}
   for(const k of ['help','ai_hint','placeholder','unit'])if(f[k]!=null&&typeof f[k]!=='string')throw Error(f.key+'：'+k+' 应为文字。');
  }
  if(p.sections!=null){if(!Array.isArray(p.sections))throw Error(p.name+'：sections 应为数组。');const sg=new Set();for(const s of p.sections){if(!plain(s)||!sectionKey(s.key)||!Array.isArray(s.groups))throw Error(p.name+'：板块定义无效。');for(const g of s.groups){if(!plain(g)||!groups.has(g.key)||sg.has(g.key))throw Error(p.name+'：板块内分组无效或重复。');sg.add(g.key);if(g.fields!=null&&(!Array.isArray(g.fields)||g.fields.some(k=>!fields.has(k)||p.fields.find(f=>f.key===k).group!==g.key)))throw Error(p.name+'：板块中的字段引用无效。');}}}
 }
 return products.map(p=>{const n=clone(p);n.name=n.name.trim();n.status=n.status==='active'?'active':'inactive';n.template_version=typeof n.template_version==='string'?n.template_version:'0.1.0';n.short_desc=typeof n.short_desc==='string'?n.short_desc:'';n.fields.forEach(f=>f.value_scope??='product');return normalizeProduct(n);});
}
$('#import').onclick=()=>{$('#import-file').value='';$('#import-file').click();};
$('#import-file').onchange=async e=>{
 const file=e.target.files[0];if(!file)return;
 try{
  if(file.size>10*1024*1024)throw Error('文件超过 10 MB，请拆分后导入。');
  let parsed;try{parsed=JSON.parse((await file.text()).replace(/^\uFEFF/,''));}catch{throw Error('JSON 格式有误，请检查逗号、引号和文件内容。');}
  const products=validateImport(parsed),conflicts=products.filter(p=>state.products.some(x=>x.product_type===p.product_type));
  openEditor('导入 JSON · 检查配置',`<div class="import-summary"><b>${esc(file.name)}</b><p>检查通过：${products.length} 个产品，${products.reduce((n,p)=>n+p.fields.length,0)} 个字段；其中 ${conflicts.length} 个产品标识已存在。</p><p>仅导入配置，不导入其他文件中的操作记录。</p></div><div class="import-list">${products.map(p=>`<div><strong>${esc(p.name)}</strong><small>${esc(p.product_type)} · ${p.fields.length} 字段 · ${state.products.some(x=>x.product_type===p.product_type)?'同标识冲突':'新产品'}</small><p>${SECTIONS.map(s=>s.name+' '+p.fields.filter(f=>fieldSection(p,f)===s.key).length).join(' / ')}</p></div>`).join('')}</div><div class="form-grid"><label class="wide">同标识产品处理方式<select name="conflict"><option value="skip">跳过，保留已有产品</option><option value="copy">作为新产品副本导入（自动生成新标识）</option><option value="replace">替换同标识产品的后台草稿</option></select></label><label class="check wide"><input type="checkbox" name="ack"> 已了解：选择替换时，当前后台草稿会被替换</label><small class="wide">三大板块会随配置保留；旧配置中的前期网络踏勘归入交付条件。没有板块信息的分组，优先匹配现有产品；其余归入项目基础信息后可再调整。</small></div>`,d=>{
   const mode=d.get('conflict');if(mode==='replace'&&conflicts.length&&!d.has('ack'))throw Error('请勾选确认替换后台草稿，或选择跳过 / 副本导入。');
   const incoming=clone(products).filter(p=>mode!=='skip'||!state.products.some(x=>x.product_type===p.product_type));if(!incoming.length)throw Error('所有产品都已存在。请选择副本导入或替换。');
   return commit('导入 JSON 配置：'+incoming.length+' 个产品（'+{skip:'跳过冲突',copy:'冲突生成副本',replace:'替换同标识'}[mode]+'）',()=>{const used=new Set(state.products.map(p=>p.product_type));for(const p of incoming){const index=state.products.findIndex(x=>x.product_type===p.product_type);if(index>=0&&mode==='replace')state.products[index]=p;else{if(used.has(p.product_type)){p.product_type=uniqueProductKey(p.product_type,used);p.name+='（导入副本）';}state.products.push(p);used.add(p.product_type);}}selected=incoming[0].product_type;activeSection='project';resetFilters();});
  });
 }catch(error){openEditor('导入失败',`<div class="import-summary"><p class="import-error">${esc(error.message)}</p><p>已有草稿未修改。可以修正文件后重新选择。</p></div>`,()=>true);}
};
function uniqueProductKey(base,used=new Set(state.products.map(p=>p.product_type))){let n=1;while(used.has(base+'_copy'+n))n++;return base+'_copy'+n;}
$('#copy-product').onclick=()=>{
 const p=current();openEditor('从已有产品复制配置',`<div class="form-grid"><label class="wide">来源产品<select name="source">${opts(state.products.map(p=>[p.product_type,p.name]),p.product_type)}</select></label><div id="copy-summary" class="wide import-summary"></div>${input('name','新产品名称 *',p.name+'（副本）','required maxlength="80"')}${input('key','新产品标识 *',uniqueProductKey(p.product_type),'required pattern="[a-z][a-z0-9_]*"')}<h3>选择要复制的板块</h3>${SECTIONS.map(s=>`<label class="check wide"><input type="checkbox" name="sections" value="${s.key}" checked> ${s.name} <span data-copy-count="${s.key}"></span></label>`).join('')}<small class="wide">复制字段、分组、选项、填写规则与 AI 提示；不复制项目答案和操作记录。新产品默认停用，修改并发布启用后即可用于新项目。</small></div>`,d=>{
  const source=state.products.find(p=>p.product_type===d.get('source')),key=d.get('key').trim(),name=d.get('name').trim(),sections=d.getAll('sections');if(!name)throw Error('请填写新产品名称。');if(!keyPattern.test(key)||state.products.some(p=>p.product_type===key))throw Error('新产品标识无效或已存在。');if(!sections.length)throw Error('请至少选择一个板块。');
  const p=clone(source);Object.assign(p,{product_type:key,name,status:'inactive'});p.groups=p.groups.filter(g=>sections.includes(g.section_key));p.fields=p.fields.filter(f=>p.groups.some(g=>g.key===f.group));p.sections=[];
  return commit('从 '+source.name+' 复制配置到 '+name,()=>{state.products.push(normalizeProduct(p));selected=key;activeSection=sections[0];resetFilters();});
 });
 const sourceSelect=$('#edit-form [name="source"]'),update=()=>{const source=state.products.find(p=>p.product_type===sourceSelect.value);$('#copy-summary').textContent=source.fields.length+' 个字段 · 模板 v'+source.template_version+' · 副本与来源独立编辑';for(const s of SECTIONS)$('#editor-body [data-copy-count="'+s.key+'"]').textContent='（'+source.fields.filter(f=>fieldSection(source,f)===s.key).length+' 字段）';$('#edit-form [name="name"]').value=source.name+'（副本）';$('#edit-form [name="key"]').value=uniqueProductKey(source.product_type);};sourceSelect.onchange=update;update();
};
