"""Opt-in local provider/OneBot acceptance against real Core, SDK and managed Host.

Requires the native build and locked Adapter Python. Creates only a marked, isolated
instance; never point this harness at a personal deployment. No SQL or external model.
"""
import argparse
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import time

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--data-dir',type=Path,required=True)
parser.add_argument('--port-base',type=int,default=57100)
parser.add_argument('--report',type=Path,required=True)
parser.add_argument('--resource-root',type=Path)
mode=parser.add_mutually_exclusive_group()
mode.add_argument('--account-context',action='store_true')
mode.add_argument('--reply-routing',action='store_true')
mode.add_argument('--continuous-reply',action='store_true')
arguments=parser.parse_args()
resource_root=(arguments.resource_root or Path(__file__).resolve().parents[3]).resolve()
directory=resource_root/'scripts/desktop'
if not (directory/'product.py').is_file():
    parser.error('resource-root does not contain scripts/desktop/product.py')
sys.path.insert(0,str(directory))
import chain, config, layout, product
for module in (chain,config,layout,product):
    if Path(module.__file__).resolve().parent != directory:
        raise RuntimeError('Module did not load from selected runtime: '+module.__name__)
DATA=arguments.data_dir
REPORT=arguments.report
if not DATA.is_absolute() or not REPORT.is_absolute():
    parser.error('data-dir and report must be absolute paths')
if not 1024 <= arguments.port_base <= 65000:
    parser.error('port-base must be between 1024 and 65000')
marker=DATA/'feature-test.json'
if DATA.exists() and any(DATA.iterdir()) and not marker.is_file():
    parser.error('refusing an existing instance that was not created by this harness')
seen=[]
SILENCE_PROMPT = '这个话题就先说到这。'
MULTIPART_PROMPT = '请分别发三条简短消息。'
EXPECTED_PARTS = ['先发一句。', '接着发第二句。', '最后发第三句。']
INITIAL_PROMPT = '周六想去杭州，怎么安排？'
ADDED_PROMPT = '只有半天。另外帮我写一句生日祝福。'
REVISED_PARTS = ['半天可以逛西湖。', '生日快乐，愿你天天开心。']


class Provider(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_POST(self):
        body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        assert self.path=='/v1/chat/completions'
        assert self.headers['Authorization']=='Bearer local-fixture-key'
        assert body['model'] in ('fixture-model','fixture-model-second')
        seen.append(body)
        prompt = body['messages'][-1]['content']
        content = {
            SILENCE_PROMPT: '[[KIARABOT_NO_REPLY]]',
            MULTIPART_PROMPT: ('好，那我分三条发：\n\n第一条，' + EXPECTED_PARTS[0]
                               + '\n\n第二条，' + EXPECTED_PARTS[1] + '\n第三条，' + EXPECTED_PARTS[2]),
            INITIAL_PROMPT: '旧版全天路线。' * 12,
            INITIAL_PROMPT + '\n' + ADDED_PROMPT: '\n\n'.join(REVISED_PARTS),
        }.get(prompt, 'AI_LOCAL_SUCCESS')
        answer={'id':'local-'+str(len(seen)),'choices':[{'message':{'role':'assistant','content':content},'finish_reason':'stop'}],'usage':{'prompt_tokens':5,'completion_tokens':3}}
        encoded=json.dumps(answer).encode()
        self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(encoded)));self.end_headers();self.wfile.write(encoded)

def wait_reply(fake, fragment, seconds=60):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        for call in fake.action_calls():
            if fragment in json.dumps((call.get('params') or {}).get('message'),ensure_ascii=False):
                return call
        time.sleep(.2)
    raise AssertionError('reply_not_observed:'+fragment)

def wait_count(fake, count, seconds=60):
    until=time.monotonic()+seconds
    while time.monotonic()<until:
        if len(fake.action_calls())>=count:
            return
        time.sleep(.1)
    raise AssertionError('reply_not_observed:account_context')


def private_message(message_id, text):
    event=chain.message_event(message_id,text)
    event.update(message_type='private',sub_type='friend')
    event.pop('group_id')
    return event


def check_reply_routing(fake, message_id):
    for offset, prompt in enumerate(['是的', SILENCE_PROMPT]):
        assert fake.send_event(private_message(message_id + offset, prompt)) > 0
    wait_model_calls(1)
    # Allow the quiet round to persist its silent context before starting a new round.
    time.sleep(7)
    assert fake.send_event(private_message(message_id + 2, MULTIPART_PROMPT)) > 0
    wait_count(fake, 3, 70)
    calls = fake.action_calls()
    assert [body['messages'][-1]['content'] for body in seen] == [SILENCE_PROMPT, MULTIPART_PROMPT]
    messages = seen[1]['messages']
    assert [entry for entry in messages if entry['content'] == SILENCE_PROMPT] == [
        {'role': 'user', 'content': SILENCE_PROMPT}]
    assert len(calls) == 3
    for call, expected in zip(calls, EXPECTED_PARTS):
        text = json.dumps(call['params']['message'], ensure_ascii=False)
        assert [part for part in EXPECTED_PARTS if part in text] == [expected]
        assert not any(marker in text for marker in ('分三条发', '第一条，', '第二条，', '第三条，'))
    return ['trivial_acknowledgement_skips_model', 'model_can_decline_reply',
            'silence_preserves_incoming_context', 'short_paragraphs_reach_onebot_as_three_sends']


def wait_model_calls(count):
    until = time.monotonic() + 30
    while time.monotonic() < until:
        if len(seen) >= count:
            return
        time.sleep(.1)
    raise AssertionError('reply_not_observed:model_request')


def check_continuous_reply(fake, message_id):
    assert fake.send_event(private_message(message_id, INITIAL_PROMPT)) > 0
    wait_model_calls(1)
    assert fake.send_event(private_message(message_id + 1, ADDED_PROMPT)) > 0
    wait_count(fake, 2, 70)
    assert [body['messages'][-1]['content'] for body in seen] == [
        INITIAL_PROMPT, INITIAL_PROMPT + '\n' + ADDED_PROMPT]
    calls = fake.action_calls()
    assert len(calls) == 2
    for call, expected in zip(calls, REVISED_PARTS):
        assert expected in json.dumps(call['params']['message'], ensure_ascii=False)
    return ['incoming_message_revises_unsent_reply', 'two_topics_are_sent_separately']


def check_context(p,fake,message_id):
    account=chain.FAKE_SELF_ID
    scope={'account_id':account}
    state=p.dispatch('persona-list',scope)
    default=state['items'][0]
    state=p.dispatch('persona-save',dict(scope,persona_id=default['id'],revision=default['revision'],
                                        fields={'name':'内测角色','description':'PERSONA_E2E'}))
    draft=state['items'][0]
    p.dispatch('persona-select',dict(scope,persona_id=draft['id'],revision=draft['revision']))
    assert fake.send_event(private_message(message_id,'请以后叫我小林。'))>0
    wait_count(fake,1)
    assert len(seen)==1 and seen[0]['messages'][0]['role']=='system'
    assert 'PERSONA_E2E' in seen[0]['messages'][0]['content']
    until=time.monotonic()+5
    while time.monotonic()<until:
        state=p.registry()['qq_accounts'][account]
        import reply_context
        context=reply_context.ReplyContext(p.layout).handle({
            'operation':'prepare','account':state['resource_id'],'kind':'PRIVATE',
            'conversation':str(chain.TRIAL_USER_ID),'prompt':'我叫什么名字？'})
        if '小林' in json.dumps(context,ensure_ascii=False):
            break
        time.sleep(.1)
    else:
        raise AssertionError('reply_not_observed:memory')
    model_id=p.registry()['model_id']
    before=p.read_model_configuration(model_id)
    p.model_switch({'model':'fixture-model-second','expected_version':before['config']['version']})
    after=p.read_model_configuration(model_id)
    assert after['secret_version']==before['secret_version']
    assert after['config']['max_concurrency']==before['config']['max_concurrency']
    assert len(seen)==1
    assert fake.send_event(private_message(message_id+1,'我叫什么名字？'))>0
    wait_count(fake,2)
    assert len(seen)==2 and seen[1]['model']=='fixture-model-second'
    assert any('称呼：小林' in item['content'] for item in seen[1]['messages'])
    p.stop({})
    p.start({})
    assert p.reply_mode_status()['ready'] and p.qq_connection(p.registry()['qq_accounts'][account])['connected']
    assert fake.send_event(private_message(message_id+2,'我叫什么名字？'))>0
    wait_count(fake,3)
    assert len(seen)==3 and seen[2]['model']=='fixture-model-second'
    messages=seen[2]['messages']
    assert 'PERSONA_E2E' in messages[0]['content']
    assert any('称呼：小林' in item['content'] for item in messages)
    assert len(messages)<=7
    return ['persona_applied_to_provider','memory_written_without_model_call','hot_model_switch_keeps_memory',
            'second_model_and_restart_keep_persona_and_memory','bounded_provider_context']


def failure_code(error):
    message=str(error)
    if isinstance(error,AssertionError) and message.startswith(('event_not_sent','duplicate_event_not_sent','reminder_event_not_sent','status_event_not_sent','reply_not_observed:')):
        return message[:200]
    return str(getattr(error,'code',type(error).__name__))[:200]

def stage(value): print('phase='+value,flush=True)

server=ThreadingHTTPServer(('127.0.0.1',0),Provider)
threading.Thread(target=server.serve_forever,daemon=True).start()
p=product.Product(layout.Layout(data_dir=DATA));fake=None
report={'ok':False,'checks':[],'feature_errors':{},'resource_root':str(resource_root)}
try:
    stage('install')
    p.layout.ensure()
    layout.write_private_json(marker,{'purpose':'local-provider-and-onebot-acceptance'})
    if not p.layout.endpoints_file.exists():
        ports=layout.allocate_ports(preferred={name:arguments.port_base+i for i,name in enumerate(layout.DEFAULT_PORTS)})
        config.ensure_endpoints(p.layout,reserved_ports=ports)
    if not p.status()['installed']: p.install({})
    stage('start');p.start({})
    stage('default-reply');p.import_plugin({'builtin':'local-reply'})
    stage('model-config')
    model_options={'name':'beta-local-model','base_url':'http://127.0.0.1:%d/v1'%server.server_port,'model':'fixture-model','api_key':'local-fixture-key'}
    model=p.model_config(model_options)
    assert model['configured'];assert not seen
    assert model['reply_mode']['mode']=='ai' and model['reply_mode']['ready']
    assert all(row['desired']=='DESIRED_STOPPED' for row in p.registry()['plugins'] if row['plugin_type_id']=='local-reply')
    report['checks'].append('model_configuration_without_provider_call')
    report['checks'].append('ai_takeover_disables_fixed_reply')
    stage('import-ai');ai=p.import_plugin({'builtin':'ai-reply'})
    stage('import-reminder');rem=p.import_plugin({'builtin':'reminder'})
    token=p.layout.secret('fixture-onebot-token');layout.write_private_file(token,'local-onebot-fixture')
    fake=chain.FakeOneBot(token);port=fake.start()
    stage('connect-adapter')
    connection=p.connect_qq({'account_id':chain.FAKE_SELF_ID,'ws_url':'ws://127.0.0.1:%d'%port,'token':'local-onebot-fixture'})
    report['adapter_readiness']=connection.get('adapter',{}).get('readiness',{})
    report['onebot_connections']=fake.connections
    report['before_message']=[{'type':row['plugin_type_id'],'state':row.get('current',{}).get('state',{}),'code':row.get('code')} for row in p.plugin_list({})['plugins']]
    print('plugin_states='+json.dumps([{'type':row['type'],'registered':row['state'].get('registered'),'applied':row['state'].get('applied_config_version')} for row in report['before_message']]),flush=True)
    mid=int(time.time())
    if arguments.account_context:
        stage('account-context')
        report['checks'].extend(check_context(p,fake,mid))
    elif arguments.reply_routing:
        stage('reply-routing')
        report['checks'].extend(check_reply_routing(fake,mid))
    elif arguments.continuous_reply:
        stage('continuous-reply')
        report['checks'].extend(check_continuous_reply(fake,mid))
    else:
        try:
            stage('ai-message')
            event=chain.message_event(mid,'ordinary text integration check')
            assert fake.send_event(event)>0, 'event_not_sent_to_onebot_socket'
            wait_reply(fake,'AI_LOCAL_SUCCESS')
            assert len(seen)==1
            assert fake.send_event(event)>0, 'duplicate_event_not_sent'
            time.sleep(2);assert len(seen)==1
            assert len(fake.action_calls())==1
            report['checks'].extend(['real_model_provider_call','ai_plain_text_reply_action','no_duplicate_fixed_reply','duplicate_event_no_second_provider_call'])
        except Exception as error:
            report['feature_errors']['ai']=failure_code(error)
            stage('ai-failed')
        try:
            stage('reminder-message')
            assert fake.send_event(chain.message_event(mid+1,'/remind 5 REMINDER_LOCAL_SUCCESS'))>0, 'reminder_event_not_sent'
            scheduled=wait_reply(fake,'scheduled task ')
            scheduled_text=json.dumps(scheduled['params']['message'],ensure_ascii=False)
            task_id=re.search(r'scheduled task ([A-Za-z0-9._-]+)',scheduled_text).group(1)
            wait_reply(fake,'REMINDER_LOCAL_SUCCESS',50)
            report['checks'].extend(['scheduler_task_created','timer_event_reply_action'])
            # The approved production policy allows 3 group replies per 60 seconds.
            # AI + schedule acknowledgement + timer exhaust that window; wait rather
            # than changing the product policy merely to make this test faster.
            if len(fake.action_calls())>=3:
                stage('waiting-group-rate-limit-window')
                until=time.monotonic()+61
                while time.monotonic()<until:
                    time.sleep(max(0,min(1,until-time.monotonic())))
            stage('reminder-status')
            assert fake.send_event(chain.message_event(mid+2,'/remind status '+task_id))>0, 'status_event_not_sent'
            wait_reply(fake,'SCHEDULED_TASK_COMPLETED')
            report['checks'].append('scheduler_task_status')
        except Exception as error:
            report['feature_errors']['reminder']=failure_code(error)
            stage('reminder-failed')
    report['provider_calls']=len(seen)
    report['ok']=not report['feature_errors']
except Exception as error:
    report['provider_calls']=len(seen)
    report['action_types']=[call.get('action') for call in fake.action_calls()] if fake else []
    try:
        report['plugin_states']=[{'type':row['plugin_type_id'],'state':row.get('current',{}).get('state',{}),'code':row.get('code')} for row in p.plugin_list({})['plugins']]
    except Exception:pass
    report['error_type']=type(error).__name__;report['code']=str(getattr(error,'code',type(error).__name__))[:200]
    print('failure='+json.dumps({'code':report['code'],'provider_calls':len(seen)},ensure_ascii=False),flush=True)
    raise
finally:
    try:
        if hasattr(p,'plugin_failure_summaries'):
            report['plugin_failures']=p.plugin_failure_summaries()
    except Exception as error:
        report['diagnostic_error']=type(error).__name__
    stage('stop')
    try:p.stop({})
    except Exception as error:
        report['ok']=False
        report['cleanup_error']=str(getattr(error,'code',type(error).__name__))
    if fake:fake.stop()
    server.shutdown();server.server_close()
    layout.write_private_json(REPORT,report)
    print(json.dumps({'ok':report['ok'],'checks':report['checks'],'report':str(REPORT)},ensure_ascii=False),flush=True)

if not report['ok']:
    raise SystemExit(1)
