'use strict';

const $ = (selector) => document.querySelector(selector);
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const names = {overview:'总览',qq:'QQ 接入',messages:'消息记录',personas:'人设',plugins:'插件',models:'模型服务',diagnostics:'诊断与日志',backup:'备份与设置'};
const actionNames = {status:'读取状态',install:'安装本机运行环境',start:'启动服务',stop:'停止服务',doctor:'运行环境检查',diagnostics:'导出诊断报告',backup:'创建备份',restore:'恢复备份','trust-ca':'信任本机证书','plugin-import':'安装插件','plugin-enable':'启动插件','plugin-disable':'停止插件','plugin-uninstall':'卸载插件','plugin-config':'保存插件配置','model-config':'保存模型配置','qq-detect':'检测 QQ 组件','qq-install':'下载并准备 QQ 组件','qq-start':'启动 QQ 登录','qq-stop':'停止 QQ 组件','qq-logout':'退出 QQ 并重新准备扫码','message-list':'读取消息记录','persona-list':'读取人设','persona-import':'导入人设','persona-save':'保存草稿','persona-select':'应用人设','qq-connect':'连接 QQ 账号','qq-save-adapter':'保存适配器配置','qq-start-adapter':'连接账号适配器','qq-stop-adapter':'断开账号适配器','qq-status':'检查 QQ 状态','qq-login-view':'读取登录二维码','admin-password':'读取初始管理员密码','plugin-list':'读取插件状态'};
actionNames['model-switch']='切换回复模型';
const builtinMeta = {'local-reply':{name:'固定回复',icon:'↩',description:'验证消息收发闭环，收到文本后发送确认回复。'},'ai-reply':{name:'AI 回复',icon:'✦',description:'通过模型网关回复消息，模型服务和密钥可稍后配置。'},reminder:{name:'定时提醒',icon:'◷',description:'通过任务调度服务创建提醒，并在到期时发送消息。'}};
const emptyMessageState = () => ({items:[],nextCursor:'',loaded:false,loading:false,error:null,older:false,filters:{direction:'all',status:'',conversation_id:''},updatedAt:null,retryAt:0});
const model = {page:'overview',info:null,status:null,qq:null,plugins:null,busy:false,busyAt:0,doctor:null,latestPath:null,messageAccount:null,messages:emptyMessageState()};
const personaState={account:'', selected:'', data:null, draft:null, loading:false};
const personaFields=[
  ['name','角色名',100],['description','角色设定',800],['personality','说话风格',500],
  ['scenario','场景',300],['examples','示例对话',400]
];
const modelPresets = [
  {
    id: 'openai', label: 'OpenAI', baseUrl: 'https://api.openai.com/v1',
  },
  {
    id: 'deepseek', label: 'DeepSeek', baseUrl: 'https://api.deepseek.com',
  },
  {
    id: 'gemini', label: 'Google Gemini', baseUrl: 'https://generativelanguage.googleapis.com/v1beta/openai',
  },
  {
    id: 'qwen', label: '阿里云百炼（北京）', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
  },
];
const qqAuto={attemptedAccount:null,pending:false,suspended:false,pauseReason:'自动接入已暂停，等待退出完成及新的登录状态。',logoutPending:false,awaitingReset:false,blockedAccount:null,expectedAccount:null,error:null};
let pendingProduct=Promise.resolve();
const invokeNative = (command,args={}) => {
  if (!window.__TAURI__?.core?.invoke) return Promise.reject(new Error('桌面连接不可用，请从 KiaraBot 应用打开此界面。'));
  if(command==='product_action') {
    const run=()=>window.__TAURI__.core.invoke(command,args);
    const result=pendingProduct.then(run,run);
    pendingProduct=result.catch(()=>{});
    return result;
  }
  return window.__TAURI__.core.invoke(command,args);
};
const button = (text,action,cls='',extra='') => `<button class="button ${cls}" data-action="${action}" ${extra}>${text}</button>`;
const badge = (text,tone='') => `<span class="badge ${tone}">${esc(text)}</span>`;
const heading = (title,subtitle,eyebrow,actions='') => `<div class="page-heading"><div><p class="eyebrow">${eyebrow}</p><h1>${title}</h1><p class="subtitle">${subtitle}</p></div><div class="actions">${actions}</div></div>`;
const dataList = (value) => `<details class="details"><summary>查看详细结果</summary><pre>${esc(JSON.stringify(value,null,2))}</pre></details>`;
const phaseNames = {not_installed:'尚未安装',preparing:'准备中',resources_verified:'资源已检查',secrets_ready:'密钥已准备',cluster_ready:'数据库已准备',databases_ready:'数据结构已初始化',identity_ready:'身份已初始化',published:'配置已发布',complete:'安装完成',blocked:'安装受阻',unknown_outcome:'需要检查上次操作'};
const qqNames = {not_installed:'尚未准备',stopped:'已停止',starting:'正在启动',awaiting_login:'等待扫码',online:'已登录',failed:'需要处理'};

function qqAccounts() {
  const status=model.status;
  return status?.qq_accounts ?? (status?.qq?.account_id?[{...status.qq,connection:status.qq_connection}]:[]);
}
function messageAccount() {
  const accounts=qqAccounts();
  if(accounts.some(row=>row.account_id===model.messageAccount))return model.messageAccount;
  const preferred=model.status?.qq?.account_id;
  return accounts.find(row=>row.account_id===preferred)?.account_id ?? accounts[0]?.account_id ?? null;
}

function feedback(message,code='',error=false) {
  const element=$('#feedback');
  element.className='feedback'+(error?' error':'');
  element.innerHTML=`<button aria-label="关闭提示">×</button><strong>${esc(message)}</strong>${code?`<small>${esc(code)}</small>`:''}`;
  element.hidden=false;
  element.querySelector('button').onclick=()=>{element.hidden=true;};
}
function setBusy(action) {
  model.busy=Boolean(action); model.busyAt=Date.now();
  $('#busy').hidden=!action;
  $('#busy-title').textContent=actionNames[action]||action||'';
  document.querySelectorAll('[data-action], [data-open], [data-pick], #refresh, #open-panel').forEach((element)=>{element.disabled=Boolean(action);});
  const modelFormFields = $('#model-form-fields');
  if (modelFormFields) modelFormFields.disabled = model.busy;
  const connect=$('[data-action="qq-connect"]');
  if(connect)connect.disabled=Boolean(action)||model.qq?.login?.online!==true||!model.qq?.login?.self_id;
}
async function act(action,payload={},options={}) {
  if(model.busy) return null;
  setBusy(action);
  let result;
  try {
    result=await invokeNative('product_action',{action,payload});
    if(!result.ok) {
      feedback(result.message||'操作未完成，请检查状态与诊断。',result.code,true);
      return result;
    }
    if(!options.quiet) feedback(`${actionNames[action]||'操作'}完成`,result.code);
    return result;
  } catch(error) {
    feedback('无法完成操作',String(error?.message||error),true);
    return null;
  } finally {
    setBusy(null);
    if(!options.noRefresh&&!['status','qq-status','qq-detect','doctor','plugin-list','admin-password','qq-login-view'].includes(action)) await refresh(true);
  }
}
async function refresh(render=true) {
  if(model.busy||model.refreshing||model.messages.loading)return;
  model.refreshing=true;
  let observedQQ=false;
  try {
    model.info=await invokeNative('shell_info');
    if(model.info.operation) return;
    const result=await invokeNative('product_action',{action:'status',payload:{}});
    if(result.ok) {
      const previousMessageAccount=messageAccount();
      model.status=result.data;
      if(previousMessageAccount!==messageAccount())model.messages=emptyMessageState();
      $('#live-state').textContent=model.status.running?'服务运行中':model.status.installed?'服务已停止':'待首次安装';
      $('#updated-at').textContent=`最后检查 ${new Date().toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',second:'2-digit'})}`;
    } else {
      model.status=null;
      $('#live-state').textContent='状态不可用';
      feedback(result.message||'无法读取安装状态',result.code,true);
    }
    $('#version').textContent=`v${model.info.version}`;
    if(model.status?.installed){await readQQStatus();observedQQ=true;}
    if(!render&&model.page==='qq'){updateQQAccount();updateQQAccounts();}
    if(!render&&model.page==='messages'){updateMessageAccountOptions();updateMessageAccountStatus();}
    if(render||(model.page==='overview'&&model.status?.installed&&!document.activeElement?.matches('input,textarea,select')))renderPage();
  }catch(error){feedback('无法连接桌面运行环境',String(error?.message||error),true);renderPage();}
  finally{model.refreshing=false;if(observedQQ)maybeAutoConnect();}
}
function serviceCard(key,label,description) {
  const state=model.status?.services?.[key]||{};
  const ready=state.probe_ready===true||state.ready===true;
  const text=ready?'就绪':state.running?'启动中':model.status?'已停止':'未知';
  return `<article class="service"><div class="service-top"><h3>${label}</h3>${badge(text,ready?'ok':state.running?'warn':'')}</div><p>${description}</p></article>`;
}
function renderOverview() {
  const status=model.status;
  const running=status?.running===true;
  const installed=status?.installed===true;
  const activePlugins=(status?.plugins||[]).filter((item)=>!item.uninstalled);
  const services=Object.values(status?.services||{});
  const ready=services.filter((item)=>item.probe_ready||item.ready).length;
  let html=heading('让你的机器人，开始工作。','在这里连接账号、管理插件，照看每一次运行。','YOUR LOCAL WORKSPACE');
  html+=`<section class="hero"><div><p class="eyebrow">${running?'READY WHEN YOU ARE':installed?'YOUR WORKSPACE IS READY':'WELCOME TO KIARABOT'}</p><h2>${running?'一切就绪，保持连接。':installed?'工作台已准备，随时启动。':'从一个属于你的机器人开始。'}</h2><p>${running?'本机服务正在运行。接入 QQ 后，插件就可以处理收到的消息。':installed?'配置和数据保存在本机。启动服务后，即可管理账号与插件。':'内置运行环境，无需准备开发工具。几步完成设置，再接入你的 QQ 账号。'}</p><div class="actions">${installed?button(running?'停止服务':'启动服务',running?'stop':'start',running?'':'primary'):'<button class="button primary" data-scroll="setup">开始设置 <span>→</span></button>'}${installed?'<button class="button" data-open="panel">打开业务面板 ↗</button>':'<span class="muted">macOS · Apple Silicon</span>'}</div></div><div class="hero-art" aria-hidden="true"><div class="orbit-core">✦</div><span class="orbit-dot"></span></div></section>`;
  if(!installed) {
    html+=`<section class="card" id="setup"><div class="card-title"><div><h2>首次设置</h2><p class="subtitle">创建本机管理员，并准备独立的数据库与服务环境。</p></div>${badge(phaseNames[status?.phase]||'等待设置',status?.phase==='blocked'?'warn':'')}</div><form id="install-form"><div class="two-column"><label class="field">管理员账号<input value="administrator" readonly autocomplete="username"><small>此账号用于登录本机业务面板。</small></label><label class="field">管理员密码<input id="install-password" type="password" minlength="8" maxlength="128" placeholder="至少 8 个字符，留空则自动生成" autocomplete="new-password"><small>密码仅保存在本机私有环境，不上传。</small></label></div>${status?.phase==='blocked'||status?.phase==='unknown_outcome'?'<label class="inline-checkbox"><input type="checkbox" id="retry-blocked">我已查看诊断，允许重新核对并继续未完成的安装步骤。</label>':''}<div class="actions"><button class="button primary" type="submit" data-action-submit>安装本机环境</button>${button('先检查环境','doctor')}</div></form></section>`;
  }
  html+=`<div class="stats"><article class="stat"><span class="stat-icon">◈</span><div><p class="stat-label">服务状态</p><p class="stat-value">${status?`${ready} / ${services.length||5} 就绪`:'尚未确认'}</p></div></article><article class="stat"><span class="stat-icon">⌁</span><div><p class="stat-label">QQ 账号</p><p class="stat-value">${esc(status?.qq_accounts?.some(row=>row.connection?.connected)?`${status.qq_accounts.filter(row=>row.connection?.connected).length} 个已连接`:status?.qq_connection?.connected?`已连接 ${status.qq_connection.account_id||'账号待确认'}`:model.qq?.login?.online?`已登录 ${model.qq.login.self_id||'账号待确认'} · 未连接`:'未连接')}</p></div></article><article class="stat"><span class="stat-icon">◇</span><div><p class="stat-label">已安装插件</p><p class="stat-value">${status?`${activePlugins.length} 个插件`:'尚未确认'}</p></div></article></div>`;
  if(installed)html+=renderReplyMode();
  html+=`<div class="section-heading"><h2>服务组件</h2><span>状态来自本机健康检查</span></div><section class="services">${serviceCard('identity','身份服务','会话、凭据与访问授权')}${serviceCard('runtime','运行时','消息处理与插件调度')}${serviceCard('scheduler','任务调度','定时任务与可靠触发')}${serviceCard('model','模型网关','统一模型调用与用量')}${serviceCard('control','控制服务','管理界面与业务接口')}<article class="service"><div class="service-top"><h3>插件宿主</h3>${badge(status?.host?.running?'已启动':activePlugins.length?'等待启动':'按需启动',status?.host?.running?'ok':'')}</div><p>独立进程管理插件生命周期</p></article></section>`;
  html+=`<div class="section-heading"><h2>接下来，你可以</h2><span>按需启用，随时调整</span></div><div class="steps"><article class="step"><span class="step-number">1</span><div><h3>接入 QQ 账号</h3><p>准备连接组件，完成扫码登录。</p><button class="button ghost" data-page="qq">前往接入 →</button></div></article><article class="step"><span class="step-number">2</span><div><h3>检查回复模式</h3><p>登录后默认启用固定回复，配置 AI 后由 AI 接管。</p><button class="button ghost" data-page="plugins">浏览插件 →</button></div></article><article class="step"><span class="step-number">3</span><div><h3>连接模型服务</h3><p>填写模型配置，启用 AI 回复。</p><button class="button ghost" data-page="models">配置模型 →</button></div></article></div>`;
  return html;
}
async function readQQStatus() {
  try {
    const result=await invokeNative('product_action',{action:'qq-status',payload:{}});
    model.qq=result.ok?result.data:{state:'unknown',code:result.code,message:result.message};
  } catch {model.qq={state:'unknown',code:'qq_status_unavailable'};}
  const login=model.qq?.login;
  const offline=login?.online===false||['awaiting_login','stopped','not_installed'].includes(model.qq?.state);
  if(offline){qqAuto.attemptedAccount=null;qqAuto.error=null;}
  if(qqAuto.awaitingReset&&!qqAuto.logoutPending&&(offline||(login?.online===true&&login.self_id&&String(login.self_id)!==qqAuto.blockedAccount))){qqAuto.suspended=false;qqAuto.awaitingReset=false;}
  if(!qqAuto.suspended&&qqAuto.expectedAccount&&login?.online&&login.self_id&&
     login.self_id!==qqAuto.expectedAccount&&$('#modal').open&&$('#modal').dataset.kind==='qq-login'){
    $('#modal').close();
    $('#modal-body').replaceChildren();
  }
}
function maybeAutoConnect() {
  const account=String(model.qq?.login?.self_id||'');
  if(model.qq?.login?.online!==true||!/^\d+$/.test(account)||!model.status?.running||model.busy||qqAuto.pending||qqAuto.suspended||qqAuto.attemptedAccount===account)return;
  if(qqAuto.expectedAccount&&qqAuto.expectedAccount!==account)return;
  const saved=qqAccounts().find(row=>row.account_id===account);
  if(model.status.qq_accounts&&saved&&(!saved.managed_native||saved.auto_connect===false))return;
  const connection=saved?.connection||model.status.qq_connection;
  if(connection?.connected===true&&String(connection.account_id)===account&&model.status.reply_mode?.ready===true){qqAuto.attemptedAccount=account;return;}
  connectLoggedInQQ();
}
async function connectLoggedInQQ(manual=false) {
  if(model.busy||qqAuto.pending)return;
  const account=String(model.qq?.login?.self_id||'');
  if(model.qq?.login?.online!==true||!/^\d+$/.test(account))return;
  if(qqAuto.expectedAccount&&qqAuto.expectedAccount!==account)return;
  if(manual){qqAuto.suspended=false;qqAuto.awaitingReset=false;}
  qqAuto.attemptedAccount=account;qqAuto.pending=true;qqAuto.error=null;
  if($('#modal').open&&$('#modal').dataset.kind==='qq-login'){$('#modal').close();$('#modal-body').replaceChildren();}
  updateQQAccount();
  try {
    const result=await act('qq-connect',{native:true,account_id:account,automatic:!manual}, {quiet:true});
    if(result?.ok){qqAuto.expectedAccount=null;feedback('QQ 已接入，回复模式以当前状态为准。',result.code);}
    else qqAuto.error=result?.code||'qq_connect_failed';
  } finally {qqAuto.pending=false;updateQQAccount();}
}
function renderReplyMode() {
  const mode=model.status?.reply_mode;
  const label=({local:'固定回复',ai:'AI 回复',none:'未配置回复'})[mode?.mode]||'回复模式待确认';
  return `<div class="note ${mode?.ready===true?'':'warn'}"><strong>当前回复模式：${esc(label)}</strong> ${badge(mode?.ready===true?'已就绪':'尚未就绪',mode?.ready===true?'ok':'warn')}${mode?.label?`<p>${esc(mode.label)}</p>`:''}${mode?.code&&mode.code!=='ok'?`<p>${esc(mode.code)}</p>`:''}<p>登录后自动接入；未配置 AI 时使用固定回复验证收发，配置 AI 后由 AI 接管。</p></div>`;
}
function renderQQAccount() {
  const qq=model.qq;
  const login=qq?.login;
  const loggedIn=login?.online===true;
  const account=loggedIn?login.self_id:'';
  const saved=qqAccounts().find(row=>row.account_id===account);
  const external=Boolean(model.status?.qq_accounts&&saved&&!saved.managed_native);
  const paused=saved?.auto_connect===false;
  const unexpected=Boolean(loggedIn&&qqAuto.expectedAccount&&qqAuto.expectedAccount!==account);
  const connection=model.status?.qq_accounts
    ? qqAccounts().find(row=>row.account_id===account&&row.managed_native)?.connection
    : model.status?.qq_connection;
  const connected=connection?.connected===true;
  const mismatch=loggedIn&&connected&&account&&connection.account_id&&String(account)!==String(connection.account_id);
  return `<div class="card-title"><h2>当前账号与连接</h2>${badge(connected?'适配器已连接':'适配器未连接',connected?'ok':'warn')}</div>
    <div class="account-summary"><div><span class="stat-label">本机 QQ 登录</span><strong>${esc(loggedIn?`已登录 · QQ ${account||'号码待确认'}`:qqNames[qq?.state]||'登录状态未知')}</strong>${loggedIn&&login.nickname?`<span>${esc(login.nickname)}</span>`:''}</div><div><span class="stat-label">本机登录的适配器</span><strong>${esc(connected?`QQ ${connection.account_id||'号码待确认'}`:'尚未连接')}</strong><span>${esc(connection?.code||'等待连接检查')}</span></div></div>
    ${!model.status?.qq_accounts&&model.status?.qq?.account_id?`<p class="subtitle">保存的绑定：QQ ${esc(model.status.qq.account_id)}（保存配置不代表当前已连接）</p>`:''}
    <div class="note ${!connected||mismatch?'warn':''}">${unexpected?`本次选择了 QQ ${esc(qqAuto.expectedAccount)}。请在账号列表启动对应账号的扫码切换。`:qqAuto.suspended?esc(qqAuto.pauseReason):qqAuto.pending?'已检测到登录，正在接入并准备回复插件…':qqAuto.error?`自动接入失败：${esc(qqAuto.error)}。请检查服务后点击“重试接入”。`:external?'此账号已配置外部 OneBot。改用内置 NapCat 会替换此账号的适配器。':paused?'此账号的适配器已断开，可手动重新接入。':mismatch?'已检测到不同 QQ，正在切换接入账号。':connected?'适配器已就绪。可从另一个 QQ 发送消息，检查当前回复模式与消息记录。':loggedIn?(model.status?.running?'已检测到登录，工作台将自动接入。':'启动本机服务后，工作台将自动接入当前 QQ。'):'先启动登录并扫码；取得 QQ 号码后将自动接通收发。'}</div>
    ${renderReplyMode()}
    <ol class="login-steps"><li>${loggedIn?'已完成':'待完成'} · 扫码登录</li><li>${connected?'已完成':'待完成'} · 自动接入</li><li>发送消息验证当前回复模式</li></ol>
    <div class="actions">${button('启动登录','qq-start')}${button('显示二维码','qq-login-view')}${button(external?'改用内置 NapCat':qqAuto.error?'重试接入':'重新接入','qq-connect','primary',loggedIn&&account&&!unexpected?'':'disabled')}${button('退出并切换 QQ','qq-logout','danger')}</div>
    <p class="subtitle">切换账号会断开适配器，退出本机私有 QQ 会话并重新显示二维码。账号文件保留；新的扫码登录成功后会自动接入。</p>
    ${qq?.code?`<div class="note warn">${esc(qq.code)}${qq.message?`<br>${esc(qq.message)}`:''}</div>`:''}`;
}
function updateQQAccount() {
  const element=$('#qq-account-status');
  if(!element)return;
  const next=renderQQAccount();
  if(element.dataset.rendered!==next){element.innerHTML=next;element.dataset.rendered=next;}
  if(model.busy)element.querySelectorAll('button').forEach(button=>{button.disabled=true;});
}
function renderQQ() {
  const content=renderQQComponent();
  return content.replace('<div class="two-column">',`<section class="card"><div class="card-title"><h2>QQ 账号</h2>
    <button class="button compact" id="qq-switch-model" ${model.busy?'disabled':''}>切换回复模型</button>
    </div><div id="qq-accounts-list">${renderQQAccounts()}</div></section><section class="card" id="qq-account-status" aria-live="polite">${renderQQAccount()}</section><div class="two-column">`);
}

async function showQQModelChoice() {
  showModal('切换回复模型',`
    <p class="dialog-note">本机 QQ 账号共用此模型。</p>
    <p id="qq-model-status" aria-live="polite">正在读取已保存的配置…</p>
    <form id="qq-model-form" hidden>
      <label class="field" id="qq-model-select-field" hidden>可用模型<select id="qq-model-select"></select></label>
      <label class="field">模型 ID<input id="qq-model-id" required maxlength="128" autocomplete="off"></label>
      <button class="button primary" type="submit" disabled>应用模型</button>
    </form>
    <button class="button" id="qq-open-model-services">前往模型服务</button>`);
  const dialog=$('#modal');
  const form=$('#qq-model-form');
  const status=$('#qq-model-status');
  const input=$('#qq-model-id');
  const select=$('#qq-model-select');
  const submit=form.querySelector('button[type=submit]');
  const stillOpen=()=>dialog.open&&form.isConnected;
  $('#qq-open-model-services').onclick=()=>{
    hideModal();
    navigate('models');
  };
  let configuration;
  try {
    const saved=await invokeNative('product_action',{action:'model-status',payload:{}});
    if(!saved.ok)throw new Error(saved.code);
    configuration=saved.data.configuration;
  } catch {
    if(stillOpen())status.textContent='读取模型配置失败，请稍后再试。';
    return;
  }
  if(!stillOpen())return;
  if(!configuration?.secret_configured){
    status.textContent='请先在模型服务保存模型和 API Key。';
    return;
  }
  input.value=configuration.model;
  form.hidden=false;
  status.textContent=`当前模型 ${configuration.model}。正在读取可用模型…`;
  const updateSubmit=()=>{submit.disabled=!input.value.trim()||input.value.trim()===configuration.model||Boolean(model.busy);};
  input.oninput=()=>{
    select.value=input.value.trim();
    updateSubmit();
  };
  select.onchange=()=>{
    input.value=select.value;
    updateSubmit();
  };
  form.onsubmit=async(event)=>{
    event.preventDefault();
    if(submit.disabled||model.busy)return;
    submit.disabled=true;
    const result=await act('model-switch',{model:input.value.trim(),expected_version:configuration.version});
    if(!stillOpen())return;
    if(result?.ok)hideModal();
    else updateSubmit();
  };
  try {
    const result=await invokeNative('product_action',{action:'model-catalog',payload:{base_url:configuration.endpoint}});
    if(!stillOpen())return;
    const ids=result.ok?result.data.model_ids:[];
    if(!ids.length)throw new Error('model_catalog_unavailable');
    select.replaceChildren(...[...new Set([configuration.model,...ids])].map((id)=>new Option(id,id)));
    select.value=input.value.trim();
    $('#qq-model-select-field').hidden=false;
    status.textContent=`当前模型 ${configuration.model}`;
  } catch {
    if(stillOpen())status.textContent=`当前模型 ${configuration.model}。可用模型加载失败，可以填写模型 ID。`;
  }
}
function renderQQAccounts() {
  const accounts=qqAccounts();
  if(!accounts.length)return '<p class="subtitle">尚无账号。扫描本机登录二维码，或添加已有 OneBot 服务。</p>';
  return accounts.map(row=>{
    const connected=row.connection?.connected===true;
    const status=connected?'已连接':row.enabled?'连接未就绪':row.resource_id?'已断开':'已保存';
    const account=esc(row.account_id);
    const canConnect=model.status?.running&&(!row.managed_native||(model.qq?.login?.online&&String(model.qq.login.self_id)===row.account_id));
    const detail=[row.managed_native?'':'外部 OneBot V11',row.enabled&&!connected?row.connection?.code:''].filter(Boolean).join(' · ');
    return `<article class="account-row"><div><strong>QQ ${account}</strong> ${badge(status,connected?'ok':'warn')}${detail?`<p class="subtitle">${esc(detail)}</p>`:''}</div><div class="actions">
      <button class="button compact" data-history-account="${account}">消息记录</button>
      <button class="button compact" data-switch-adapter="${account}">切换适配器</button>
      ${connected?`<button class="button compact" data-action="qq-stop-adapter" data-account="${account}">断开</button>`:
        `${row.managed_native&&!canConnect?`<button class="button compact" data-action="qq-logout" data-account="${account}">扫码切换</button>`:
        `<button class="button compact" data-action="qq-start-adapter" data-account="${account}" ${canConnect?'':'disabled'}>连接</button>`}${row.enabled?`<button class="button compact" data-action="qq-stop-adapter" data-account="${account}">停止重连</button>`:''}`}
      </div></article>`;
  }).join('');
}
function showAdapterChoice(row) {
  const account=row.account_id;
  const login=model.qq?.login;
  const sameLogin=login?.online===true&&String(login.self_id)===account;
  const nativeLabel=sameLogin?'使用内置 NapCat':'重新扫码使用内置 NapCat';
  const nativeHint=sameLogin?'使用本机已登录的这个 QQ。':
    '将重新打开本机扫码。若本机已登录其他 QQ，其内置连接将断开。用本账号扫码后可手动接入。';
  showModal(`切换适配器 · QQ ${account}`,`
    <p>当前使用${row.managed_native?'内置 NapCat':'外部 OneBot V11'}</p>
    <p class="dialog-note">${nativeHint}</p>
    <button class="button" id="choose-native" ${!model.status?.running?'disabled':''}>${nativeLabel}</button>
    <form id="switch-external"><h3>外部 OneBot V11</h3>
      <label class="field">WebSocket 地址<input type="url" name="ws_url" required value="${esc(row.managed_native?'':row.ws_url||'')}" placeholder="ws://127.0.0.1:3001"></label>
      <label class="field">访问令牌<input type="password" name="token" autocomplete="off" ${row.managed_native?'required':''}><small>${row.managed_native?'请输入外部服务的令牌。':'留空保留已保存的令牌。'}</small></label>
      <p class="dialog-note">保存将断开此账号的适配器。保存后可在账号行点击「连接」。</p>
      <button class="button primary" type="submit">保存外部适配器</button>
    </form>`);
  $('#choose-native').onclick=async()=>{
    if(model.busy||qqAuto.pending)return;
    $('#modal').close();
    $('#modal-body').replaceChildren();
    if(sameLogin){
      qqAuto.expectedAccount=account;
      await connectLoggedInQQ(true);
    }else{
      await handleAction('qq-logout',{account_id:account});
    }
  };
  $('#switch-external').onsubmit=async event=>{
    event.preventDefault();
    if(model.busy)return;
    const form=event.currentTarget;
    const payload={account_id:account,...Object.fromEntries(new FormData(form))};
    form.elements.token.value='';
    const result=await act('qq-save-adapter',payload);
    if(result?.ok)hideModal();
  };
}
function updateQQAccounts() {
  const list=$('#qq-accounts-list');
  if(!list||model.busy||list.contains(document.activeElement))return;
  const next=renderQQAccounts();
  if(list.dataset.rendered!==next){list.innerHTML=next;list.dataset.rendered=next;}

}
function renderQQComponent() {
  const qq=model.qq;
  const state=qq?.state;
  return heading('接入你的 QQ','登录由你完成，连接与运行状态由工作台照看。','CONNECT YOUR ACCOUNT',button('刷新连接状态','qq-status'))+
    `<div class="two-column"><section class="card"><div class="card-title"><h2>本机 QQ 组件</h2>${badge(qqNames[state]||'尚未检测',state==='online'?'ok':state==='failed'?'bad':state==='awaiting_login'?'warn':'')}</div><p>检测已有组件；缺失时联网下载到 KiaraBot 的私有环境。不会覆盖你的日常 QQ 安装。</p><div class="note">首次下载需要网络和一定时间。NapCat 使用固定版本社区归档并校验内容。请先安装并启动本机服务，再完成 QQ 接入。</div><div class="actions">${button('检测组件','qq-detect')}${button('下载 / 准备组件','qq-install','primary')}</div><div class="actions wide-actions"><button class="button ghost" data-open="qq">打开 QQ 管理页面 ↗</button>${button('停止组件','qq-stop','ghost')}</div>${qq?.code?`<div class="note warn">${esc(qq.code)}${qq.message?`<br>${esc(qq.message)}`:''}</div>`:''}${qq?dataList(qq):''}</section><section class="card"><div class="card-title"><h2>添加或编辑 OneBot 适配器</h2>${badge('可替换适配器')}</div><p>每个 QQ 使用自己的 WebSocket 地址和令牌。保存后在对应账号行点击“连接”。</p><form id="qq-form"><label class="field">机器人 QQ 号码<input name="account_id" inputmode="numeric" pattern="[0-9]{5,20}" placeholder="输入已登录的 QQ 号码" required></label><label class="field">WebSocket 地址<input name="ws_url" type="url" placeholder="ws://127.0.0.1:3001" required><small>地址由你的 OneBot 服务提供。</small></label><label class="field">访问令牌<input name="token" type="password" autocomplete="off" placeholder="填写 OneBot Access Token"><small>新账号必填。编辑已保存的外部适配器时，留空保留原令牌。</small></label><button class="button primary" type="submit">保存适配器</button><button class="button" type="reset">清空表单</button></form></section></div><section class="card"><h3>如何验证消息闭环</h3><button class="button" data-page="messages">查看消息记录 →</button><p class="subtitle">登录后默认启用固定回复；配置 AI 后由 AI 接管。从另一个 QQ 账号发送测试消息。若未收到回复，先检查 QQ 登录状态、适配器连接与插件运行状态，再到「诊断与日志」导出报告。</p><div class="note">真实 QQ 的登录、风控验证与最终收发测试由你执行。页面会区分“已配置”“已登录”和“已连接”，不会以进程启动代替真实消息验收。</div></section>`;
}
const messageStates={received:['已收到','ok'],accepted:['等待发送','warn'],dispatched:['发送中','warn'],succeeded:['发送成功','ok'],failed:['发送失败','bad'],expired:['已过期','bad'],cancelled:['已取消',''],unknown:['结果未知','warn']};
function messageCard(item) {
  const received=item.direction==='received';
  const state=messageStates[item.status]||['状态未知','warn'];
  const timestamp=new Date(item.occurred_at);
  const time=Number.isNaN(timestamp.getTime())?item.occurred_at:timestamp.toLocaleString('zh-CN');
  const segments=(Array.isArray(item.segments)?item.segments:[]).map(segment=>({...segment,type:String(segment.type||'').toLowerCase()}));
  const text=typeof item.text==='string'&&item.text?item.text:segments.filter(s=>s.type==='text').map(s=>s.text||'').join('');
  const media=segments.filter(s=>s.type!=='text').map(s=>`[${({image:'图片',record:'语音',audio:'音频',video:'视频',file:'文件',mention:'提及',at:'提及',reply:'回复引用',face:'表情'})[s.type]||s.type||'附件'}]${s.text?' '+s.text:''}`).join(' ');
  return `<article class="message-card" data-record-id="${esc(item.id)}"><div class="message-meta"><strong>${received?'↓ 收到':'↑ 发送'}</strong>${badge(state[0],state[1])}<time>${esc(time)}</time></div><p class="message-route">${({PRIVATE:'私聊',GROUP:'群聊',CHANNEL:'频道'})[item.conversation?.type]||'会话'} ${esc(item.conversation?.id)}${item.sender_id?` · 发送者 ${esc(item.sender_id)}`:''}</p><div class="message-text">${esc(text||(!media?'（无文本内容）':''))}</div>${item.truncated?'<p class="note warn">内容已截断，仅展示保留的部分。</p>':''}${media?`<p class="message-media">${esc(media)}</p>`:''}${item.error_code?`<p class="message-error">错误：${esc(item.error_code)}</p>`:''}<details class="details"><summary>定位信息</summary><dl class="message-ids">${[['记录',item.id],['账号资源',item.account_id],['平台消息',item.platform_message_id],['事件',item.event_id],['动作',item.action_id],['执行结果',item.execution_outcome]].filter(([,v])=>v).map(([k,v])=>`<dt>${k}</dt><dd>${esc(v)}</dd>`).join('')}</dl></details></article>`;
}
function renderMessageSources(items) {
  const groups=new Map();
  for(const item of items) {
    const type=String(item.conversation?.type||'').toUpperCase();
    const id=item.conversation?.id||'';
    const key=JSON.stringify([type,id]);
    if(!groups.has(key))groups.set(key,{type,id,items:[]});
    groups.get(key).items.push(item);
  }
  return [...groups.values()].map(group=>{
    const source=({PRIVATE:'私聊 · QQ',GROUP:'群聊 · 群号',CHANNEL:'频道'})[group.type]||'其他会话';
    return `<section class="message-source"><h3>${esc(source)} ${esc(group.id)}</h3>${group.items.map(messageCard).join('')}</section>`;
  }).join('');
}
function messageAccountOptions() {
  const selected=messageAccount();
  return qqAccounts().map(row=>`<option value="${esc(row.account_id)}" ${row.account_id===selected?'selected':''}>QQ ${esc(row.account_id)}</option>`).join('')||'<option value="">尚无 QQ 账号</option>';
}
function updateMessageAccountOptions() {
  const select=$('#message-account');
  if(!select)return;
  const options=messageAccountOptions();
  if(select.dataset.rendered!==options){select.innerHTML=options;select.dataset.rendered=options;}
  select.disabled=!messageAccount();
}
async function selectMessageAccount(account) {
  model.messageAccount=account;
  model.messages=emptyMessageState();
  renderPage();
  await readMessages();
}
function renderMessageResults() {
  const state=model.messages;
  return `${state.error?`<div class="note warn" role="alert">读取失败：${esc(state.error)}。${state.loaded?'以下保留上次读取的记录。':'尚未取得消息记录。'}<button class="button compact" data-messages="refresh">重试</button></div>`:''}<p class="subtitle" id="message-refresh-state">${state.loading?'正在读取…':state.updatedAt?`最后读取 ${esc(state.updatedAt)} · ${state.older?'正在查看较早记录，自动刷新已暂停':'每 5 秒刷新；编辑筛选条件时暂停'}`:'等待读取'}</p>${state.items.length?`<div class="message-list">${renderMessageSources(state.items)}</div>`:state.loaded&&!state.error?'<div class="empty-state"><h2>暂无符合条件的记录</h2><p>确认账号已连接后，从另一个 QQ 发送测试消息，或调整筛选条件。</p></div>':''}${state.nextCursor?`<button class="button" data-messages="more" ${state.loading?'disabled':''}>加载更早的记录</button>`:''}`;
}
function messageAccountStatus() {
  const state=model.messages;
  const selected=messageAccount();
  const account=model.status?.qq_accounts?selected:(state.accountId||selected);
  if(!account)return model.status?'尚无绑定账号':'等待检查 QQ 账号';
  const observed=qqAccounts().find(row=>row.account_id===account)?.connection?.connected;
  const connected=observed??(state.accountId===account?state.connected:undefined);
  const label=connected===true?'适配器已连接':connected===false?'适配器未连接':'适配器状态未知';
  return `当前查询：QQ ${account} · ${label}`;
}
function updateMessageAccountStatus() {
  const element=$('#message-account-status');
  if(element)element.textContent=messageAccountStatus();
}
function renderMessageAccountStatus() {
  return `<p id="message-account-status" class="subtitle">${esc(messageAccountStatus())}</p>`;
}
function updateMessageResults() {
  const element=$('#message-results');
  if(element)element.innerHTML=renderMessageAccountStatus()+renderMessageResults();
  document.querySelectorAll('[data-messages], #message-filters button[type="submit"]').forEach(button=>{
    button.disabled=model.messages.loading||model.busy;
  });
}
function renderMessages() {
  const filters=model.messages.filters;
  const options=(entries,value)=>entries.map(([id,label])=>`<option value="${id}" ${id===value?'selected':''}>${label}</option>`).join('');
  return heading('每次收发，都有记录。','查看收到的消息、发出的回复与实际执行结果。','MESSAGE HISTORY','<button class="button" data-messages="refresh">刷新最新记录</button>')+
    `<div class="note">记录范围为最近 7 天，从适配器连接成功后接收或提交的消息开始，不包含连接前的 QQ 历史。发送中与结果未知均不代表发送成功；媒体仅显示类型与文本。</div><section class="card"><form id="message-filters" class="message-filters"><label class="field">QQ 账号<select id="message-account" ${messageAccount()?'':'disabled'}>${messageAccountOptions()}</select></label><label class="field">方向<select name="direction">${options([['all','全部方向'],['received','收到'],['sent','发送']],filters.direction)}</select></label><label class="field">状态<select name="status">${options([['','全部状态'],...Object.entries(messageStates).map(([k,v])=>[k,v[0]])],filters.status)}</select></label><label class="field">会话编号<input name="conversation_id" value="${esc(filters.conversation_id)}" placeholder="精确匹配会话编号" maxlength="256" autocomplete="off"></label><button class="button primary" type="submit">应用筛选</button></form><div id="message-results" aria-live="polite">${renderMessageAccountStatus()}${renderMessageResults()}</div></section>`;
}
async function readMessages(mode='refresh') {
  const state=model.messages;
  if(model.busy||state.loading||(mode==='auto'&&model.refreshing))return;
  if(mode==='auto'&&(Date.now()<state.retryAt||state.older||$('#modal').open||document.hidden||document.activeElement?.matches('input,textarea,select')||$('#message-results details[open]')||model.page!=='messages'))return;
  const cursor=mode==='more'?state.nextCursor:'';
  if(mode==='more'&&!cursor)return;
  state.loading=true;updateMessageResults();
  try {
    const account=messageAccount();
    if(account)model.messageAccount=account;
    const payload={...state.filters,limit:50,cursor};
    if(account&&model.status?.qq_accounts)payload.account_id=account;
    const result=await invokeNative('product_action',{action:'message-list',payload});
    if(state!==model.messages)return;
    if(payload.account_id&&result.ok&&result.data?.account_id!==payload.account_id)throw new Error('message_account_mismatch');
    if(!result.ok&&result.code==='RATE_LIMITED'){
      const delay=result.data?.retry_after_seconds;
      state.retryAt=Date.now()+(Number.isFinite(delay)&&delay>0?delay:60)*1000;
      state.error='工作台请求暂时受限，请稍后重试';
      return;
    }
    if(!result.ok)throw new Error(`${result.code||'message_list_failed'}${result.message?' · '+result.message:''}`);
    if(!Array.isArray(result.data?.items))throw new Error('message_list_invalid_response');
    state.accountId=result.data.account_id;state.connected=result.data.connected===true;
    const items=cursor?[...state.items,...result.data.items]:result.data.items;
    state.items=[...new Map(items.map(item=>[item.id,item])).values()];
    state.nextCursor=result.data.next_cursor||'';state.loaded=true;state.error=null;state.older=Boolean(cursor);state.retryAt=0;
    state.updatedAt=new Date().toLocaleTimeString('zh-CN');
  } catch(error){state.error=String(error.message||error);}
  finally{state.loading=false;if(state===model.messages)updateMessageResults();}
}
function renderPersonas() {
  const accounts=qqAccounts().filter(row=>row.resource_id);
  const card=personaState.data?.items.find(row=>row.id===personaState.selected);
  const current=personaState.data;
  const controls=`<label class="field">机器人 QQ<select id="persona-account">${accounts.map(row=>
    `<option value="${esc(row.account_id)}" ${row.account_id===personaState.account?'selected':''}>QQ ${esc(row.account_id)}</option>`).join('')}</select></label>`;
  const title='<div class="page-heading"><h1>人设</h1></div>';
  if(!accounts.length)return title+'<section class="card"><p>完成 QQ 首次接入后，即可管理这个账号的人设。</p><button class="button" data-page="qq">前往 QQ 接入</button></section>';
  return title+`<div class="two-column"><section class="card">${controls}
    <div class="actions"><button type="button" class="button" id="persona-import" ${!current?'disabled':''}>导入人设文件</button></div>
    <p class="subtitle">支持 KiaraBot JSON v1 和 Character Card V2 JSON。</p>
    ${personaState.loading?'<p role="status">正在读取人设…</p>':''}
    ${current?`<label class="field">人设文件<select id="persona-choice">${current.items.map(row=>
      `<option value="${esc(row.id)}" ${row.id===personaState.selected?'selected':''}>${esc(row.fields.name)}${row.id===current.active_id?' · 使用中':''}</option>`).join('')}</select></label>`:''}
    </section><section class="card">${card?`<form id="persona-form"><h2>编辑人设</h2>
    ${personaFields.map(([key,label,limit])=>`<label class="field">${label}
      ${key==='name'?`<input name="${key}" maxlength="${limit}" required value="${esc(personaState.draft[key])}">`:
        `<textarea name="${key}" maxlength="${limit}">${esc(personaState.draft[key])}</textarea>`}</label>`).join('')}
    ${card.ignored_fields.length?`<p class="note">已保留原文件。这些字段暂不参与回复：${esc(card.ignored_fields.join('、'))}</p>`:''}
    <details class="details"><summary>预览人设文本</summary><pre id="persona-preview">${esc(personaPreview())}</pre></details>
    <div class="actions"><button class="button" type="submit">保存草稿</button>
      <button class="button primary" type="button" id="persona-apply">应用到此账号</button></div>
    <p class="subtitle">应用后，从下一条 AI 回复起生效。</p>
    </form>`:'<p>选择账号后加载人设。</p>'}</section></div>`;
}
function personaPreview() {
  return personaFields.map(([key,label])=>[label,personaState.draft?.[key]?.trim()])
    .filter(([,value])=>value).map(([label,value])=>`${label}：${value}`).join('\n');
}
function selectPersona(id) {
  const card=personaState.data?.items.find(row=>row.id===id);
  personaState.selected=card?.id||'';
  personaState.draft=card?{...card.fields}:null;
}
async function personaAction(action,extra={}) {
  if(model.busy||personaState.loading||!personaState.account)return null;
  const account=personaState.account;
  personaState.loading=true;
  const result=await act(action,{account_id:account,...extra},{quiet:true,noRefresh:true});
  personaState.loading=false;
  if(result?.ok){
    const prior=personaState.data;
    personaState.data=result.data;
    const target=action==='persona-import'?result.data.items.find(row=>!prior.items.some(old=>old.id===row.id))?.id:personaState.selected;
    selectPersona(result.data.items.some(row=>row.id===target)?target:result.data.active_id);
  }
  if(model.page==='personas')renderPage();
  return result;
}
async function openPersonas() {
  const accounts=qqAccounts().filter(row=>row.resource_id);
  if(!accounts.some(row=>row.account_id===personaState.account)){
    personaState.account=accounts[0]?.account_id||'';
    personaState.data=null;
  }
  if(!personaState.data)await personaAction('persona-list');
}
function wirePersonas() {
  $('#persona-account')?.addEventListener('change',async event=>{
    if(model.busy||personaState.loading)return;
    personaState.account=event.target.value;
    personaState.data=null;
    selectPersona('');
    renderPage();
    await personaAction('persona-list');
  });
  $('#persona-choice')?.addEventListener('change',event=>{
    selectPersona(event.target.value);
    renderPage();
  });
  $('#persona-import')?.addEventListener('click',async()=>{
    if(model.busy||personaState.loading)return;
    try{
      const path=await invokeNative('choose_file',{kind:'persona'});
      if(path)await personaAction('persona-import',{path});
    }catch{feedback('无法选择人设文件');}
  });
  const form=$('#persona-form');
  if(!form)return;
  form.addEventListener('input',event=>{
    personaState.draft[event.target.name]=event.target.value;
    $('#persona-preview').textContent=personaPreview();
  });
  form.addEventListener('submit',async event=>{
    event.preventDefault();
    const card=personaState.data.items.find(row=>row.id===personaState.selected);
    const result=await personaAction('persona-save',{persona_id:card.id,revision:card.revision,
      fields:Object.fromEntries(new FormData(form))});
    if(result?.ok)feedback('人设草稿已保存。');
  });
  $('#persona-apply').onclick=async()=>{
    const card=personaState.data.items.find(row=>row.id===personaState.selected);
    if(personaFields.some(([key])=>form.elements[key].value!==card.fields[key])){
      feedback('请先保存当前编辑，再应用人设。','persona_unsaved',true);
      return;
    }
    const result=await personaAction('persona-select',{persona_id:card.id,revision:card.revision});
    if(result?.ok)feedback('人设已应用。');
  };
}
function renderPlugins() {
  const plugins=(model.plugins?.plugins||model.status?.plugins||[]).filter((item)=>!item.uninstalled);
  let html=heading('用插件，让机器人做更多。','每个插件独立运行，可配置、可停用，也可以替换实现。','EXTEND YOUR BOT','<button class="button primary" data-pick="plugin">导入插件包 <span>＋</span></button>');
  html+='<div class="section-heading"><h2>随附插件</h2><span>点击安装后由插件宿主管理</span></div><div class="steps">';
  for(const [id,meta] of Object.entries(builtinMeta))html+=`<article class="card"><span class="empty-icon">${meta.icon}</span><h3>${meta.name}</h3><p class="plugin-description">${meta.description}</p><button class="button compact" data-builtin="${id}">安装插件</button></article>`;
  html+='</div><div class="section-heading"><h2>我的插件</h2>'+button('刷新状态','plugin-list','ghost')+'</div>';
  if(!plugins.length)return html+'<section class="card empty-state"><span class="empty-icon">◇</span><h2>你的第一个插件，等你选择。</h2><p>安装一个随附插件，或导入兼容 SDK 的本地插件 ZIP 包。</p></section>';
  for(const item of plugins){const state=item.current?.state||{};const desired=state.desired||item.desired;const running=state.registered===true&&desired==='DESIRED_RUNNING';
    html+=`<article class="card plugin-card"><span class="list-icon">◇</span><div><div class="card-title"><div><h3>${esc(item.name||item.plugin_type_id)}</h3><p class="subtitle">${esc(item.plugin_type_id)} · v${esc(item.version)}</p></div>${badge(item.code?'状态不可用':running?'运行中':desired==='DESIRED_RUNNING'?'期望运行':'已停用',item.code?'warn':running?'ok':'')}</div><div class="actions"><button class="button compact" data-plugin-action="plugin-enable" data-id="${esc(item.id)}">启动</button><button class="button compact" data-plugin-action="plugin-disable" data-id="${esc(item.id)}">停止</button><button class="button compact" data-config="${esc(item.id)}">配置</button><button class="button compact ghost" data-pick="plugin">导入新版本</button><button class="button compact danger" data-plugin-action="plugin-uninstall" data-id="${esc(item.id)}">卸载</button></div><p class="plugin-meta">${esc(item.code||state.process_outcome||'进程结果尚未报告')} · ${esc(item.id)}</p>${item.apply_state?`<div class="note">配置状态：${esc(item.apply_state)}</div>`:''}</div></article>`;
  }
  return html+'<div class="note">导入同一插件的新版本会保留旧安装记录。实际执行状态以服务端观察为准；“期望运行”不代表插件已成功启动。</div>';
}
function savedModelBaseUrl(endpoint) {
  return endpoint.replace(/\/+$/, '').replace(/\/chat\/completions$/, '');
}

function savedModelProvider(configuration) {
  const url = savedModelBaseUrl(configuration.endpoint);
  return modelPresets.find(preset => preset.baseUrl === url ||
    (preset.id === 'deepseek' && url === 'https://api.deepseek.com/v1'));
}

function renderModelBindings(data, includeBalance) {
  const configuration = data.configuration;
  if (!configuration) return '<p>尚未绑定模型。</p>';
  const provider = savedModelProvider(configuration);
  const providerLabel = provider && configuration.alias !== provider.id
    ? `${provider.label} · ${configuration.alias}` : provider?.label ?? configuration.alias;
  const endpoint = esc(configuration.endpoint).replace(/([^/])\/(?=[^/])/g, '$1<wbr>/');
  const balances = data.account_balance ?? [];
  let balance = '当前服务商暂不支持在应用内查询。';
  if (!configuration.secret_configured) {
    balance = '保存 API Key 后可查看余额状态。';
  } else if (provider?.id === 'deepseek') {
    balance = balances.length
      ? balances.map(({ currency, amount }) => `<strong>${esc(amount)} ${esc(currency)}</strong>`).join('<br>')
      : includeBalance ? '暂时无法读取余额。' : '通过顶部刷新查询余额。';
  } else if (provider) {
    balance = `<button class="model-billing-link" type="button" data-open="billing-${provider.id}">查看服务商账单 ↗</button>`;
  }
  return `<ul class="model-binding-list"><li class="model-binding">
    <div><h3>${esc(configuration.model)}</h3><p>${esc(providerLabel)}</p></div>
    <dl class="model-binding-details">
      <div><dt>接口地址</dt><dd><code>${endpoint}</code></dd></div>
      <div><dt>API Key</dt><dd>${configuration.secret_configured ? '已保存' : '未保存'}</dd></div>
      <div><dt>账户余额</dt><dd>${balance}</dd></div>
    </dl>
  </li></ul>`;
}

function renderModels() {
  const providers = [...modelPresets, { id: 'custom', label: '通用配置' }];
  return `<header class="page-heading"><div>
      <h1>模型服务</h1>
      <p class="subtitle">为机器人的 AI 回复配置模型。</p>
    </div></header>
    <section class="card model-bindings" aria-labelledby="model-bindings-title">
      <h2 id="model-bindings-title">已绑定的模型</h2>
      <div id="model-binding-results" aria-live="polite"></div>
    </section>
    <form id="model-form" autocomplete="off">
      <fieldset id="model-form-fields" class="model-fieldset" aria-label="模型配置" ${model.busy ? 'disabled' : ''}>
        <div class="card">
          <fieldset class="model-fieldset model-providers">
            <legend>服务商</legend>
            <div class="model-provider-options">
              ${providers.map(({ id, label }, index) => `<label class="model-provider-option">
                <input type="radio" name="model_provider" value="${esc(id)}" ${index === 0 ? 'checked' : ''}>
                <span>${esc(label)}</span>
              </label>`).join('')}
            </div>
          </fieldset>
        </div>
        <section class="card model-connection" aria-labelledby="model-config-title">
          <h2 id="model-config-title">连接配置</h2>
          <fieldset id="model-custom-fields" class="model-fieldset" aria-label="通用配置" hidden disabled>
            <label class="field">显示名称
              <input name="name" placeholder="my-chat-model" spellcheck="false" required maxlength="100">
              <small>以小写字母或数字开头，可使用小写字母、数字、点、下划线和连字符。</small>
            </label>
            <label class="field">接口地址
              <input name="base_url" type="url" placeholder="https://api.example.com/v1" spellcheck="false" required>
              <small>填写 OpenAI Chat Completions 兼容的基础地址或完整端点。</small>
            </label>
          </fieldset>
          <div id="model-preset-endpoint" class="field">
            <span>预设接口地址</span>
            <code id="model-endpoint-value"></code>
          </div>
          <div class="field">
            <label for="model-api-key">API Key</label>
            <input id="model-api-key" name="api_key" type="password" autocomplete="off" required aria-describedby="model-key-hint">
            <small id="model-key-hint"></small>
          </div>
          <label class="field">模型
            <span class="model-choice"><select id="model-preset-choice" aria-describedby="model-catalog-status"></select></span>
            <small id="model-catalog-status" aria-live="polite"></small>
          </label>
          <label class="field" id="model-manual-label">模型 ID
            <input id="model-manual-id" name="model" placeholder="服务商提供的模型 ID" spellcheck="false" maxlength="128" required>
          </label>
          <button class="button primary" type="submit">保存模型配置</button>
          <p class="model-save-note">密钥在本机加密保存，保存成功后启用 AI 回复。</p>
        </section>
      </fieldset>
    </form>`;
}

function wireModelForm(form) {
  const fields = form.elements;
  const customFields = $('#model-custom-fields');
  const choice = $('#model-preset-choice');
  const manualId = $('#model-manual-id');
  const catalogStatus = $('#model-catalog-status');
  const bindings = $('#model-binding-results');
  let preset;
  let customModel = '';
  let edited = false;
  let boundConfiguration = null;
  let catalogRequest = 0;
  let catalogTimer;
  const baseUrl = () => preset?.baseUrl ?? fields.base_url.value.trim();
  const selectedModel = () => choice.value || manualId.value;

  function updateModelChoice() {
    const manual = choice.value === '';
    $('#model-manual-label').hidden = !manual;
    manualId.disabled = !manual;
  }

  function showModelChoices(ids, selected) {
    choice.replaceChildren(...ids.map(id => new Option(id, id)), new Option('手动输入模型 ID', ''));
    if (selected && !ids.includes(selected)) {
      choice.value = '';
      manualId.value = selected;
    } else {
      choice.value = selected || ids[0] || '';
      manualId.value = '';
    }
    updateModelChoice();
  }

  function cancelCatalog() {
    clearTimeout(catalogTimer);
    return ++catalogRequest;
  }

  function loadCatalog({ delay = 0 } = {}) {
    const request = cancelCatalog();
    const endpoint = baseUrl();
    const useSavedKey = boundConfiguration?.secret_configured &&
      savedModelBaseUrl(boundConfiguration.endpoint) === savedModelBaseUrl(endpoint);
    showModelChoices([], selectedModel() || (useSavedKey ? boundConfiguration.model : ''));
    if (!endpoint || (!preset && !fields.base_url.validity.valid)) {
      catalogStatus.textContent = '填写接口地址后自动加载模型。';
      return;
    }
    if (!fields.api_key.value.trim() && !useSavedKey) {
      catalogStatus.textContent = '填写 API Key 后自动加载模型。';
      return;
    }
    catalogStatus.textContent = '正在加载可用模型…';
    catalogTimer = setTimeout(async () => {
      if (!form.isConnected || request !== catalogRequest) return;
      const payload = { base_url: endpoint };
      const key = fields.api_key.value.trim();
      if (key) payload.api_key = key;
      let ids;
      try {
        const result = await invokeNative('product_action', { action: 'model-catalog', payload });
        if (result.ok) ids = result.data.model_ids;
      } catch {
        // A native or provider failure leaves the manual ID available.
      }
      if (!form.isConnected || request !== catalogRequest) return;
      if (Array.isArray(ids)) {
        showModelChoices(ids, selectedModel());
        catalogStatus.textContent = ids.length ? '' : '服务商未返回可用模型，可手动输入模型 ID。';
      } else {
        catalogStatus.textContent = '无法读取可用模型，可检查密钥或手动输入模型 ID。';
      }
    }, delay);
  }

  function updateProvider() {
    preset = modelPresets.find(({ id }) => id === fields.model_provider.value);
    const isPreset = Boolean(preset);
    customFields.hidden = customFields.disabled = isPreset;
    showModelChoices([], isPreset ? '' : customModel);
    $('#model-preset-endpoint').hidden = !isPreset;
    $('#model-endpoint-value').textContent = preset?.baseUrl ?? '';
    $('#model-key-hint').textContent = isPreset
      ? `填写 ${preset.label} 提供的 API Key。提交后清空。`
      : '填写接口地址所属服务提供的 API Key。提交后清空。';
  }

  function fillSavedConfiguration(configuration) {
    const provider = savedModelProvider(configuration);
    const baseUrl = savedModelBaseUrl(configuration.endpoint);
    const presetId = provider && provider.id === configuration.alias && provider.baseUrl === baseUrl
      ? provider.id : 'custom';
    fields.model_provider.value = presetId;
    updateProvider();
    if (presetId === 'custom') {
      fields.name.value = configuration.alias;
      fields.base_url.value = configuration.endpoint;
    }
    showModelChoices([], configuration.model);
  }

  async function readSavedConfiguration({ includeBalance = true, fillForm = false } = {}) {
    bindings.textContent = '正在读取已绑定的模型…';
    try {
      const result = await invokeNative('product_action', {
        action: 'model-status', payload: { include_balance: includeBalance },
      });
      if (!form.isConnected) return;
      if (!result.ok) {
        bindings.textContent = `无法读取已绑定的模型（${result.code}）。`;
        return;
      }
      boundConfiguration = result.data.configuration ?? null;
      bindings.innerHTML = renderModelBindings(result.data, includeBalance);
      if (model.busy) bindings.querySelectorAll('[data-open]').forEach(button => { button.disabled = true; });
      if (fillForm && !edited && result.data.configuration) {
        fillSavedConfiguration(result.data.configuration);
      }
      if (!fields.api_key.value) loadCatalog();
    } catch {
      if (form.isConnected) bindings.textContent = '无法读取已绑定的模型，请重试。';
    }
  }

  updateProvider();
  loadCatalog();
  model.refreshModelBindings = () => readSavedConfiguration({ fillForm: true });
  readSavedConfiguration({ fillForm: true });
  form.addEventListener('input', (event) => {
    edited = true;
    if (event.target === fields.api_key || event.target === fields.base_url) {
      if (event.target === fields.base_url) {
        fields.api_key.value = '';
        showModelChoices([], '');
      }
      loadCatalog({ delay: 450 });
    }
  });
  choice.addEventListener('change', updateModelChoice);
  form.addEventListener('change', (event) => {
    edited = true;
    if (event.target.name === 'model_provider') {
      if (!preset) customModel = selectedModel();
      fields.api_key.value = '';
      updateProvider();
      loadCatalog();
    }
  });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (model.busy) return;
    edited = true;
    const payload = {
      name: preset?.id ?? fields.name.value,
      base_url: baseUrl(),
      model: selectedModel(),
      api_key: fields.api_key.value.trim(),
    };
    cancelCatalog();
    fields.api_key.value = '';
    const result = await act('model-config', payload, { quiet: true });
    if (result?.ok) feedback('模型配置已保存，回复模式切换结果请查看 QQ 接入页。');
    if (form.isConnected) await readSavedConfiguration({ includeBalance: result?.ok === true });
  });
}
function renderDiagnostics() {
  const report=model.doctor;
  const checks=report?.checks||report?.diagnostics||[];
  let html=heading('每个问题，都有线索。','检查运行环境与服务状态，导出可用于排查的脱敏报告。','DIAGNOSTICS',button('运行检查','doctor','primary'));
  html+=`<div class="two-column"><section class="card"><div class="card-title"><h2>环境检查</h2>${badge(report?'已检查':'等待检查',report?'ok':'')}</div><p>检查资源、端口、数据目录权限与服务依赖。</p>${checks.length?`<div class="list">${checks.map((item)=>`<div class="list-row"><div class="list-main"><h3>${esc(item.check||item.id||item.name||item.label)}</h3><p>${esc(item.summary||item.detail||item.message||'')}</p></div>${badge(item.status||String(item.ok??''),item.status==='pass'||item.ok===true?'ok':item.status==='fail'||item.ok===false?'bad':'warn')}</div>`).join('')}</div>`:'<div class="empty-state"><span class="empty-icon">◈</span><p>运行一次检查，查看当前环境的真实结果。</p></div>'}${report?dataList(report):''}</section><section class="card"><div class="card-title"><h2>故障定位</h2></div><p>诊断报告包含版本、状态、错误码与检查结果。不会主动打包密钥、登录材料或聊天正文。</p><div class="actions wide-actions">${button('导出诊断报告','diagnostics','primary')}<button class="button" data-open="logs">打开日志目录 ↗</button></div>${model.latestPath?`<p class="result-path">最近导出：${esc(model.latestPath)}</p>`:''}<hr class="divider"><h3>排查顺序</h3><ul class="checklist"><li>服务无法启动：查看端口占用、资源完整性和安装阶段。</li><li>没有收到消息：检查 QQ 登录、OneBot 和适配器连接。</li><li>收到消息但不回复：检查插件实际状态、权限和模型配置。</li><li>重启后异常：先查看诊断，避免重复提交结果未知的操作。</li></ul><div class="note">反馈问题时，请附上错误码、发生时间和操作步骤。不要发送密码、API Key 或完整私有数据目录。</div></section></div>`;
  return html;
}
function renderBackup() {
  return heading('把数据，留在自己手中。','应用与数据独立保存，替换应用不会主动清空你的配置。','YOUR DATA, YOUR CONTROL')+
    `<div class="two-column"><section class="card"><div class="card-title"><h2>备份与恢复</h2>${badge('本机私有备份')}</div><p>备份当前实例的配置与数据。备份可能包含密钥和登录材料，请妥善保存。</p><div class="note warn">备份与恢复期间需要停止服务。恢复会替换当前实例的数据，请先创建一份备份。</div><div class="actions">${button('创建备份','backup','primary')}<button class="button" data-pick="restore">选择备份恢复</button></div><div class="actions wide-actions"><button class="button ghost" data-open="backups">打开备份目录 ↗</button></div>${model.latestPath?`<p class="result-path">最近导出：${esc(model.latestPath)}</p>`:''}<hr class="divider"><h3>数据目录</h3><p class="result-path">${esc(model.info?.data_dir||'正在读取…')}</p><button class="button" data-open="data">在访达中显示 ↗</button></section><section class="card"><div class="card-title"><h2>管理员与访问</h2></div><p>账号为 <strong>administrator</strong>，密码由首次设置确定。业务面板使用本机 HTTPS。</p><div class="actions wide-actions">${button('查看初始密码','admin-password')}${button('信任本机证书','trust-ca')}</div><div class="note">首次打开业务面板前，点击“信任本机证书”。macOS 可能要求你完成系统授权；应用不会关闭证书校验。</div><button class="button" data-open="panel">打开业务面板 ↗</button><hr class="divider"><h3>关于此版本</h3><p class="subtitle">KiaraBot ${esc(model.info?.version||'Beta')}<br>macOS Apple Silicon · 单机内测<br>真实 QQ 收发与模型调用由你验证。</p><p class="subtitle">退出应用会停止它管理的服务。卸载应用默认保留数据；删除私有数据目录会移除账号配置和本机数据。</p></section></div>`;
}
function renderPage() {
  // Status refreshes leave the active model form in place so users can keep editing.
  if (model.page === 'models' && $('#model-form')) return;
  model.refreshModelBindings = null;
  $('#breadcrumb').textContent=names[model.page];
  document.querySelectorAll('.nav').forEach((item)=>{item.classList.toggle('active',item.dataset.page===model.page);item.setAttribute('aria-current',item.dataset.page===model.page?'page':'false');});
  const renderer={overview:renderOverview,qq:renderQQ,messages:renderMessages,personas:renderPersonas,plugins:renderPlugins,models:renderModels,diagnostics:renderDiagnostics,backup:renderBackup}[model.page];
  $('#content').innerHTML=renderer();
  wireForms();
  if(model.busy)document.querySelectorAll('#content form:not(#model-form) button[type=submit], [data-action], [data-builtin], [data-plugin-action], [data-open], [data-pick]').forEach((element)=>{element.disabled=true;});
}
function showModal(title,html) {
  $('#modal').dataset.kind='';
  $('#modal-title').textContent=title;
  $('#modal-body').innerHTML=html;
  $('#modal').showModal();
}
function hideModal() {$('#modal').close();$('#modal-body').replaceChildren();if(model.page==='qq')refresh(false);}
async function navigate(page) {
  if(!names[page])return;
  model.page=page;renderPage();
  if(page==='qq'&&!model.busy){await refresh(false);}
  if(page==='messages')await readMessages();
  if(page==='personas'){await openPersonas();if(model.page==='personas')renderPage();}
  if(page==='plugins'&&!model.busy){const result=await act('plugin-list',{}, {quiet:true,noRefresh:true});if(result?.ok){model.plugins=result.data;renderPage();}}
}
function wireForms(){
  if(model.page==='personas')wirePersonas();
  $('#message-account')?.addEventListener('change',event=>selectMessageAccount(event.target.value));
  $('#message-filters')?.addEventListener('submit',async(event)=>{event.preventDefault();if(model.messages.loading)return;model.messages.filters=Object.fromEntries(new FormData(event.target));await readMessages();});
  $('#install-form')?.addEventListener('submit',async(event)=>{event.preventDefault();const password=$('#install-password').value;const retry=$('#retry-blocked');if(retry&&!retry.checked){feedback('请先查看诊断，并确认允许核对未完成的安装。','install_blocked',true);return;}const payload={};if(password)payload.password=password;if(retry)payload.retry_blocked=true;$('#install-password').value='';const result=await act('install',payload);if(result?.ok)feedback('本机环境已安装。点击“启动服务”继续。');});
  $('#qq-form')?.addEventListener('submit',async event=>{
    event.preventDefault();
    if(model.busy)return;
    const payload=Object.fromEntries(new FormData(event.target));
    event.target.elements.token.value='';
    if(model.status?.qq_accounts)await act('qq-save-adapter',payload);
    else await act('qq-connect',payload);
  });
  const modelForm = $('#model-form');
  if (modelForm) wireModelForm(modelForm);
}
async function handleAction(action,payload={}) {
  if(action==='qq-logout'){
    if(model.busy||qqAuto.pending)return;
    qqAuto.expectedAccount=payload.account_id??null;
    qqAuto.suspended=true;qqAuto.logoutPending=true;qqAuto.awaitingReset=false;
    qqAuto.pauseReason='自动接入已暂停，等待退出完成及新的登录状态。';
    qqAuto.blockedAccount=String(model.qq?.login?.self_id||'');qqAuto.attemptedAccount=null;qqAuto.error=null;
    const result=await act(action,{}, {quiet:true});
    qqAuto.logoutPending=false;
    if(result?.ok){qqAuto.awaitingReset=true;await readQQStatus();await handleAction('qq-login-view');}
    updateQQAccount();return;
  }
  if(action==='qq-connect'){await connectLoggedInQQ(true);return;}
  if(action==='qq-stop'){qqAuto.suspended=true;qqAuto.awaitingReset=false;qqAuto.attemptedAccount=null;qqAuto.pauseReason='已主动停止 QQ，自动接入已暂停。再次启动登录可恢复。';}
  if(action==='qq-start'||action==='start'){qqAuto.suspended=false;qqAuto.awaitingReset=false;qqAuto.attemptedAccount=null;}
  if(action==='qq-status'){await refresh(false);updateQQAccount();return;}
  if(action==='backup') {
    showModal('创建备份','<p class="dialog-note">创建备份前会停止本机服务。备份包含私有数据，请保存在安全位置。</p><div class="actions"><button class="button primary" id="confirm-backup">停止服务并备份</button><button class="button" data-close-modal>取消</button></div>');
    $('#confirm-backup').onclick=async()=>{hideModal();const stopped=await act('stop');if(!stopped?.ok)return;const result=await act('backup');if(result?.ok){model.latestPath=result.data.path||result.data.backup_path;renderPage();}};
    return;
  }
  const result=await act(action,payload,{quiet:['admin-password','qq-login-view','qq-status','qq-detect','plugin-list'].includes(action)});
  if(!result?.ok){if(result?.data?.state&&['qq-status','qq-detect','qq-start','qq-stop','qq-install'].includes(action)){model.qq=result.data;renderPage();}return;}
  if(action==='doctor'){model.doctor=result.data;model.page='diagnostics';renderPage();}
  else if(['qq-status','qq-detect','qq-start','qq-stop','qq-install'].includes(action)){model.qq=result.data;renderPage();}
  else if(action==='plugin-list'){model.plugins=result.data;renderPage();}
  else if(action==='diagnostics'){model.latestPath=result.data.path||result.data.report_path;renderPage();}
  else if(action==='admin-password')showModal('初始管理员密码',`<p class="dialog-note">账号：${esc(result.data.username||'administrator')}。此密码仅在本次窗口中显示，请勿分享。</p><code class="password-display">${esc(result.data.password)}</code><button class="button full" data-close-modal>已记录，关闭</button>`);
  else if(action==='qq-login-view'){
    const data=result.data;const qr=typeof data.qrcode_data_url==='string'&&/^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(data.qrcode_data_url)?`<img class="qr-image" src="${esc(data.qrcode_data_url)}" alt="QQ 登录二维码">`:'<p class="dialog-note">暂无可显示的二维码。请确认 QQ 组件已启动，或打开 QQ 管理页面完成登录。</p>';
    showModal('扫码登录 QQ',`<p class="dialog-note">${qqAuto.expectedAccount?`请用 QQ ${esc(qqAuto.expectedAccount)} 扫码并完成验证。`:'使用手机 QQ 扫码并完成验证。'}登录成功后自动接入并准备回复。</p>${qr}${data.webui_password?`<details class="details"><summary>查看本机管理密码</summary><code class="password-display">${esc(data.webui_password)}</code></details>`:''}<div class="actions"><button class="button" data-open="qq">打开管理页面 ↗</button><button class="button primary" data-close-modal>完成</button></div>`);
    $('#modal').dataset.kind='qq-login';
  }
}
async function pickFile(kind){
  if(model.busy)return;
  try{
    const path=await invokeNative('choose_file',{kind});if(!path)return;
    if(kind==='plugin'){await handleAction('plugin-import',{path});model.plugins=null;await navigate('plugins');return;}
    showModal('恢复备份',`<p class="dialog-note">将停止服务并使用所选备份恢复本机实例。请先确认已保存当前数据。</p><p class="result-path">${esc(path)}</p><label class="inline-checkbox"><input type="checkbox" id="restore-confirm">我已备份当前数据，确认恢复此文件。</label><div class="actions"><button class="button danger" id="restore-go">恢复备份</button><button class="button" data-close-modal>取消</button></div>`);
    $('#restore-go').onclick=async()=>{if(!$('#restore-confirm').checked)return;hideModal();const stopped=await act('stop');if(!stopped?.ok)return;await act('restore',{path});};
  }catch(error){feedback('无法选择文件',String(error),true);}
}
document.addEventListener('click',async(event)=>{
  const target=event.target.closest('button');if(!target)return;
  if(target.hasAttribute('data-close-modal')){hideModal();return;}
  if(target.id==='qq-switch-model'){if(!model.busy)await showQQModelChoice();return;}
  if(target.dataset.historyAccount){
    model.messageAccount=target.dataset.historyAccount;
    model.messages=emptyMessageState();
    await navigate('messages');return;
  }
  if(target.dataset.switchAdapter){
    const row=qqAccounts().find(item=>item.account_id===target.dataset.switchAdapter);
    if(row&&!model.busy)showAdapterChoice(row);
    return;
  }
  if(target.dataset.messages){await readMessages(target.dataset.messages);return;}
  if(target.dataset.page){await navigate(target.dataset.page);return;}
  if(target.dataset.scroll){document.getElementById(target.dataset.scroll)?.scrollIntoView({behavior:'smooth'});return;}
  if(target.dataset.open){const result=await invokeNative('open_destination',{destination:target.dataset.open}).catch((error)=>({ok:false,message:String(error)}));if(!result.ok)feedback(result.message||'无法打开页面',result.code,true);return;}
  if(target.dataset.pick){await pickFile(target.dataset.pick);return;}
  if(target.dataset.builtin){await handleAction('plugin-import',{builtin:target.dataset.builtin});model.plugins=null;await navigate('plugins');return;}
  if(target.dataset.pluginAction){const action=target.dataset.pluginAction;const id=target.dataset.id;if(action==='plugin-uninstall'){showModal('卸载插件','<p class="dialog-note">插件将先停止，再从当前安装中卸载。历史记录保留在业务服务中。</p><div class="actions"><button class="button danger" id="uninstall-go">确认卸载</button><button class="button" data-close-modal>取消</button></div>');$('#uninstall-go').onclick=async()=>{hideModal();await handleAction(action,{id});await navigate('plugins');};}else{await handleAction(action,{id});await navigate('plugins');}return;}
  if(target.dataset.config){const id=target.dataset.config;showModal('插件配置','<p class="dialog-note">填写插件支持的键值配置。值必须是字符串；服务返回实际应用状态。</p><form id="config-form"><label class="field">配置（JSON 对象）<textarea id="config-values" spellcheck="false">{\n  \n}</textarea></label><button class="button primary" type="submit">保存配置</button></form>');$('#config-form').onsubmit=async(event)=>{event.preventDefault();let values;try{values=JSON.parse($('#config-values').value);if(!values||Array.isArray(values)||typeof values!=='object'||Object.values(values).some((value)=>typeof value!=='string'))throw new Error();}catch{feedback('配置必须是字符串键值组成的 JSON 对象。','config_invalid',true);return;}hideModal();const result=await act('plugin-config',{id,values});if(result?.ok){feedback('配置已保存',result.data.plugin?.apply_state||result.data.apply_state||'请查看插件实际应用状态');await navigate('plugins');}};return;}
  if(target.dataset.action){await handleAction(target.dataset.action,target.dataset.account?{account_id:target.dataset.account}:{});}
});
$('#refresh').onclick=async()=>{
  const page = model.page;
  await refresh();
  if (page === 'models' && model.page === page) await model.refreshModelBindings?.();
  if (model.page === 'messages') await readMessages();
  if (model.page === 'personas') await personaAction('persona-list');
};
$('#open-panel').onclick=()=>invokeNative('open_destination',{destination:'panel'}).then((result)=>{if(!result.ok)feedback(result.message,result.code,true);}).catch((error)=>feedback('无法打开业务面板',String(error),true));
$('#modal-close').onclick=hideModal;
$('#modal').addEventListener('cancel',()=>{$('#modal-body').replaceChildren();});
setInterval(()=>{if(model.busy)$('#busy-elapsed').textContent=`${Math.floor((Date.now()-model.busyAt)/1000)} 秒`;},1000);
setInterval(()=>{if($('#modal').open&&$('#modal').dataset.kind==='qq-login'&&!model.busy)refresh(false);else if(model.page==='messages')readMessages('auto');else if(model.page==='qq'&&!model.busy&&!$('#modal').open)refresh(false);},5000);
setInterval(()=>{if(!model.busy&&!$('#modal').open&&!document.activeElement?.matches('input,textarea,select'))refresh(false);},15000);
async function shellTest(){
  const report={outcome:'failed',page_loaded:Boolean($('#content')&&$('.brand')),ipc_ready:false,status_received:false,invalid_action_rejected:false,errors:[]};
  try{const info=await invokeNative('shell_info');report.ipc_ready=typeof info.version==='string';const response=await invokeNative('product_action',{action:'status',payload:{}});report.status_received=response.ok===true&&typeof response.code==='string';const rejected=await invokeNative('product_action',{action:'sh',payload:{}});report.invalid_action_rejected=rejected.ok===false&&rejected.code==='action_not_allowed';if(report.page_loaded&&report.ipc_ready&&report.status_received&&report.invalid_action_rejected)report.outcome='passed';}catch{report.errors.push('local_ipc_failed');}
  await invokeNative('report_shell_test',{payload:report});
}
async function init(){
  if(window.__TAURI__?.event){await window.__TAURI__.event.listen('shutdown-progress',(event)=>{setBusy(event.payload);});await window.__TAURI__.event.listen('shutdown-error',(event)=>{setBusy(null);feedback(event.payload,'shutdown_failed',true);});}
  await refresh();
  if(window.__KIARABOT_SHELL_TEST__)await shellTest();
}
init().catch((error)=>feedback('界面初始化失败',String(error),true));
