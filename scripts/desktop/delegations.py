#!/usr/bin/env python3
"""Refresh narrow, short-lived parent proofs using the official deployment tool.

Credentials travel only in process memory and sealed 0600 files. This fixed worker
is an outer operations component; it does not supervise or execute plugin code.
"""
import argparse
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import layout as lm
import messaging
import services
import process_identity
import reply_context

_REFRESHERS = {}


def load_refresher(layout):
    key = str(layout.repo_root.resolve())
    if key in _REFRESHERS:
        return _REFRESHERS[key]
    directory = layout.repo_root / 'scripts' / 'deploy'
    sys.path.insert(0, str(directory))
    for directory in (layout.repo_root / 'sdk/python/src', layout.repo_root / 'sdk/python/build/generated'):
        sys.path.insert(0, str(directory))
    # Desktop's historical kiarabot.py CLI must not shadow the generated namespace.
    import types
    namespace = types.ModuleType('kiarabot')
    namespace.__path__ = [str(layout.repo_root / 'sdk/python/build/generated/kiarabot')]
    sys.modules['kiarabot'] = namespace
    loader = importlib.machinery.SourceFileLoader('desktop_delegation_refresher', str(layout.repo_root / 'scripts/deploy/instance-delegation-refresh'))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    _REFRESHERS[key] = module
    return module


def refresh_scope(refresher, client, config, kind, permissions, model_id):
    token = client.token()
    try:
        refresher._refresh(config, token, kind, permissions, model_id)
    except refresher.sealed_delegation.SealedDelegationError as error:
        if str(error) != 'identity_UNAUTHENTICATED':
            raise
        refresher._refresh(config, client.token(rejected=token), kind, permissions, model_id)


def refresh(layout):
    document = lm.read_private_json(layout.config_dir / 'desktop-product.json', required=False) or {}
    items = [item for item in document.get('plugins', []) if not item.get('uninstalled') and not item.get('delete_operation') and item.get('desired') == 'DESIRED_RUNNING']
    selected = []
    for item in items:
        manifest = lm.read_private_json(Path(item['root']) / 'plugin.json')
        permissions = manifest.get('permissions', [])
        if 'task.schedule' in permissions or ('model.chat' in permissions and document.get('model_id')):
            selected.append((item, permissions))
    if not selected:
        return 0
    refresher = load_refresher(layout)
    client = messaging.ControlClient(messaging.Installation(layout.data_dir), share_session=True)
    output = layout.data_dir / 'delegations'
    lm.ensure_private_directory(output)
    count = 0
    for item, permissions in selected:
        config = {'identity_endpoint': 'localhost:%d' % layout.load_endpoints()['ports']['identity_grpc'],
                  'ca_file': str(layout.tls('ca.pem')),
                  'control_certificate_file': str(layout.tls('control.pem')),
                  'control_private_key_file': str(layout.tls('control.key')),
                  'instance_id': item['instance_id'], 'installation_id': item['id'],
                  'output_dir': str(output)}
        if 'task.schedule' in permissions:
            refresh_scope(refresher, client, config, 'task',
                          [name for name in ('task.schedule', 'task.read') if name in permissions], None)
            count += 1
        if 'model.chat' in permissions and document.get('model_id'):
            refresh_scope(refresher, client, config, 'model', ['model.chat'], document['model_id'])
            count += 1
    return count


def resource_state(layout, client, instance_id):
    """Use public gRPC while Control's generic GET state route is not implemented."""
    refresher = load_refresher(layout)
    import grpc
    import uuid
    from google.protobuf.timestamp_pb2 import Timestamp
    from google.protobuf.json_format import MessageToDict
    from kiarabot.v1 import identity_pb2, identity_pb2_grpc, runtime_pb2, runtime_pb2_grpc, platform_pb2, policy_pb2
    certificate = layout.tls('control.pem').read_bytes()
    credentials = grpc.ssl_channel_credentials(root_certificates=layout.tls('ca.pem').read_bytes(),
        private_key=layout.tls('control.key').read_bytes(), certificate_chain=certificate)
    def context(delegation=''):
        deadline = Timestamp(); deadline.FromNanoseconds(int((time.time() + 10) * 1e9))
        return platform_pb2.RequestContext(request_id=str(uuid.uuid4()), trace_id=str(uuid.uuid4()),
            idempotency_key=str(uuid.uuid4()), deadline=deadline, delegation=delegation)
    resource = platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTANCE, id=instance_id)
    ports = layout.load_endpoints()['ports']
    with grpc.secure_channel('localhost:%d' % ports['identity_grpc'], credentials) as connection:
        proof = identity_pb2_grpc.IdentityServiceStub(connection).IssueDelegation(
            identity_pb2.IdentityIssueDelegationRequest(context=context(), subject_proof=client.token(),
                audience='runtime', scope=platform_pb2.ResourceScope(resources=[resource]),
                permissions=[policy_pb2.PERMISSION_RESOURCE_READ],
                client_certificate_sha256=refresher._fingerprint(certificate)), timeout=10).delegation.proof
    with grpc.secure_channel('localhost:%d' % ports['runtime_grpc'], credentials) as connection:
        reply = runtime_pb2_grpc.RuntimeServiceStub(connection).GetResourceState(
            runtime_pb2.RuntimeGetResourceStateRequest(context=context(proof), resource=resource), timeout=10)
        return MessageToDict(reply.state, preserving_proto_field_name=True)


def interpreter(layout):
    return layout.python if layout.python.is_file() else Path(sys.executable)


def owned(layout, record):
    pid = record.get('pid')
    if not pid or not process_identity.matches(pid, record, interpreter(layout), str(Path(__file__).resolve())):
        return False
    arguments = services.process_arguments(pid)
    try:
        return arguments[arguments.index('--data-dir') + 1] == str(layout.data_dir)
    except (ValueError, IndexError, TypeError):
        return False


def status(layout):
    record = lm.read_private_json(layout.run_dir / 'delegations.json', required=False) or {}
    health = lm.read_private_json(layout.run_dir / 'delegations-health.json', required=False) or {}
    running = owned(layout, record)
    return {'running': running, 'ready': running and not health.get('error') and
            time.time() - health.get('last_success', 0) < 50,
            'last_success': health.get('last_success'), 'error': health.get('error')}


def stop(layout):
    path = layout.run_dir / 'delegations.json'
    record = lm.read_private_json(path, required=False) or {}
    pid = record.get('pid')
    if pid and services.process_alive(pid):
        if not owned(layout, record):
            raise lm.LayoutError('process_not_owned', 'Delegation worker PID identity changed')
        services.stop_pid(pid, layout, 'delegations', record)
    path.unlink(missing_ok=True)
    return {'stopped': True}


def start(layout):
    path = layout.run_dir / 'delegations.json'
    record = lm.read_private_json(path, required=False) or {}
    # Provisioning changes authorization versions; refresh before returning even
    # when an existing worker is alive, so the first user message has current proof.
    refresh(layout)
    lm.write_private_json(layout.run_dir / 'delegations-health.json', {'last_success': time.time()})
    if owned(layout, record):
        return status(layout)
    log = layout.logs_dir / 'delegations.log'
    descriptor = os.open(log, os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, 'ab') as stream:
        process = subprocess.Popen([str(interpreter(layout)), "-B", "-s", str(Path(__file__).resolve()), '--data-dir', str(layout.data_dir)],
            stdin=subprocess.DEVNULL, stdout=stream, stderr=stream, start_new_session=True,
            env={key: value for key, value in os.environ.items()
                 if not key.startswith(('PYTHON', 'PG', 'DYLD_', 'LD_'))})
    lm.write_private_json(path, {'pid': process.pid, 'binary': str(interpreter(layout)),
                                'pid_start_unix': services.process_start_unix(process.pid)})
    time.sleep(.2)
    if process.poll() is not None:
        raise lm.LayoutError('delegation_worker_exited', 'Delegation refresher exited during startup')
    return status(layout)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', required=True)
    args = parser.parse_args()
    layout = lm.Layout(data_dir=args.data_dir)
    running = True
    def shutdown(*_):
        nonlocal running
        running = False
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    with reply_context.serve(layout):
        while running:
            try:
                refresh(layout)
                lm.write_private_json(layout.run_dir / 'delegations-health.json', {'last_success': time.time()})
            except Exception as error:
                # Stable type only: token/provider text never enters the log.
                print('delegation_refresh_failed type=' + type(error).__name__, flush=True)
                previous = lm.read_private_json(layout.run_dir / 'delegations-health.json', required=False) or {}
                previous['error'] = type(error).__name__
                lm.write_private_json(layout.run_dir / 'delegations-health.json', previous)
            for _ in range(200):
                if not running:
                    break
                time.sleep(.1)


if __name__ == '__main__':
    main()
