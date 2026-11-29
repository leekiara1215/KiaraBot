'use strict';

const $ = (selector) => document.querySelector(selector);
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const names = {overview:'总览',qq:'QQ 接入',plugins:'插件',models:'模型服务',diagnostics:'诊断与日志',backup:'备份与设置'};
const actionNames = {status:'读取状态',install:'安装本机运行环境',start:'启动服务',stop:'停止服务',doctor:'运行环境检查',diagnostics:'导出诊断报告',backup:'创建备份',restore:'恢复备份','trust-ca':'信任本机证书','plugin-import':'安装插件','plugin-enable':'启动插件','plugin-disable':'停止插件','plugin-uninstall':'卸载插件','plugin-config':'保存插件配置','model-config':'保存模型配置','qq-detect':'检测 QQ 组件','qq-install':'下载并准备 QQ 组件','qq-start':'启动 QQ 登录','qq-stop':'停止 QQ 组件','qq-connect':'连接 QQ 账号','qq-status':'检查 QQ 状态','qq-login-view':'读取登录二维码','admin-password':'读取初始管理员密码','plugin-list':'读取插件状态'};
const builtinMeta = {'local-reply':{name:'固定回复',icon:'↩',description:'验证消息收发闭环，收到文本后发送确认回复。'},'ai-reply':{name:'AI 回复',icon:'✦',description:'通过模型网关回复消息，模型服务和密钥可稍后配置。'},reminder:{name:'定时提醒',icon:'◷',description:'通过任务调度服务创建提醒，并在到期时发送消息。'}};
const model = {page:'overview',info:null,status:null,qq:null,plugins:null,busy:false,busyAt:0,doctor:null,latestPath:null};
const invokeNative = (command,args={}) => {
  if (!window.__TAURI__?.core?.invoke) return Promise.reject(new Error('桌面连接不可用，请从 KiaraBot 应用打开此界面。'));
  return window.__TAURI__.core.invoke(command,args);
};
const button = (text,action,cls='',extra='') => `<button class="button ${cls}" data-action="${action}" ${extra}>${text}</button>`;
const badge = (text,tone='') => `<span class="badge ${tone}">${esc(text)}</span>`;
const heading = (title,subtitle,eyebrow,actions='') => `<div class="page-heading"><div><p class="eyebrow">${eyebrow}</p><h1>${title}</h1><p class="subtitle">${subtitle}</p></div><div class="actions">${actions}</div></div>`;
const dataList = (value) => `<details class="details"><summary>查看详细结果</summary><pre>${esc(JSON.stringify(value,null,2))}</pre></details>`;
const phaseNames = {not_installed:'尚未安装',preparing:'准备中',resources_verified:'资源已检查',secrets_ready:'密钥已准备',cluster_ready:'数据库已准备',databases_ready:'数据结构已初始化',identity_ready:'身份已初始化',published:'配置已发布',complete:'安装完成',blocked:'安装受阻',unknown_outcome:'需要检查上次操作'};
const qqNames = {not_installed:'尚未准备',stopped:'已停止',starting:'正在启动',awaiting_login:'等待扫码',online:'已登录',failed:'需要处理'};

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
  if(model.busy)return;
  try {
    model.info=await invokeNative('shell_info');
    if(model.info.operation) return;
    const result=await invokeNative('product_action',{action:'status',payload:{}});
    if(result.ok) {
      model.status=result.data;
      $('#live-state').textContent=model.status.running?'服务运行中':model.status.installed?'服务已停止':'待首次安装';
      $('#updated-at').textContent=`最后检查 ${new Date().toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',second:'2-digit'})}`;
    } else {
      model.status=null;
      $('#live-state').textContent='状态不可用';
      feedback(result.message||'无法读取安装状态',result.code,true);
    }
    $('#version').textContent=`v${model.info.version}`;
    if(render||(model.page==='overview'&&model.status?.installed&&!document.activeElement?.matches('input,textarea,select')))renderPage();
  }catch(error){feedback('无法连接桌面运行环境',String(error?.message||error),true);renderPage();}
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
  html+=`<div class="stats"><article class="stat"><span class="stat-icon">◈</span><div><p class="stat-label">服务状态</p><p class="stat-value">${status?`${ready} / ${services.length||5} 就绪`:'尚未确认'}</p></div></article><article class="stat"><span class="stat-icon">⌁</span><div><p class="stat-label">QQ 账号</p><p class="stat-value">${status?.qq?'已配置连接':'等待接入'}</p></div></article><article class="stat"><span class="stat-icon">◇</span><div><p class="stat-label">已安装插件</p><p class="stat-value">${status?`${activePlugins.length} 个插件`:'尚未确认'}</p></div></article></div>`;
  html+=`<div class="section-heading"><h2>服务组件</h2><span>状态来自本机健康检查</span></div><section class="services">${serviceCard('identity','身份服务','会话、凭据与访问授权')}${serviceCard('runtime','运行时','消息处理与插件调度')}${serviceCard('scheduler','任务调度','定时任务与可靠触发')}${serviceCard('model','模型网关','统一模型调用与用量')}${serviceCard('control','控制服务','管理界面与业务接口')}<article class="service"><div class="service-top"><h3>插件宿主</h3>${badge(status?.host?.running?'已启动':activePlugins.length?'等待启动':'按需启动',status?.host?.running?'ok':'')}</div><p>独立进程管理插件生命周期</p></article></section>`;
  html+=`<div class="section-heading"><h2>接下来，你可以</h2><span>按需启用，随时调整</span></div><div class="steps"><article class="step"><span class="step-number">1</span><div><h3>接入 QQ 账号</h3><p>准备连接组件，完成扫码登录。</p><button class="button ghost" data-page="qq">前往接入 →</button></div></article><article class="step"><span class="step-number">2</span><div><h3>装上第一个插件</h3><p>从固定回复开始，验证消息流程。</p><button class="button ghost" data-page="plugins">浏览插件 →</button></div></article><article class="step"><span class="step-number">3</span><div><h3>连接模型服务</h3><p>填写模型配置，启用 AI 回复。</p><button class="button ghost" data-page="models">配置模型 →</button></div></article></div>`;
  return html;
}
function renderQQ() {
  const qq=model.qq;
  const state=qq?.state;
  return heading('接入你的 QQ','登录由你完成，连接与运行状态由工作台照看。','CONNECT YOUR ACCOUNT',button('刷新连接状态','qq-status'))+
    `<div class="two-column"><section class="card"><div class="card-title"><h2>本机 QQ 组件</h2>${badge(qqNames[state]||'尚未检测',state==='online'?'ok':state==='failed'?'bad':state==='awaiting_login'?'warn':'')}</div><p>检测已有组件；缺失时联网下载到 KiaraBot 的私有环境。不会覆盖你的日常 QQ 安装。</p><div class="note">首次下载需要网络和一定时间。NapCat 使用固定版本社区归档并校验内容。请先安装并启动本机服务，再完成 QQ 接入。</div><div class="actions">${button('检测组件','qq-detect')}${button('下载 / 准备组件','qq-install','primary')}</div><hr class="divider"><h3>登录与连接</h3><ol class="checklist"><li>启动 QQ 组件，等待登录页面就绪。</li><li>显示二维码，用手机 QQ 扫码并完成验证。</li><li>确认已登录后，点击连接账号。</li></ol><div class="actions">${button('启动登录','qq-start')}${button('显示二维码','qq-login-view')}${button('连接已登录账号','qq-connect','primary')}</div><div class="actions wide-actions"><button class="button ghost" data-open="qq">打开 QQ 管理页面 ↗</button>${button('停止组件','qq-stop','ghost')}</div>${qq?.code?`<div class="note warn">${esc(qq.code)}${qq.message?`<br>${esc(qq.message)}`:''}</div>`:''}${qq?dataList(qq):''}</section><section class="card"><div class="card-title"><h2>连接已有 OneBot</h2>${badge('可替换适配器')}</div><p>已有兼容的 OneBot V11 服务时，可直接填写连接信息。连接测试不会主动发送聊天消息。</p><form id="qq-form"><label class="field">机器人 QQ 号码<input name="account_id" inputmode="numeric" pattern="[0-9]+" placeholder="输入已登录的 QQ 号码" required></label><label class="field">WebSocket 地址<input name="ws_url" type="url" placeholder="ws://127.0.0.1:3001" required><small>地址由你的 OneBot 服务提供。</small></label><label class="field">访问令牌<input name="token" type="password" autocomplete="off" placeholder="填写 OneBot Access Token"><small>提交后清空，只保存在本机私有配置。</small></label><button class="button primary" type="submit">保存并连接</button></form></section></div><section class="card"><h3>如何验证消息闭环</h3><p class="subtitle">启用「固定回复」插件后，从另一个 QQ 账号向机器人发送一条测试消息。若未收到回复，先检查 QQ 登录状态、适配器连接与插件运行状态，再到「诊断与日志」导出报告。</p><div class="note">真实 QQ 的登录、风控验证与最终收发测试由你执行。页面会区分“已配置”“已登录”和“已连接”，不会以进程启动代替真实消息验收。</div></section>`;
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
function renderModels() {
  return heading('为机器人，接入智能。','模型可随时更换。未配置时，固定回复与其他功能仍可使用。','MODEL CONNECTIONS')+
    `<div class="two-column"><section class="card"><div class="card-title"><h2>OpenAI 兼容服务</h2>${badge('自定义 Provider')}</div><form id="model-form"><label class="field">显示名称<input name="name" placeholder="例如：我的聊天模型" required maxlength="100"></label><label class="field">接口地址<input name="base_url" type="url" placeholder="https://api.example.com/v1" required><small>填写模型服务提供商提供的兼容接口地址。</small></label><label class="field">模型标识<input name="model" placeholder="服务提供商的模型 ID" required></label><label class="field">API Key<input name="api_key" type="password" autocomplete="off" placeholder="输入密钥，保存后不回显" required></label><button class="button primary" type="submit">保存模型配置</button></form></section><section class="card"><span class="empty-icon">✦</span><h2>让智能保持可控</h2><p class="subtitle">模型调用统一经过本机模型网关，插件只通过 SDK 使用能力。</p><ul class="checklist"><li>密钥在本机加密保存，不进入日志和诊断报告。</li><li>更换模型不需要修改插件与消息适配器。</li><li>保存配置不会发起付费模型测试。</li><li>安装 AI 回复插件后，选择对应模型并发送测试消息验证。</li></ul><div class="note warn">实际调用费用和可用模型由服务提供商决定。本次真实模型验证由你完成。</div><button class="button" data-open="panel">在业务面板管理模型 ↗</button></section></div>`;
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
  $('#breadcrumb').textContent=names[model.page];
  document.querySelectorAll('.nav').forEach((item)=>{item.classList.toggle('active',item.dataset.page===model.page);item.setAttribute('aria-current',item.dataset.page===model.page?'page':'false');});
  const renderer={overview:renderOverview,qq:renderQQ,plugins:renderPlugins,models:renderModels,diagnostics:renderDiagnostics,backup:renderBackup}[model.page];
  $('#content').innerHTML=renderer();
  wireForms();
  if(model.busy)document.querySelectorAll('#content button[type=submit], [data-action], [data-builtin], [data-plugin-action], [data-open], [data-pick]').forEach((element)=>{element.disabled=true;});
}
function showModal(title,html) {
  $('#modal-title').textContent=title;
  $('#modal-body').innerHTML=html;
  $('#modal').showModal();
}
function hideModal() {$('#modal').close();$('#modal-body').replaceChildren();}
async function navigate(page) {
  if(!names[page])return;
  model.page=page;renderPage();
  if(page==='plugins'&&!model.busy){const result=await act('plugin-list',{}, {quiet:true,noRefresh:true});if(result?.ok){model.plugins=result.data;renderPage();}}
}
function wireForms(){
  $('#install-form')?.addEventListener('submit',async(event)=>{event.preventDefault();const password=$('#install-password').value;const retry=$('#retry-blocked');if(retry&&!retry.checked){feedback('请先查看诊断，并确认允许核对未完成的安装。','install_blocked',true);return;}const payload={};if(password)payload.password=password;if(retry)payload.retry_blocked=true;$('#install-password').value='';const result=await act('install',payload);if(result?.ok)feedback('本机环境已安装。点击“启动服务”继续。');});
  $('#qq-form')?.addEventListener('submit',async(event)=>{event.preventDefault();const payload=Object.fromEntries(new FormData(event.target));event.target.elements.token.value='';await act('qq-connect',payload);});
  $('#model-form')?.addEventListener('submit',async(event)=>{event.preventDefault();const payload=Object.fromEntries(new FormData(event.target));event.target.elements.api_key.value='';const result=await act('model-config',payload);if(result?.ok)feedback('模型配置已保存。实际调用可在启用 AI 插件后验证。');});
}
async function handleAction(action,payload={}) {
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
    showModal('扫码登录 QQ',`<p class="dialog-note">使用手机 QQ 扫码并完成验证。关闭后返回接入页，刷新状态再连接账号。</p>${qr}${data.webui_password?`<p class="dialog-note">QQ 管理页面密码（仅本机显示）</p><code class="password-display">${esc(data.webui_password)}</code>`:''}<div class="actions"><button class="button" data-open="qq">打开管理页面 ↗</button><button class="button primary" data-close-modal>完成</button></div>`);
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
  if(target.dataset.page){await navigate(target.dataset.page);return;}
  if(target.dataset.scroll){document.getElementById(target.dataset.scroll)?.scrollIntoView({behavior:'smooth'});return;}
  if(target.dataset.open){const result=await invokeNative('open_destination',{destination:target.dataset.open}).catch((error)=>({ok:false,message:String(error)}));if(!result.ok)feedback(result.message||'无法打开页面',result.code,true);return;}
  if(target.dataset.pick){await pickFile(target.dataset.pick);return;}
  if(target.dataset.builtin){await handleAction('plugin-import',{builtin:target.dataset.builtin});model.plugins=null;await navigate('plugins');return;}
  if(target.dataset.pluginAction){const action=target.dataset.pluginAction;const id=target.dataset.id;if(action==='plugin-uninstall'){showModal('卸载插件','<p class="dialog-note">插件将先停止，再从当前安装中卸载。历史记录保留在业务服务中。</p><div class="actions"><button class="button danger" id="uninstall-go">确认卸载</button><button class="button" data-close-modal>取消</button></div>');$('#uninstall-go').onclick=async()=>{hideModal();await handleAction(action,{id});await navigate('plugins');};}else{await handleAction(action,{id});await navigate('plugins');}return;}
  if(target.dataset.config){const id=target.dataset.config;showModal('插件配置','<p class="dialog-note">填写插件支持的键值配置。值必须是字符串；服务返回实际应用状态。</p><form id="config-form"><label class="field">配置（JSON 对象）<textarea id="config-values" spellcheck="false">{\n  \n}</textarea></label><button class="button primary" type="submit">保存配置</button></form>');$('#config-form').onsubmit=async(event)=>{event.preventDefault();let values;try{values=JSON.parse($('#config-values').value);if(!values||Array.isArray(values)||typeof values!=='object'||Object.values(values).some((value)=>typeof value!=='string'))throw new Error();}catch{feedback('配置必须是字符串键值组成的 JSON 对象。','config_invalid',true);return;}hideModal();const result=await act('plugin-config',{id,values});if(result?.ok){feedback('配置已保存',result.data.plugin?.apply_state||result.data.apply_state||'请查看插件实际应用状态');await navigate('plugins');}};return;}
  if(target.dataset.action){await handleAction(target.dataset.action);}
});
$('#refresh').onclick=()=>refresh();
$('#open-panel').onclick=()=>invokeNative('open_destination',{destination:'panel'}).then((result)=>{if(!result.ok)feedback(result.message,result.code,true);}).catch((error)=>feedback('无法打开业务面板',String(error),true));
$('#modal-close').onclick=hideModal;
$('#modal').addEventListener('cancel',()=>{$('#modal-body').replaceChildren();});
setInterval(()=>{if(model.busy)$('#busy-elapsed').textContent=`${Math.floor((Date.now()-model.busyAt)/1000)} 秒`;},1000);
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
