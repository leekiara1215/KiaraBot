const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('../../../panel/node_modules/jsdom');
const root = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(root,'ui/index.html'),'utf8').replace(/<script[^>]*><\/script>/g,'');
const script = fs.readFileSync(path.join(root,'ui/app.js'),'utf8');
const tick = () => new Promise(resolve => setTimeout(resolve,30));
function setup(status={installed:false,running:false,phase:'not_installed',services:{},plugins:[]},override={}) {
  const dom=new JSDOM(html,{runScripts:'outside-only',pretendToBeVisual:true,url:'http://tauri.localhost'});
  const calls=[];
  const intervals=[];
  dom.window.setInterval=(callback,delay)=>{intervals.push({callback,delay});return intervals.length;};
  const setTimeout = dom.window.setTimeout.bind(dom.window);
  dom.window.setTimeout = (callback, delay) => setTimeout(callback, delay === 450 ? 5 : delay);
  dom.window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
  dom.window.HTMLDialogElement.prototype.close=function(){this.open=false;};
  dom.window.__TAURI__={core:{invoke:async(command,args={})=>{
    calls.push({command,args});
    if(command==='shell_info')return {version:'0.1.0-beta.1',resources_available:true,data_dir:'/private/test-instance'};
    if(command==='product_action'){
      if(override[args.action])return override[args.action](args.payload);
      if(args.action==='status')return {ok:true,code:'ok',data:status};
      if(args.action==='plugin-list')return {ok:true,code:'ok',data:{plugins:[]}};
      return {ok:true,code:'ok',data:{}};
    }
    return {ok:true,code:'ok',data:{}};
  }},event:{listen:async()=>{}}};
  dom.window.eval(script);
  return {dom,calls,intervals,document:dom.window.document};
}

test('uninstalled UI reports actual state and provides password setup',async()=>{
  const {dom,document}=setup();
  try{await tick();assert.match(document.body.textContent,/待首次安装/);assert.ok(document.querySelector('#install-form'));assert.equal(document.querySelector('#install-password').type,'password');assert.match(document.querySelector('#content').textContent,/0 个插件/);}finally{dom.window.close();}
});

test('installer sends password in IPC payload and clears the DOM field immediately',async()=>{
  let received;
  const {dom,document,calls}=setup(undefined,{install:async(payload)=>{received=payload;return {ok:true,code:'ok',data:{}};}});
  try{
    await tick();document.querySelector('#install-password').value='private-test-password';
    document.querySelector('#install-form').dispatchEvent(new dom.window.Event('submit',{bubbles:true,cancelable:true}));
    assert.equal(document.querySelector('#install-password').value,'');
    await tick();assert.equal(received.password,'private-test-password');
    assert.ok(!document.body.textContent.includes('private-test-password'));
    assert.ok(calls.some(call=>call.command==='product_action'&&call.args.action==='install'));
  }finally{dom.window.close();}
});

test('backend failure is visible and never becomes a successful status',async()=>{
  const {dom,document}=setup(undefined,{status:async()=>({ok:false,code:'resources_missing',message:'资源不完整'})});
  try{await tick();assert.match(document.querySelector('#live-state').textContent,/状态不可用/);assert.match(document.querySelector('#feedback').textContent,/resources_missing/);assert.match(document.querySelector('#content').textContent,/尚未确认/);}finally{dom.window.close();}
});

test('server-controlled plugin names are escaped',async()=>{
  const injected='<img src=x onerror="window.compromised=true">';
  const {dom,document}=setup({installed:true,running:true,phase:'complete',services:{},plugins:[]},{'plugin-list':async()=>({ok:true,code:'ok',data:{plugins:[{id:'one',name:injected,version:'1',desired:'DESIRED_STOPPED'}]}})});
  try{await tick();document.querySelector('[data-page="plugins"]').click();await tick();assert.match(document.querySelector('#content').textContent,/<img src=x/);assert.equal(document.querySelector('#content img'),null);assert.equal(dom.window.compromised,undefined);}finally{dom.window.close();}
});

test('QQ account list switches the saved reply model with its current version', async () => {
  const endpoint='https://api.deepseek.com/chat/completions';
  const changed=[];
  const {dom,document,calls}=setup({installed:true,running:true,phase:'complete',services:{},plugins:[]},{
    'model-status':async()=>({ok:true,data:{configuration:{
      model:'current-model',endpoint,secret_configured:true,version:'8'
    }}}),
    'model-catalog':async()=>({ok:true,data:{model_ids:['other-model']}}),
    'model-switch':async(payload)=>{changed.push(payload);return {ok:true,data:{model:payload.model}};},
  });
  try{
    await tick();
    document.querySelector('[data-page="qq"]').click();
    await tick();
    document.querySelector('#qq-switch-model').click();
    await tick();
    const form=document.querySelector('#qq-model-form');
    const select=document.querySelector('#qq-model-select');
    const submit=form.querySelector('button[type=submit]');
    assert.equal(select.value,'current-model');
    assert.match(document.querySelector('#modal-body').textContent,/本机 QQ 账号共用/);
    assert.equal(submit.disabled,true);
    assert.equal(JSON.stringify(calls.find(call=>call.args.action==='model-catalog').args.payload),
      JSON.stringify({base_url:endpoint}));
    select.value='other-model';
    select.dispatchEvent(new dom.window.Event('change'));
    assert.equal(submit.disabled,false);
    form.dispatchEvent(new dom.window.Event('submit',{cancelable:true}));
    await tick();
    assert.equal(JSON.stringify(changed),JSON.stringify([{model:'other-model',expected_version:'8'}]));
    assert.equal(document.querySelector('#modal').open,false);
  }finally{dom.window.close();}
});

test('provider presets auto-load their catalogs after key entry and submit the selected model', async () => {
  const presets = [
    ['openai', 'https://api.openai.com/v1', 'openai-live-fixture'],
    ['deepseek', 'https://api.deepseek.com', 'deepseek-live-fixture'],
    ['gemini', 'https://generativelanguage.googleapis.com/v1beta/openai', 'gemini-live-fixture'],
    ['qwen', 'https://dashscope.aliyuncs.com/compatible-mode/v1', 'qwen-live-fixture'],
  ];
  const { dom, document, calls } = setup(undefined, {
    'model-catalog': async ({base_url}) => ({
      ok: true, data: {model_ids: [presets.find(([, url]) => url === base_url)[2]]},
    }),
  });
  try {
    await tick();
    document.querySelector('[data-page="models"]').click();
    const form = document.querySelector('#model-form');
    assert.equal(form.elements.model_provider.value, 'openai');
    const choice = document.querySelector('#model-preset-choice');
    for (const [name, base_url, model] of presets) {
      form.querySelector(`[value="${name}"]`).click();
      assert.equal(document.querySelector('#model-endpoint-value').textContent, base_url);
      assert.equal(choice.value, '');
      form.elements.api_key.value = 'private-model-key';
      form.elements.api_key.dispatchEvent(new dom.window.Event('input', {bubbles: true}));
      await tick();
      assert.equal(choice.value, model);
      form.requestSubmit();
      assert.equal(form.elements.api_key.value, '');
      await tick();
    }
    const actions = calls.filter(call => call.args.action === 'model-config');
    assert.deepEqual(actions.map(({ args }) => args.action), presets.map(() => 'model-config'));
    assert.deepEqual(actions.map(({ args }) => ({ ...args.payload })),
      presets.map(([name, base_url, model]) => ({ name, base_url, model, api_key: 'private-model-key' })));
    assert.deepEqual(calls.filter(call => call.args.action === 'model-catalog')
      .map(({args}) => ({...args.payload})),
      presets.map(([, base_url]) => ({base_url, api_key: 'private-model-key'})));
    assert.ok(!document.body.textContent.includes('private-model-key'));
  } finally {
    dom.window.close();
  }
});

test('bound model appears above provider settings and the top refresh updates its balance', async () => {
  let amount = '0.00';
  const { dom, document, calls } = setup(undefined, {
    'model-status': async () => ({ ok: true, data: {
      configuration: { alias: 'deepseek', endpoint: 'https://api.deepseek.com/chat/completions',
        model: 'saved-manual-model', secret_configured: true },
      account_balance: [{ amount, currency: 'CNY' }],
    } }),
    'model-catalog': async () => ({ok: true, data: {model_ids: ['saved-manual-model', 'other-id']}}),
  });
  try {
    await tick();
    document.querySelector('[data-page="models"]').click();
    await tick();
    const form = document.querySelector('#model-form');
    const saved = document.querySelector('#model-binding-results');
    const listSection = saved.closest('section');
    assert.equal(listSection.querySelector('h2').textContent, '已绑定的模型');
    assert.equal(listSection.nextElementSibling, form);
    assert.equal(listSection.querySelectorAll('li').length, 1);
    assert.equal(listSection.querySelector('button'), null);
    assert.equal(form.elements.model_provider.value, 'deepseek');
    assert.equal(document.querySelector('#model-preset-choice').value, 'saved-manual-model');
    assert.equal(form.elements.api_key.value, '');
    assert.match(saved.textContent, /已保存/);
    assert.match(saved.textContent, /0\.00 CNY/);
    form.querySelector('[value="openai"]').click();
    form.elements.api_key.value = 'new-draft-key';
    amount = '12.50';
    document.querySelector('#refresh').click();
    await tick();
    assert.equal(form.elements.model_provider.value, 'openai');
    assert.equal(form.elements.api_key.value, 'new-draft-key');
    assert.match(saved.textContent, /DeepSeek/);
    assert.match(saved.textContent, /12\.50 CNY/);
    assert.deepEqual(calls.filter(call => call.args.action === 'model-status')
      .map(call => call.args.payload.include_balance), [true, true]);
    assert.deepEqual(calls.filter(call => call.args.action === 'model-catalog')
      .map(({args}) => ({...args.payload})), [{base_url: 'https://api.deepseek.com'}]);
  } finally {
    dom.window.close();
  }
});

test('saved configuration is re-read after an unsuccessful reply mode switch', async () => {
  let configuration = null;
  const { dom, document, calls } = setup(undefined, {
    'model-status': async () => ({ ok: true, data: { configuration, account_balance: [] } }),
    'model-config': async () => {
      configuration = { alias: 'openai', endpoint: 'https://api.openai.com/v1/chat/completions',
        model: 'gpt-6-luna', secret_configured: true };
      return { ok: false, code: 'reply_mode_recovery_pending' };
    },
  });
  try {
    await tick();
    document.querySelector('[data-page="models"]').click();
    await tick();
    const saved = document.querySelector('#model-binding-results');
    assert.match(saved.textContent, /尚未绑定/);
    const form = document.querySelector('#model-form');
    form.elements.api_key.value = 'new-draft-key';
    form.elements.model.value = 'gpt-6-luna';
    form.requestSubmit();
    await tick();
    assert.match(document.querySelector('#feedback').textContent, /reply_mode_recovery_pending/);
    assert.match(saved.textContent, /gpt-6-luna/);
    assert.doesNotMatch(saved.textContent, /0\.00/);
    saved.querySelector('[data-open="billing-openai"]').click();
    assert.ok(calls.some(call => call.command === 'open_destination' &&
      call.args.destination === 'billing-openai'));
    assert.deepEqual(calls.filter(call => call.args.action === 'model-status')
      .map(call => call.args.payload.include_balance), [true, false]);
  } finally {
    dom.window.close();
  }
});

test('switching providers clears the key and manual model IDs work with the preset endpoint', async () => {
  const { dom, document, calls } = setup(undefined, {
    'model-config': async () => ({ ok: false, code: 'input_invalid' }),
    'model-catalog': async () => ({ ok: false, code: 'model_catalog_unavailable' }),
  });
  try {
    await tick();
    document.querySelector('[data-page="models"]').click();
    const form = document.querySelector('#model-form');
    form.elements.api_key.value = 'old-provider-key';
    form.querySelector('[value="deepseek"]').click();
    assert.equal(form.elements.api_key.value, '');
    const choice = document.querySelector('#model-preset-choice');
    const manual = document.querySelector('#model-manual-id');
    choice.value = '';
    choice.dispatchEvent(new dom.window.Event('change', { bubbles: true }));
    assert.equal(manual.disabled, false);
    form.elements.api_key.value = 'new-provider-key';
    form.elements.api_key.dispatchEvent(new dom.window.Event('input', {bubbles: true}));
    await tick();
    assert.match(document.querySelector('#model-catalog-status').textContent, /无法读取可用模型/);
    assert.equal(form.checkValidity(), false);
    manual.value = 'custom-model-id';
    form.requestSubmit();
    await tick();
    assert.deepEqual({ ...calls.find(call => call.args.action === 'model-config').args.payload }, {
      name: 'deepseek', base_url: 'https://api.deepseek.com', model: 'custom-model-id', api_key: 'new-provider-key',
    });
    assert.match(document.querySelector('#feedback').textContent, /input_invalid/);
    assert.equal(document.querySelector('#model-manual-id').value, 'custom-model-id');
    assert.equal(form.elements.api_key.value, '');
  } finally {
    dom.window.close();
  }
});

test('catalog result from a previous provider is discarded after switching', async () => {
  let finish;
  const started = new Promise(resolve => { finish = resolve; });
  let completeOld;
  const {dom, document} = setup(undefined, {
    'model-catalog': ({base_url}) => base_url === 'https://api.openai.com/v1'
      ? new Promise(resolve => { completeOld = resolve; finish(); })
      : Promise.resolve({ok: true, data: {model_ids: ['deepseek-current']}}),
  });
  try {
    await tick();
    document.querySelector('[data-page="models"]').click();
    const form = document.querySelector('#model-form');
    const key = form.elements.api_key;
    const choice = document.querySelector('#model-preset-choice');
    key.value = 'openai-key';
    key.dispatchEvent(new dom.window.Event('input', {bubbles: true}));
    await started;
    form.querySelector('[value="deepseek"]').click();
    key.value = 'deepseek-key';
    key.dispatchEvent(new dom.window.Event('input', {bubbles: true}));
    completeOld({ok: true, data: {model_ids: ['old-openai-model']}});
    await tick();
    assert.deepEqual(Array.from(choice.options, option => option.value), ['deepseek-current', '']);
  } finally {
    dom.window.close();
  }
});

test('general configuration accepts an OpenAI-compatible endpoint and keeps its draft when switching', async () => {
  const { dom, document, calls } = setup();
  try {
    await tick();
    document.querySelector('[data-page="models"]').click();
    const form = document.querySelector('#model-form');
    form.querySelector('[value="custom"]').click();
    assert.equal(document.querySelector('#model-custom-fields').disabled, false);
    form.elements.name.value = 'local-chat';
    form.elements.base_url.value = 'http://localhost:8000/v1/chat/completions';
    form.elements.model.value = 'local/text-model';
    form.elements.api_key.value = 'old-key';
    form.querySelector('[value="openai"]').click();
    form.querySelector('[value="custom"]').click();
    assert.equal(form.elements.api_key.value, '');
    assert.equal(form.elements.model.value, 'local/text-model');
    form.elements.api_key.value = 'local-key';
    form.requestSubmit();
    await tick();
    assert.deepEqual({ ...calls.find(call => call.args.action === 'model-config').args.payload }, {
      name: 'local-chat', base_url: 'http://localhost:8000/v1/chat/completions',
      model: 'local/text-model', api_key: 'local-key',
    });
  } finally {
    dom.window.close();
  }
});

test('editing a custom endpoint clears its draft credential before any automatic lookup', async () => {
  const { dom, document, calls } = setup(undefined, {
    'model-catalog': async () => ({ok: true, data: {model_ids: ['local-model']}}),
  });
  try {
    await tick();
    document.querySelector('[data-page="models"]').click();
    const form = document.querySelector('#model-form');
    form.querySelector('[value="custom"]').click();
    const {base_url: address, api_key: key} = form.elements;
    address.value = 'http://localhost:8000/v1';
    address.dispatchEvent(new dom.window.Event('input', {bubbles: true}));
    key.value = 'local-draft-key';
    key.dispatchEvent(new dom.window.Event('input', {bubbles: true}));
    await tick();
    assert.equal(document.querySelector('#model-preset-choice').value, 'local-model');
    address.value = 'https://different.example/v1';
    address.dispatchEvent(new dom.window.Event('input', {bubbles: true}));
    await tick();
    assert.equal(key.value, '');
    assert.equal(document.querySelector('#model-preset-choice').value, '');
    assert.deepEqual(calls.filter(call => call.args.action === 'model-catalog')
      .map(({args}) => args.payload.base_url), ['http://localhost:8000/v1']);
  } finally {
    dom.window.close();
  }
});


test('doctor renders actual backend check identifiers and failed results',async()=>{
  const {dom,document}=setup(undefined,{doctor:async()=>({ok:true,code:'ok',data:{checks:[{check:'resources.present',ok:false,detail:'A bundled component is missing'}],blocked:false}})});
  try{await tick();document.querySelector('[data-action="doctor"]').click();await tick();assert.match(document.querySelector('#content').textContent,/resources.present/);assert.match(document.querySelector('#content').textContent,/A bundled component is missing/);assert.ok(document.querySelector('.list-row .badge.bad'));}finally{dom.window.close();}
});

test('failed stop prevents a backup mutation',async()=>{
  const {dom,document,calls}=setup(undefined,{stop:async()=>({ok:false,code:'stop_incomplete',data:{}})});
  try{await tick();document.querySelector('[data-page="backup"]').click();await tick();document.querySelector('[data-action="backup"]').click();document.querySelector('#confirm-backup').click();await tick();assert.ok(!calls.some(call=>call.args.action==='backup'));assert.match(document.querySelector('#feedback').textContent,/stop_incomplete/);}finally{dom.window.close();}
});

const readyStatus={installed:true,running:true,phase:'complete',services:{},plugins:[],qq:{account_id:'11111'},qq_connection:{connected:false,account_id:'11111',readiness:'not_ready'}};
const item=(id,status='received',extra={})=>({id,account_id:'22222',direction:status==='received'?'received':'sent',status,occurred_at:'2026-11-29T02:03:04Z',conversation:{id:'private-33333',type:'private'},text:'test '+id,segments:[],...extra});
const ok=data=>({ok:true,code:'ok',data});

test('QQ distinguishes saved binding, logged-in identity and actual connection while connecting once',async()=>{
  const {dom,document,calls}=setup(readyStatus,{'qq-status':async()=>ok({state:'online',login:{online:true,self_id:'22222',nickname:'<img src=x onerror=alert(1)>'}})});
  try{await tick();assert.match(document.querySelector('#content').textContent,/已登录 22222 · 未连接/);document.querySelector('[data-page="qq"]').click();await tick();const account=document.querySelector('#qq-account-status');assert.match(account.textContent,/已登录 · QQ 22222/);assert.match(account.textContent,/保存的绑定：QQ 11111/);assert.match(account.textContent,/适配器未连接/);assert.equal(account.querySelector('img'),null);assert.equal(account.querySelector('[data-action="qq-connect"]').disabled,false);assert.equal(calls.filter(c=>c.args.action==='qq-connect').length,1);}finally{dom.window.close();}
});

test('QQ logout refreshes login state and opens a new QR without connecting',async()=>{
  let loggedIn=true;
  const {dom,document,calls}=setup(readyStatus,{'qq-status':async()=>ok({state:loggedIn?'online':'awaiting_login',login:{online:loggedIn,self_id:loggedIn?'22222':''}}),'qq-logout':async()=>{loggedIn=false;return ok({state:'awaiting_login'});},'qq-login-view':async()=>ok({qrcode_data_url:'data:image/png;base64,YQ=='})});
  try{await tick();document.querySelector('[data-page="qq"]').click();await tick();document.querySelector('[data-action="qq-logout"]').click();await tick();assert.equal(document.querySelector('#modal').open,true);assert.ok(document.querySelector('#modal img.qr-image'));assert.match(document.querySelector('#qq-account-status').textContent,/等待扫码/);assert.equal(document.querySelector('[data-action="qq-connect"]').disabled,true);const actions=calls.map(c=>c.args.action);assert.ok(actions.indexOf('qq-login-view')>actions.indexOf('qq-logout'));assert.equal(actions.slice(actions.indexOf('qq-logout')).includes('qq-connect'),false);}finally{dom.window.close();}
});

test('failed QQ logout does not proceed to QR',async()=>{
  const {dom,document,calls}=setup(readyStatus,{'qq-logout':async()=>({ok:false,code:'adapter_stop_failed'})});
  try{await tick();document.querySelector('[data-page="qq"]').click();await tick();document.querySelector('[data-action="qq-logout"]').click();await tick();assert.equal(calls.some(c=>c.args.action==='qq-login-view'),false);assert.match(document.querySelector('#feedback').textContent,/adapter_stop_failed/);}finally{dom.window.close();}
});

test('messages escape hostile text and render media without remote resources',async()=>{
  const injected='<img src="https://attacker.invalid/pixel" onerror="window.compromised=true">';
  const {dom,document}=setup(readyStatus,{'message-list':async()=>ok({items:[item('1','received',{text:injected,sender_id:injected,segments:[{type:'image',id:injected,text:injected,url:'https://attacker.invalid/pixel'}]})],next_cursor:''})});
  try{await tick();document.querySelector('[data-page="messages"]').click();await tick();const records=document.querySelector('#message-results');assert.match(records.textContent,/<img src=/);assert.match(records.textContent,/图片/);assert.equal(records.querySelector('img,iframe,a,video,audio'),null);assert.equal(dom.window.compromised,undefined);}finally{dom.window.close();}
});

test('message status labels keep pending, failed and unknown distinct from success',async()=>{
  const states=['received','accepted','dispatched','succeeded','failed','expired','cancelled','unknown','future'];
  const {dom,document}=setup(readyStatus,{'message-list':async()=>ok({items:states.map((state,i)=>item(String(i),state,{error_code:state==='failed'?'qq_send_failed':''})),next_cursor:''})});
  try{await tick();document.querySelector('[data-page="messages"]').click();await tick();assert.deepEqual([...document.querySelectorAll('.message-card .badge')].map(el=>el.textContent),['已收到','等待发送','发送中','发送成功','发送失败','已过期','已取消','结果未知','状态未知']);assert.equal(document.querySelectorAll('.message-card .badge.ok').length,2);assert.match(document.querySelector('#message-results').textContent,/qq_send_failed/);}finally{dom.window.close();}
});

test('message pagination appends and deduplicates, filter submits exact query and resets cursor',async()=>{
  const payloads=[];
  const {dom,document}=setup(readyStatus,{'message-list':async(payload)=>{payloads.push(payload);return ok(payload.cursor?{items:[item('1'),item('2')],next_cursor:''}:{items:[item('1')],next_cursor:'opaque-next'});}});
  try{await tick();document.querySelector('[data-page="messages"]').click();await tick();document.querySelector('[data-messages="more"]').click();await tick();assert.equal(document.querySelectorAll('.message-card').length,2);assert.equal(payloads[1].cursor,'opaque-next');assert.match(document.querySelector('#message-refresh-state').textContent,/自动刷新已暂停/);const form=document.querySelector('#message-filters');form.elements.direction.value='sent';form.elements.status.value='failed';form.elements.conversation_id.value='private-33333';form.dispatchEvent(new dom.window.Event('submit',{bubbles:true,cancelable:true}));await tick();assert.deepEqual({...payloads[2]},{direction:'sent',status:'failed',conversation_id:'private-33333',limit:50,cursor:''});assert.equal(document.querySelectorAll('.message-card').length,1);}finally{dom.window.close();}
});

test('message read failure is not an empty success and keeps last observed records',async()=>{
  let outcome=0;
  const {dom,document}=setup(readyStatus,{'message-list':async()=>++outcome===1?{ok:false,code:'upstream_unavailable'}:outcome===2?ok({items:[item('old')],next_cursor:''}):{ok:false,code:'upstream_timeout'}});
  try{await tick();document.querySelector('[data-page="messages"]').click();await tick();assert.match(document.querySelector('#message-results').textContent,/upstream_unavailable/);assert.doesNotMatch(document.querySelector('#message-results').textContent,/暂无符合/);document.querySelector('[data-messages="refresh"]').click();await tick();assert.equal(document.querySelectorAll('.message-card').length,1);document.querySelector('[data-messages="refresh"]').click();await tick();assert.match(document.querySelector('#message-results').textContent,/保留上次读取/);assert.match(document.querySelector('#message-results').textContent,/upstream_timeout/);assert.equal(document.querySelectorAll('.message-card').length,1);}finally{dom.window.close();}
});

test('message login rate limit keeps the QQ connection visible and pauses polling',async()=>{
  const account={account_id:'22222',connection:{connected:true}};
  let reads=0;
  const {dom,document,intervals}=setup({...readyStatus,qq_accounts:[account]},{
    'message-list':async()=>++reads===1
      ? {ok:false,code:'RATE_LIMITED',data:{retry_after_seconds:60}}
      : ok({account_id:account.account_id,connected:true,items:[item('recovered')],next_cursor:''})
  });
  try {
    const now=dom.window.Date.now();
    dom.window.Date.now=()=>now;
    await tick();
    document.querySelector('[data-page="messages"]').click();await tick();
    const results=document.querySelector('#message-results');
    assert.match(results.textContent,/当前查询：QQ 22222 · 适配器已连接/);
    assert.match(results.textContent,/工作台请求暂时受限/);
    const poll=intervals.find(timer=>timer.delay===5000).callback;
    poll();await tick();
    assert.equal(reads,1);
    dom.window.Date.now=()=>now+60001;
    poll();await tick();
    assert.equal(reads,2);
    assert.ok(results.querySelector('[data-record-id="recovered"]'));
    assert.doesNotMatch(results.textContent,/暂时受限/);
  } finally {dom.window.close();}
});

test('automatic message refresh preserves filter input, pauses for inspection and older pages',async()=>{
  let reads=0;
  const {dom,document,intervals}=setup(readyStatus,{'message-list':async(payload)=>{reads++;return ok({items:[item(payload.cursor?'older':'new')],next_cursor:'next',account_id:'22222',connected:true});}});
  try{await tick();document.querySelector('[data-page="messages"]').click();await tick();const timer=intervals.find(t=>t.delay===5000);const input=document.querySelector('#message-filters input');input.value='editing';input.focus();timer.callback();await tick();assert.equal(reads,1);input.blur();timer.callback();await tick();assert.equal(reads,2);assert.equal(document.querySelector('#message-filters input'),input);assert.equal(input.value,'editing');document.querySelector('.message-card details').open=true;timer.callback();await tick();assert.equal(reads,2);document.querySelector('.message-card details').open=false;document.querySelector('[data-messages="more"]').click();await tick();assert.equal(reads,3);timer.callback();await tick();assert.equal(reads,3);assert.equal(document.querySelectorAll('.message-card').length,2);assert.match(document.querySelector('#message-results').textContent,/当前查询：QQ 22222/);}finally{dom.window.close();}
});

test('automatic QQ connect requires a real number, attempts once, and retries only explicitly after failure',async()=>{
  let account='';let connects=0;
  const {dom,document,intervals}=setup(readyStatus,{'qq-status':async()=>ok({state:'online',login:{online:true,self_id:account}}),'qq-connect':async()=>{connects++;return {ok:false,code:'adapter_not_ready'};}});
  try{await tick();assert.equal(connects,0);document.querySelector('[data-page="qq"]').click();await tick();account='22222';const timer=intervals.find(t=>t.delay===5000);timer.callback();await tick();assert.equal(connects,1);assert.match(document.querySelector('#qq-account-status').textContent,/自动接入失败：adapter_not_ready/);timer.callback();timer.callback();await tick();assert.equal(connects,1);document.querySelector('[data-action="qq-connect"]').click();await tick();assert.equal(connects,2);assert.match(document.querySelector('[data-action="qq-connect"]').textContent,/重试接入/);}finally{dom.window.close();}
});

test('QR polling observes a login and connects once without requiring the dialog to be closed',async()=>{
  let online=false;let connects=0;let finish;
  const {dom,document,intervals}=setup(readyStatus,{'qq-status':async()=>ok({state:online?'online':'awaiting_login',login:{online,self_id:online?'22222':''}}),'qq-login-view':async()=>ok({qrcode_data_url:'data:image/png;base64,YQ=='}),'qq-connect':()=>{connects++;return new Promise(resolve=>{finish=resolve;});}});
  try{await tick();document.querySelector('[data-page="qq"]').click();await tick();document.querySelector('[data-action="qq-login-view"]').click();await tick();assert.equal(document.querySelector('#modal').open,true);online=true;const timer=intervals.find(t=>t.delay===5000);timer.callback();await tick();assert.equal(connects,1);assert.equal(document.querySelector('#modal').open,false);timer.callback();document.querySelector('#modal-close').click();await tick();assert.equal(connects,1);finish(ok({}));await tick();timer.callback();await tick();assert.equal(connects,1);}finally{dom.window.close();}
});

test('logout blocks stale online snapshots and resumes only after observing the new login transition',async()=>{
  let account='22222';let online=true;let connects=0;
  const {dom,document,intervals}=setup(readyStatus,{'qq-status':async()=>ok({state:online?'online':'awaiting_login',login:{online,self_id:account}}),'qq-connect':async()=>{connects++;return ok({});},'qq-logout':async()=>ok({state:'awaiting_login'}),'qq-login-view':async()=>ok({qrcode_data_url:'data:image/png;base64,YQ=='})});
  try{await tick();assert.equal(connects,1);document.querySelector('[data-page="qq"]').click();await tick();document.querySelector('[data-action="qq-logout"]').click();await tick();const timer=intervals.find(t=>t.delay===5000);timer.callback();await tick();assert.equal(connects,1);assert.match(document.querySelector('#qq-account-status').textContent,/自动接入已暂停/);online=false;timer.callback();await tick();online=true;account='44444';timer.callback();await tick();assert.equal(connects,2);timer.callback();await tick();assert.equal(connects,2);}finally{dom.window.close();}
});

test('reply modes show observed readiness and distinguish AI from fixed reply',async()=>{
  const status={...readyStatus,reply_mode:{mode:'local',label:'默认回复',ready:true,code:'ok'}};
  const {dom,document}=setup(status);
  try{await tick();assert.match(document.querySelector('#content').textContent,/当前回复模式：固定回复/);document.querySelector('[data-page="qq"]').click();await tick();status.reply_mode={mode:'ai',label:'模型已配置，插件未就绪',ready:false,code:'reply_not_ready'};document.querySelector('[data-action="qq-status"]').click();await tick();const account=document.querySelector('#qq-account-status');assert.match(account.textContent,/当前回复模式：AI 回复/);assert.match(account.textContent,/尚未就绪/);assert.match(account.textContent,/reply_not_ready/);}finally{dom.window.close();}
});

test('message cards use canonical conversation types, keep account UUID technical, and flag truncation',async()=>{
  const {dom,document}=setup(readyStatus,{'message-list':async()=>ok({account_id:'22222',connected:true,items:['PRIVATE','GROUP','CHANNEL'].map((type,i)=>item(String(i),'received',{account_id:'core-account-uuid',conversation:{type,id:'conversation-'+i},truncated:i===1})),next_cursor:''})});
  try{await tick();document.querySelector('[data-page="messages"]').click();await tick();const routes=[...document.querySelectorAll('.message-route')].map(el=>el.textContent);assert.match(routes[0],/私聊/);assert.match(routes[1],/群聊/);assert.match(routes[2],/频道/);assert.ok(routes.every(route=>!route.includes('core-account-uuid')));assert.match(document.querySelectorAll('.message-card')[1].textContent,/内容已截断/);assert.match(document.querySelector('.message-ids').textContent,/账号资源core-account-uuid/);assert.match(document.querySelector('#message-results').textContent,/当前查询：QQ 22222/);}finally{dom.window.close();}
});

test('already ready account is observed once and later plugin changes do not cause automatic reconnect',async()=>{
  const status={...readyStatus,qq_connection:{connected:true,account_id:'22222',code:'ok'},reply_mode:{mode:'local',ready:true}};
  const {dom,document,calls,intervals}=setup(status,{'qq-status':async()=>ok({state:'online',login:{online:true,self_id:'22222'}})});
  try{await tick();assert.equal(calls.filter(c=>c.args.action==='qq-connect').length,0);document.querySelector('[data-page="qq"]').click();await tick();status.reply_mode.ready=false;intervals.find(t=>t.delay===5000).callback();await tick();assert.equal(calls.filter(c=>c.args.action==='qq-connect').length,0);}finally{dom.window.close();}
});

test('a scanned QQ cannot overwrite its external adapter automatically',async()=>{
  const account={account_id:'22222',managed_native:false,enabled:true,connection:{connected:true}};
  const {dom,document,calls}=setup({...readyStatus,qq_accounts:[account]},{
    'qq-status':async()=>ok({state:'online',login:{online:true,self_id:'22222'}})});
  try {
    await tick();
    document.querySelector('[data-page="qq"]').click();await tick();
    assert.equal(calls.filter(c=>c.args.action==='qq-connect').length,0);
    assert.match(document.querySelector('#qq-accounts-list').textContent,/外部 OneBot/);
  } finally {dom.window.close();}
});

test('switching account resets earlier rows and cursor, and groups equal IDs by source type',async()=>{
  const accounts=['12345','67890'].map(account_id=>({account_id,connection:{connected:true}}));
  const requests=[];
  const {dom,document}=setup({...readyStatus,qq_accounts:accounts},{
    'message-list':async(payload)=>{
      requests.push(payload);
      return ok({account_id:payload.account_id,next_cursor:'opaque-'+payload.account_id,items:
        payload.account_id==='12345'?[item('first-only')]:
          ['PRIVATE','GROUP'].map(type=>item(type,'received',{conversation:{type,id:'99999'}}))});
    }});
  try {
    await tick();
    document.querySelector('[data-page="messages"]').click();await tick();
    assert.ok(document.querySelector('[data-record-id="first-only"]'));
    const select=document.querySelector('#message-account');
    select.value='67890';
    select.dispatchEvent(new dom.window.Event('change',{bubbles:true}));await tick();
    assert.equal(document.querySelector('[data-record-id="first-only"]'),null);
    assert.match(document.querySelector('#message-results').textContent,/当前查询：QQ 67890/);
    assert.deepEqual([...document.querySelectorAll('.message-source h3')].map(x=>x.textContent),
                     ['私聊 · QQ 99999','群聊 · 群号 99999']);
    assert.equal(requests[1].account_id,'67890');
    assert.equal(requests[1].cursor,'');
  } finally {dom.window.close();}
});

test('canonical uppercase message segments render text once and translate media types',async()=>{
  const {dom,document}=setup(readyStatus,{'message-list':async()=>ok({items:[item('canonical','received',{text:'canonical body',segments:[{type:'TEXT',text:'canonical body'},{type:'IMAGE',id:'image-ref'},{type:'MENTION',id:'123'},{type:'REPLY',id:'reply-ref'}]}),item('fallback','received',{text:'',segments:[{type:'TEXT',text:'upper '},{type:'text',text:'lower'},{type:'image',id:'legacy'}]})],next_cursor:''})});
  try{await tick();document.querySelector('[data-page="messages"]').click();await tick();const cards=document.querySelectorAll('.message-card');assert.equal(cards[0].querySelector('.message-text').textContent,'canonical body');assert.equal(cards[0].textContent.split('canonical body').length-1,1);assert.equal(cards[0].querySelector('.message-media').textContent,'[图片] [提及] [回复引用]');assert.equal(cards[1].querySelector('.message-text').textContent,'upper lower');assert.equal(cards[1].querySelector('.message-media').textContent,'[图片]');assert.equal(document.querySelector('#message-results img'),null);}finally{dom.window.close();}
});

test('targeted native switch does not bind a different scanned number',async()=>{
  let account=null;
  const status={...readyStatus,qq_accounts:[
    {account_id:'54321',managed_native:true,enabled:false,connection:{connected:false}}]};
  const {dom,document,calls,intervals}=setup(status,{
    'qq-status':async()=>ok({state:account?'online':'awaiting_login',login:{online:!!account,self_id:account}}),
    'qq-logout':async()=>ok({state:'awaiting_login'}),
    'qq-login-view':async()=>ok({qrcode_data_url:'data:image/png;base64,YQ=='})});
  try {
    await tick();
    document.querySelector('[data-page="qq"]').click();await tick();
    document.querySelector('[data-account="54321"][data-action="qq-logout"]').click();await tick();
    assert.match(document.querySelector('#modal').textContent,/请用 QQ 54321/);
    account='12345';
    intervals.find(t=>t.delay===5000).callback();await tick();
    assert.equal(document.querySelector('#modal').open,false);
    assert.match(document.querySelector('#qq-account-status').textContent,/本次选择了 QQ 54321/);
    assert.equal(calls.filter(c=>c.args.action==='qq-connect').length,0);
  } finally {dom.window.close();}
});

test('adapter switch keeps the selected QQ and requests a new external token for native accounts',async()=>{
  const account='54321';
  const status={...readyStatus,qq_accounts:[
    {account_id:account,managed_native:true,ws_url:'ws://localhost:9000',connection:{connected:false}},
    {account_id:'23456',managed_native:false,ws_url:'ws://localhost:9001',connection:{connected:false}}]};
  const {dom,document,calls}=setup(status);
  try {
    await tick();document.querySelector('[data-page="qq"]').click();await tick();
    assert.doesNotMatch(document.querySelector('.account-row').textContent,/NapCat|OneBot/);
    document.querySelector('[data-switch-adapter="23456"]').click();
    assert.equal(document.querySelector('#switch-external').elements.ws_url.value,'ws://localhost:9001');
    assert.equal(document.querySelector('#switch-external').elements.token.required,false);
    document.querySelector('#modal-close').click();await tick();
    document.querySelector('[data-switch-adapter="54321"]').click();
    const form=document.querySelector('#switch-external');
    assert.equal(form.elements.token.required,true);
    assert.equal(form.elements.ws_url.value,'');
    form.elements.ws_url.value='ws://localhost:9010';
    form.elements.token.value='test-token';
    form.requestSubmit();await tick();
    const saved=calls.find(c=>c.args.action==='qq-save-adapter');
    assert.equal(saved.args.payload.account_id,account);
    assert.equal(saved.args.payload.ws_url,'ws://localhost:9010');
    assert.equal(form.elements.token.value,'');
    assert.equal(document.querySelector('#modal').open,false);
  } finally {dom.window.close();}
});

test('switch to native uses explicitly selected online QQ',async()=>{
  const status={...readyStatus,qq_accounts:[{account_id:'54321',managed_native:false}]};
  const {dom,document,calls}=setup(status,{'qq-status':async()=>ok({login:{online:true,self_id:'54321'}})});
  try {
    await tick();document.querySelector('[data-page="qq"]').click();await tick();
    document.querySelector('[data-switch-adapter="54321"]').click();
    document.querySelector('#choose-native').click();await tick();
    const connects=calls.filter(c=>c.args.action==='qq-connect');
    assert.equal(connects.length,1);
    assert.deepEqual({...connects[0].args.payload},{native:true,account_id:'54321',automatic:false});
  } finally {dom.window.close();}
});

test('persona page edits a draft then applies its current revision to the selected QQ',async()=>{
  const account='54321';
  const status={...readyStatus,qq_accounts:[{account_id:account,resource_id:'account-fixture'}]};
  const fields={name:'原人设',description:'',personality:'',scenario:'',examples:''};
  const first={id:'default',revision:1,fields,ignored_fields:[]};
  const {dom,document,calls}=setup(status,{
    'persona-list':async()=>ok({active_id:'default',active_revision:1,items:[first]}),
    'persona-save':async payload=>ok({active_id:'default',active_revision:1,items:[
      {...first,revision:2,fields:payload.fields}]}),
    'persona-select':async()=>ok({active_id:'default',active_revision:2,items:[
      {...first,revision:2,fields:{...fields,name:'新人设'}}]})});
  try {
    await tick();document.querySelector('[data-page="personas"]').click();await tick();
    let form=document.querySelector('#persona-form');
    form.elements.name.value='新人设';
    document.querySelector('#persona-apply').click();await tick();
    assert.equal(calls.filter(row=>row.args.action==='persona-select').length,0);
    form.requestSubmit();await tick();
    document.querySelector('#persona-apply').click();await tick();
    const save=calls.find(row=>row.args.action==='persona-save').args.payload;
    const select=calls.find(row=>row.args.action==='persona-select').args.payload;
    assert.equal(save.account_id,account);
    assert.equal(save.fields.name,'新人设');
    assert.equal(select.account_id,account);
    assert.equal(select.revision,2);
  } finally {dom.window.close();}
});
