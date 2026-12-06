/* Project-shared network fields reuse the standard save queue and backend validation. */
(function () {
  'use strict';
  document.addEventListener('DOMContentLoaded', function () {
    var root = document.querySelector('.network-survey');
    if (!root) return;
    var body = root.querySelector('.grp-body');
    var row = function (key) { return root.querySelector('#field-net_' + key); };
    function control(key) { return root.querySelector('[data-key="net_' + key + '"]'); }
    function read(key) {
      var el = control(key);
      if (!el) return '';
      if (el.classList.contains('choice-field')) {
        if (el.dataset.type === 'choice-list') return Array.from(el.querySelectorAll('input:checked')).map(function (i) { return i.value; });
        var selected = el.querySelector('input:checked, select option:checked');
        return selected ? selected.value : '';
      }
      return el.value.trim();
    }
    function heading(text, before) {
      var h = document.createElement('h3'); h.className = 'net-heading'; h.textContent = text;
      body.insertBefore(h, before); return h;
    }
    heading('网络接入条件', body.firstChild);
    heading('视频接入与多网段', row('scope'));
    heading('结论判定', row('final'));
    var intro = document.createElement('p'); intro.className = 'hint';
    intro.textContent = '本页按项目共享，修改后自动保存，其他管家刷新即可看到同一份答案。';
    body.insertBefore(intro, body.children[1]);
    var graph = document.createElement('div'); graph.className = 'net-graph';
    graph.innerHTML = '<h4>服务器与现场设备的网络链路</h4><p class="hint">填写距离与通网情况；选择“否”后继续确认完整路由和跨层布线。</p><div class="net-diagram"><svg class="net-wires" aria-hidden="true"></svg><div class="net-server"><strong>▤<br>灵石服务器</strong><span class="hint" data-net-mode></span></div><div class="net-links"></div></div>';
    body.insertBefore(graph, row('restrictions'));
    var diagram = graph.querySelector('.net-diagram'), links = graph.querySelector('.net-links');
    var endpoints = [['smart','智能化网络交换机'],['wan','外网交换机'],['pc','终端电脑']];
    endpoints.forEach(function (e) {
      var item = document.createElement('div'); item.className = 'net-link'; item.dataset.link = e[0];
      item.innerHTML = '<div class="net-link-card"><div class="net-link-title"></div><div class="net-link-fields"></div><div class="net-link-follow"></div><p class="net-na hint" hidden>纯内网部署，本次不要求外网链路。</p></div><div class="net-endpoint"></div>';
      item.querySelector('.net-link-title').textContent = e[1] + '链路';
      item.querySelector('.net-endpoint').textContent = e[1];
      ['distance','connected'].forEach(function (suffix) { item.querySelector('.net-link-fields').appendChild(row(e[0]+'_'+suffix)); });
      ['route','floor'].forEach(function (suffix) { item.querySelector('.net-link-follow').appendChild(row(e[0]+'_'+suffix)); });
      links.appendChild(item);
    });
    var result = document.createElement('div'); result.className = 'net-assessment'; result.setAttribute('role','status');
    body.insertBefore(result, row('final'));
    var ruleNote = document.createElement('p'); ruleNote.className = 'hint net-rule-note';
    ruleNote.textContent = '系统建议供现场复核，K1 由填报人选择。宽带开通计划、接入许可、跨网段责任方及机柜可用性未单独采集，相关情况提示核实，不自动判红。纯内网一体机不以外网作为前提。';
    body.insertBefore(ruleNote, row('final'));
    function draw() {
      if (!diagram.getClientRects().length) return;
      var box=diagram.getBoundingClientRect(),server=graph.querySelector('.net-server').getBoundingClientRect();
      var mobile=window.matchMedia('(max-width:700px)').matches;
      var sx=(mobile?server.left+server.width/2:server.right)-box.left, sy=(mobile?server.bottom:server.top+server.height/2)-box.top;
      var svg=graph.querySelector('svg'); svg.setAttribute('viewBox','0 0 '+box.width+' '+box.height); svg.replaceChildren();
      endpoints.forEach(function(e){
        var item=links.querySelector('[data-link="'+e[0]+'"]'),end=item.querySelector('.net-endpoint').getBoundingClientRect();
        var x=end.left-box.left,y=end.top+end.height/2-box.top,na=e[0]==='wan'&&read('mode')==='一体机部署（纯内网）';
        var p=document.createElementNS('http://www.w3.org/2000/svg','path');
        p.setAttribute('d',mobile?'M '+sx+' '+sy+' V '+(sy+12)+' H 7 V '+y+' H '+x:'M '+sx+' '+sy+' H '+(sx+18)+' V '+y+' H '+x);
        p.setAttribute('fill','none');p.setAttribute('stroke',na?'#a6b5c9':read(e[0]+'_connected')==='是'?'#529f80':read(e[0]+'_connected')==='否'?'#c78c42':'#a6b5c9');p.setAttribute('stroke-width','2');
        if(na)p.setAttribute('stroke-dasharray','5 4');svg.appendChild(p);
      });
    }
    function update() {
      var local=read('mode')==='一体机部署（纯内网）', issues=[], extra=[];
      var need=function(k,label){if(read(k)==='')issues.push([k,label+'未填写']);};
      var add=function(k,text){issues.push([k,text]);};
      row('internet_other').hidden=read('internet')!=='其他';
      row('restriction_details').hidden=read('restrictions').length===0;
      graph.querySelector('[data-net-mode]').textContent=local?'一体机 · 纯内网':read('mode')||'待选择部署形式';
      endpoints.forEach(function(e){
        var item=links.querySelector('[data-link="'+e[0]+'"]'),na=local&&e[0]==='wan';
        item.querySelector('.net-link-fields').hidden=na;
        item.querySelector('.net-link-follow').hidden=na||read(e[0]+'_connected')!=='否';
        item.querySelector('.net-na').hidden=!na;
        item.dataset.state=na?'na':read(e[0]+'_connected')==='是'?'yes':read(e[0]+'_connected')==='否'?'no':'';
        if(na)return;
        need(e[0]+'_distance',e[1]+'距离');need(e[0]+'_connected',e[1]+'通网情况');
        if(read(e[0]+'_connected')==='否'){
          need(e[0]+'_route',e[1]+'完整路由情况');need(e[0]+'_floor',e[1]+'跨层布线情况');
          add(e[0]+'_connected',e[1]+'尚未通网'+(read(e[0]+'_route')==='否'?'，没有完整路由':'')+(read(e[0]+'_floor')==='是'?'，需跨层布线':'')+'，需落实后进场');
        }
      });
      ['engineer','phone','mode','location','internet','terminal','scope','channels','nvrs','expansion','segments'].forEach(function(k){need(k,control(k).closest('.fld-row').querySelector('.lb').textContent);});
      ['smart_distance','wan_distance','pc_distance','channels','nvrs'].forEach(function(k){
        if(local&&k==='wan_distance')return;
        var v=read(k),n=Number(v);
        if(v!==''&&(!Number.isFinite(n)||n<0||(['channels','nvrs'].includes(k)&&!Number.isInteger(n))))add(k,'请核实非负数字，接入路数与 NVR 台数须为整数');
      });
      if(read('internet')==='其他')need('internet_other','其他外网情况');
      if(!local&&read('mode')){
        if(read('internet').includes('重新拉线'))add('internet','需落实部署位置外网拉线');
        if(read('internet').includes('新装宽带'))add('internet','需新装宽带，请核实开通计划后排期');
        if(read('internet').includes('不允许'))add('internet','外网不允许使用，需核实常规部署可用方案及接入许可');
        if(read('internet')==='其他')add('internet','其他外网情况需确认是否满足常规部署');
      }
      if(read('location').startsWith('风险位置'))add('location','风险部署位置需确认安装与运行条件');
      if(['只有老旧电脑（不建议用）','没有'].includes(read('terminal')))add('terminal','需落实可用管理终端');
      if(read('restrictions').length){
        need('restriction_details','网络限制具体内容');
        if(!(local&&read('restrictions').every(function(v){return v==='不允许使用外网 / 外网使用需审批';})))add('restrictions','存在网络管控、审批、安全策略或限速情况，请核实是否满足部署要求');
      }
      if(['只口头说了大致范围','未明确'].includes(read('scope')))add('scope','视频接入范围需明确为点位清单');
      if(read('segments')==='未知')add('segments','需核实视频网段情况');
      if(read('segments')==='多网段且不互通')add('segments','跨网段不互通，需核实配置责任方；未确认无责任方前不自动判红');
      var untouched=!Array.from(root.querySelectorAll('[data-key]')).some(function(el){var v=read(el.dataset.key.replace('net_',''));return Array.isArray(v)?v.length:v!=='';});
      result.className='net-assessment '+(untouched?'pending':issues.length?'yellow':'green');result.replaceChildren();
      var title=document.createElement('strong');title.textContent=untouched?'待判定：请填写现场信息':issues.length?'建议黄灯：需落实条件或补齐信息':'建议绿灯：已填信息未发现阻塞';result.appendChild(title);
      var ul=document.createElement('ul');
      (untouched?[]:issues).forEach(function(i){var li=document.createElement('li'),a=document.createElement('a');a.href='#field-net_'+i[0];a.textContent=i[1];li.appendChild(a);ul.appendChild(li);});result.appendChild(ul);
      requestAnimationFrame(draw);
    }
    root.addEventListener('input',update);root.addEventListener('change',update);
    root.addEventListener('click',function(e){if(e.target.closest('.choice-clear'))update();});
    new ResizeObserver(draw).observe(diagram);window.addEventListener('resize',draw);update();
  });
})();
