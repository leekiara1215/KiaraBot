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
  const dom=new JSDOM(html,{runScripts:'outside-only',url:'http://tauri.localhost'});
  const calls=[];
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
  return {dom,calls,document:dom.window.document};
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

test('model key is cleared and no paid test is submitted when saving',async()=>{
  const {dom,document,calls}=setup();
  try{await tick();document.querySelector('[data-page="models"]').click();await tick();const form=document.querySelector('#model-form');form.elements.name.value='test';form.elements.base_url.value='https://example.com/v1';form.elements.model.value='test-model';form.elements.api_key.value='private-model-key';form.dispatchEvent(new dom.window.Event('submit',{cancelable:true,bubbles:true}));assert.equal(form.elements.api_key.value,'');await tick();const writes=calls.filter(call=>call.command==='product_action'&&call.args.action==='model-config');assert.equal(writes.length,1);assert.equal(writes[0].args.payload.api_key,'private-model-key');assert.ok(!document.body.textContent.includes('private-model-key'));}finally{dom.window.close();}
});


test('doctor renders actual backend check identifiers and failed results',async()=>{
  const {dom,document}=setup(undefined,{doctor:async()=>({ok:true,code:'ok',data:{checks:[{check:'resources.present',ok:false,detail:'A bundled component is missing'}],blocked:false}})});
  try{await tick();document.querySelector('[data-action="doctor"]').click();await tick();assert.match(document.querySelector('#content').textContent,/resources.present/);assert.match(document.querySelector('#content').textContent,/A bundled component is missing/);assert.ok(document.querySelector('.list-row .badge.bad'));}finally{dom.window.close();}
});

test('failed stop prevents a backup mutation',async()=>{
  const {dom,document,calls}=setup(undefined,{stop:async()=>({ok:false,code:'stop_incomplete',data:{}})});
  try{await tick();document.querySelector('[data-page="backup"]').click();await tick();document.querySelector('[data-action="backup"]').click();document.querySelector('#confirm-backup').click();await tick();assert.ok(!calls.some(call=>call.args.action==='backup'));assert.match(document.querySelector('#feedback').textContent,/stop_incomplete/);}finally{dom.window.close();}
});
