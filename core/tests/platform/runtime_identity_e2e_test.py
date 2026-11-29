#!/usr/bin/env python3
"""Real two-process Runtime<->Identity mTLS/PostgreSQL authorization end-to-end test.

Owned PG16.4 cluster, offline bootstrap enrollment of the Runtime platform peer, real Identity
and Runtime daemons with mTLS, a real Control-signed delegation and a real gRPC resource query.
Nothing here is a fake Identity server: every allow/deny decision crosses the production
Identity.CheckAuthorization path and every command crosses the production Runtime RPC surface.

Invoked only by infrastructure/postgres/tests/run_database_test.py with its owned cluster and the
compiled initializer/bootstrap/daemon binaries. No external DSN is accepted.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import select
import signal
import ssl
import subprocess
import sys
import time
import uuid

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'core/tests/platform'))
import identity_bootstrap_test as bootstrap_fixture  # noqa: E402

# Filled by the pre-bootstrap hook: administrator grant ids reused by the post-bootstrap scenario.
STATE = {}


def require(condition, stage):
    if not condition:
        raise RuntimeError('runtime identity e2e assertion: ' + stage)


def line(child, timeout=15):
    end = time.monotonic() + timeout
    value = b''
    while not value.endswith(b'\n'):
        remaining = max(0, end - time.monotonic())
        require(select.select([child.stdout], [], [], remaining)[0] != [],
                'daemon startup timeout')
        byte = os.read(child.stdout.fileno(), 1)
        require(bool(byte), 'daemon stopped before startup')
        value += byte
    return value.decode().strip()


def probe_ready(port):
    try:
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
        connection.request('GET', '/health/ready')
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return response.status == 200 and b'"state":"HEALTHY"' in body
    except (OSError, http.client.HTTPException):
        return False


def wait_ready(port, expected, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if probe_ready(port) == expected:
            return True
        time.sleep(0.1)
    return False


def _mint_platform_peer(root, enrolled, service, san):
    """Mint a test-only mTLS peer signed by the owned fixture CA for CheckAuthorization."""
    tls = root / 'bootstrap-tls'
    name = service
    extension = tls / f'{name}.ext'
    extension.write_text(f'subjectAltName=URI:{san}\nextendedKeyUsage=clientAuth\n'
                         'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n'
                         'subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n')
    key, csr, certificate = tls / f'{name}.key', tls / f'{name}.csr', tls / f'{name}.pem'
    commands = [
        ['req', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes',
         '-subj', f'/CN={service}', '-keyout', str(key), '-out', str(csr)],
        ['x509', '-req', '-in', str(csr), '-CA', str(tls / 'ca.pem'), '-CAkey',
         str(tls / 'ca.key'), '-CAcreateserial', '-days', '1', '-extfile', str(extension),
         '-out', str(certificate)],
    ]
    for arguments in commands:
        done = subprocess.run(['openssl', *arguments], cwd=tls, capture_output=True, timeout=10)
        require(done.returncode == 0, f'{service} peer certificate generation')
    key.chmod(0o600)
    principal, credential = str(uuid.uuid4()), str(uuid.uuid4())
    enrolled['platform_peers'].append({
        'service': service, 'principal_id': principal, 'credential_id': credential,
        'certificate_chain_file': str(certificate), 'san': san,
        'assignments': [{
            'assignment_id': str(uuid.uuid4()),
            'permissions': ['identity.authorization.check'],
            'scope': [{'kind': 'RESOURCE_PRINCIPAL', 'id': principal}]}]})


def prepare(root, enrolled):
    """Add the business grant the delegation will carry and Control's management grants."""
    _mint_platform_peer(root, enrolled, 'scheduler', 'spiffe://kiarabot/scheduler-test')
    _mint_platform_peer(root, enrolled, 'model', 'spiffe://kiarabot/model-test')
    account_id, admin = str(uuid.uuid4()), enrolled['administrator_id']
    instance_id, installation_id = str(uuid.uuid4()), str(uuid.uuid4())
    model_id = str(uuid.uuid4())
    manage_assignment = str(uuid.uuid4())
    instance_task_assignment = str(uuid.uuid4())
    installation_task_assignment = str(uuid.uuid4())
    model_assignment = str(uuid.uuid4())
    enrolled['administrator_assignments'].extend([
        {'assignment_id': manage_assignment, 'permissions': ['resource.manage'],
         'scope': [{'kind': 'RESOURCE_INSTANCE', 'id': instance_id}]},
        {'assignment_id': model_assignment, 'permissions': ['model.chat', 'model.call.inspect'],
         'scope': [{'kind': 'RESOURCE_MODEL', 'id': model_id}]},
        {'assignment_id': instance_task_assignment,
         'permissions': ['task.schedule', 'task.read'],
         'scope': [{'kind': 'RESOURCE_INSTANCE', 'id': instance_id}]},
        {'assignment_id': installation_task_assignment,
         'permissions': ['task.schedule', 'task.read'],
         'scope': [{'kind': 'RESOURCE_INSTALLATION', 'id': installation_id}]}])
    enrolled['control_assignments'].extend([
        {'assignment_id': str(uuid.uuid4()), 'permissions': ['identity.principal.manage'],
         'scope': [{'kind': 'RESOURCE_INSTANCE', 'id': instance_id}]},
        {'assignment_id': str(uuid.uuid4()), 'permissions': ['identity.assignment.manage'],
         'scope': [{'kind': 'RESOURCE_INSTANCE', 'id': instance_id}]},
        {'assignment_id': str(uuid.uuid4()), 'permissions': ['identity.assignment.manage'],
         'scope': [{'kind': 'RESOURCE_INSTALLATION', 'id': installation_id}]},
        {'assignment_id': str(uuid.uuid4()), 'permissions': ['identity.assignment.manage'],
         'scope': [{'kind': 'RESOURCE_MODEL', 'id': model_id}]}])
    # Exchange requires the actual Runtime delegator's own explicit issuance capability. Keep the
    # single bootstrap assignment (fixture asserts exactly one) and add the permission tuple.
    runtime_assignment = enrolled['platform_peers'][0]['assignments'][0]
    runtime_assignment['permissions'].append('identity.delegation.issue')
    enrolled['control_assignments'].extend([
        {'assignment_id': str(uuid.uuid4()),
         'permissions': ['identity.assignment.manage', 'identity.assignment.read',
                         'identity.invalidation.read'],
         'scope': [{'kind': 'RESOURCE_ACCOUNT', 'id': account_id}]},
        {'assignment_id': str(uuid.uuid4()),
         'permissions': ['identity.principal.manage', 'identity.assignment.read',
                         'identity.invalidation.read'],
         'scope': [{'kind': 'RESOURCE_PRINCIPAL', 'id': admin}]}])
    # v1.1 Host gate negative cases revoke the exact host.execute grant and Host credential
    # through the real Control management surface; Control therefore needs management authority
    # scoped to those Host resources (never a broader scope).
    for peer in enrolled['platform_peers']:
        if peer['service'] != 'host':
            continue
        enrolled['control_assignments'].append({
            'assignment_id': str(uuid.uuid4()),
            'permissions': ['identity.assignment.manage', 'identity.assignment.read',
                            'identity.principal.manage'],
            'scope': [{'kind': 'RESOURCE_HOST', 'id': peer['host_id']}]})
    # P14m: the delegated subject must hold the exact catalog-scope sensitive reads so a real
    # Control-issued runtime delegation for ListAudit/ListLogs is authorized by Identity.
    enrolled['administrator_assignments'].append({
        'assignment_id': str(uuid.uuid4()),
        'permissions': ['log.read', 'audit.read'],
        'scope': [{'kind': 'RESOURCE_CATALOG', 'id': 'control'}]})
    from runtime_catalog_management_e2e import prepare as prepare_catalogs
    if '--catalog-only' in sys.argv[9:]:
        prepare_catalogs(enrolled, installation_id, account_id)
    from runtime_instance_management_e2e import grant_existing_objects
    grant_existing_objects(enrolled, installation_id, instance_id)
    if '--exact-accounts' in sys.argv[9:]:
        import runtime_exact_accounts_test
        STATE['adapter'] = runtime_exact_accounts_test.prepare(enrolled, account_id)
    STATE.update(account_id=account_id, instance_id=instance_id,
                 installation_id=installation_id,
                 manage_assignment=manage_assignment,
                 instance_task_assignment=instance_task_assignment,
                 installation_task_assignment=installation_task_assignment,
                 model_id=model_id, model_assignment=model_assignment)



def identity_security_material(root):
    material = {}
    for name in ['token', 'request', 'receipt']:
        path = root / f'{name}.hex'
        path.write_text(secrets.token_hex(32) + '\n')
        path.chmod(0o600)
        material[name + '_key'] = {'id': name + '-v1', 'file': str(path)}
    private, public = root / 'delegation.key', root / 'delegation.pem'
    for arguments in [('genpkey', '-algorithm', 'ED25519', '-out', str(private)),
                      ('pkey', '-in', str(private), '-pubout', '-out', str(public))]:
        reply = subprocess.run(['openssl', *arguments], capture_output=True, timeout=5)
        require(reply.returncode == 0, 'delegation key generation failed')
    private.chmod(0o600)
    public.chmod(0o600)
    material.update(
        delegation_key={'id': 'delegation-v1', 'public_key_file': str(public),
                        'private_key_file': str(private)},
        issuer='identity-owned-e2e',
        clock={'trusted': True, 'maximum_known_skew_ms': 2000},
        verification={'catalog_id': str(uuid.uuid4()), 'version': 1, 'key_version': 1,
                      'valid_until_epoch_seconds': int(time.time()) + 3600})
    config = json.loads((root / 'identity.json').read_text())
    config['identity_security'] = material
    (root / 'identity.json').write_text(json.dumps(config))


def postgres(root, pg_bin, port, database='postgres'):
    environment = {
        'PGHOST': 'localhost', 'PGPORT': str(port), 'PGUSER': 'p03_admin',
        'PGDATABASE': database, 'PGPASSWORD': (root / 'password').read_text().strip(),
        'PGSSLMODE': 'verify-full', 'PGSSLROOTCERT': str(root / 'server.pem'),
        'PGCHANNELBINDING': 'require', 'PGCONNECT_TIMEOUT': '2'}
    return environment, pg_bin


def run_sql(environment, statement):
    reply = subprocess.run([str(environment[1] / 'psql'), '-X', '-qAt', '-v',
                            'ON_ERROR_STOP=1'], input=statement, text=True,
                           env=environment[0], capture_output=True, timeout=15)
    require(reply.returncode == 0, 'owned fixture SQL failed; diagnostics redacted')
    return reply.stdout.strip()


def runtime_database(root, pg_bin, port, initializer):
    migration, runtime = secrets.token_hex(32), secrets.token_hex(32)
    migration_file = root / 'password-p03_runtime_migration'
    runtime_file = root / 'password-p03_runtime_runtime'
    for path, value in [(migration_file, migration), (runtime_file, runtime)]:
        path.write_text(value + '\n')
        path.chmod(0o600)
    environment = postgres(root, pg_bin, port)
    constraints = ('LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION '
                   'NOBYPASSRLS')
    run_sql(environment,
            f"CREATE ROLE p03_runtime_migration {constraints} PASSWORD '{migration}';\n"
            f"CREATE ROLE p03_runtime_runtime {constraints} PASSWORD '{runtime}';\n"
            'CREATE DATABASE p03_runtime OWNER p03_runtime_migration;\n'
            'REVOKE ALL ON DATABASE p03_runtime FROM PUBLIC;\n'
            'GRANT CONNECT ON DATABASE p03_runtime TO p03_runtime_runtime;\n')
    initialized = subprocess.run(
        [initializer, '--initialize-empty', 'runtime', 'localhost', str(port), 'p03_runtime',
         'p03_runtime_migration', 'p03_runtime_runtime', str(root / 'server.pem'),
         str(migration_file)],
        capture_output=True, text=True, env={key: value for key, value in os.environ.items()
                                             if not key.startswith('PG')},
        timeout=20)
    require(initialized.returncode == 0, 'owned runtime initialization failed')
    runtime_db = {'host': 'localhost', 'port': int(port), 'name': 'p03_runtime',
                  'migration_role': 'p03_runtime_migration',
                  'runtime_role': 'p03_runtime_runtime',
                  'password_file': str(runtime_file),
                  'ca_file': str(root / 'server.pem')}
    return runtime_db, environment


def daemon(binary, config):
    child = subprocess.Popen([binary, '--config', str(config)], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
    state = dict((item.split('=', 1) for item in line(child).split()))
    return child, state


def timestamp(seconds=30):
    from google.protobuf.timestamp_pb2 import Timestamp
    value = Timestamp()
    value.FromNanoseconds(int((time.time() + seconds) * 1e9))
    return value


def activate_registered_principal(stub, registered, identity_database):
    """Exercise official activation; inspect, never synthesize, its initial watermark."""
    from kiarabot.v1 import identity_pb2
    principal = registered.principal.principal_id
    require(bool(principal), 'instance principal registration')
    rows = run_sql(identity_database,
                   "SELECT count(*) FROM kiarabot.authorizations WHERE subject='" +
                   principal + "' AND version=1 AND NOT invalidation_dirty;")
    require(rows.strip() == '1', 'registration atomically initialized empty authorization version')
    delivery = stub.RotateCredential(identity_pb2.IdentityRotateCredentialRequest(
        context=context(), credential_id=registered.initial_credential.credential_id,
        expected_version=registered.initial_credential.version), timeout=10).delivery
    require(delivery.version == registered.initial_credential.version + 1 and delivery.new_secret,
            'official instance principal activation')
    delivery.ClearField('new_secret')
    return principal


def context(seconds=30, delegation=''):
    from kiarabot.v1 import platform_pb2
    value = platform_pb2.RequestContext(
        request_id=str(uuid.uuid4()), trace_id=str(uuid.uuid4()), deadline=timestamp(seconds),
        idempotency_key=str(uuid.uuid4()))
    if delegation:
        value.delegation = delegation
    return value


def channel(endpoint, tls, certificate='control.pem', key='control.key'):
    import grpc
    credentials = grpc.ssl_channel_credentials(
        root_certificates=(tls / 'ca.pem').read_bytes(),
        private_key=(tls / key).read_bytes(),
        certificate_chain=(tls / certificate).read_bytes())
    return grpc.secure_channel(endpoint, credentials)


def leaf_fingerprint(tls):
    der = ssl.PEM_cert_to_DER_cert((tls / 'control.pem').read_text())
    return hashlib.sha256(der).digest()


def leaf_fingerprint_file(tls, name):
    der = ssl.PEM_cert_to_DER_cert((tls / name).read_text())
    return hashlib.sha256(der).digest()


def scenario(root, port, pg_bin, binaries):
    identity_binary, runtime_binary = binaries
    tls = root / 'bootstrap-tls'
    enrollment = json.loads((root / 'enrollment.json').read_text())
    enrolled_admin_principal = enrollment['administrator_id']
    enrolled_control_principal = enrollment['control_id']
    enrolled_runtime_principal = enrollment['platform_peers'][0]['principal_id']
    identity_security_material(root)
    runtime_db, environment = runtime_database(root, pg_bin, port, sys.argv[3])
    account_id = STATE['account_id']
    exact_accounts = '--exact-accounts' in sys.argv[9:]
    run_sql(({**environment[0], 'PGDATABASE': 'p03_runtime'}, environment[1]),
            f"INSERT INTO kiarabot.accounts "
            f"(id,platform,platform_account_id,display_name,version,state) VALUES "
            f"('{account_id}','qq','10001','Alice',1,{0 if exact_accounts or '--catalog-only' in sys.argv[9:] else 1});")
    identity, identity_state = daemon(identity_binary, root / 'identity.json')
    runtime = None
    fallback = None
    children = [identity]
    try:
        require(identity_state.get('ready') == 'true' and identity_state.get('service') == 'identity',
                'identity readiness/startup')
        identity_endpoint = '127.0.0.1:' + identity_state['grpc_port']
        config = {'schema_version': 1, 'service': 'runtime', 'probe_listen': '127.0.0.1:0',
                  'grpc_listen': '127.0.0.1:0',
                  'tls': {'certificate_file': str(tls / 'runtime.pem'),
                          'private_key_file': str(tls / 'runtime.key'),
                          'ca_file': str(tls / 'ca.pem')},
                  'database': runtime_db, 'identity_endpoint': identity_endpoint,
                  'resource_catalogs': __import__('runtime_catalog_management_e2e').CATALOGS}
        (tls / 'runtime.key').chmod(0o600)
        runtime_config = root / 'runtime.json'
        runtime_config.write_text(json.dumps(config))
        runtime_config.chmod(0o600)
        runtime, runtime_state = daemon(runtime_binary, runtime_config)
        children.append(runtime)
        require(runtime_state.get('service') == 'runtime', 'runtime startup identity')
        probe_port = int(runtime_state['probe_port'])
        require(wait_ready(probe_port, True), 'runtime readiness never became true')

        import grpc
        from google.protobuf import timestamp_pb2
        from kiarabot.v1 import (common_pb2, identity_pb2, identity_pb2_grpc, platform_pb2,
                                 policy_pb2, runtime_pb2, runtime_pb2_grpc)
        identity_channel = channel(identity_endpoint, tls)
        runtime_endpoint = '127.0.0.1:' + runtime_state['grpc_port']
        runtime_channel = channel(runtime_endpoint, tls)
        try:
            identity_stub = identity_pb2_grpc.IdentityServiceStub(identity_channel)
            runtime_stub = runtime_pb2_grpc.RuntimeServiceStub(runtime_channel)
            password = (root / 'admin-password').read_text().strip()
            tokens = identity_stub.Login(identity_pb2.IdentityLoginRequest(
                context=context(), username='administrator', password=password), timeout=10)
            access = tokens.tokens.access_token
            require(bool(access), 'login access token')
            principal = identity_stub.GetPrincipal(identity_pb2.IdentityGetPrincipalRequest(
                context=context(), access_token=access), timeout=10)
            require(principal.principal.principal_id == enrolled_admin_principal and
                    principal.authorization_version > 0 and principal.assignments and
                    principal.HasField('checked_at'), 'current principal and checked assignments')
            try:
                identity_stub.GetPrincipal(identity_pb2.IdentityGetPrincipalRequest(
                    context=context(), access_token='unknown-access-token'), timeout=10)
            except grpc.RpcError as error:
                require(error.code() == grpc.StatusCode.UNAUTHENTICATED, 'unknown principal token')
            else:
                raise RuntimeError('GetPrincipal accepted an unknown access token')

            def issue_delegation(permissions=None, scope=None):
                if permissions is None:
                    permissions = [policy_pb2.PERMISSION_ACCOUNT_READ]
                if scope is None:
                    scope = [platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_ACCOUNT,
                                                      id=account_id)]
                return identity_stub.IssueDelegation(identity_pb2.IdentityIssueDelegationRequest(
                    context=context(),
                    subject_proof=access,
                    audience='runtime',
                    scope=platform_pb2.ResourceScope(resources=scope),
                    permissions=permissions,
                    client_certificate_sha256=leaf_fingerprint(tls)), timeout=10)

            def restart_runtime():
                nonlocal runtime, runtime_channel, runtime_stub, probe_port
                runtime.send_signal(signal.SIGTERM)
                require(runtime.wait(timeout=10) == 0, 'runtime receipt restart clean stop')
                runtime_channel.close()
                runtime, restarted = daemon(runtime_binary, runtime_config)
                children.append(runtime)
                probe_port = int(restarted['probe_port'])
                require(wait_ready(probe_port, True), 'runtime receipt restart ready')
                runtime_channel = channel('127.0.0.1:' + restarted['grpc_port'], tls)
                runtime_stub = runtime_pb2_grpc.RuntimeServiceStub(runtime_channel)
            if '--catalog-only' in sys.argv[9:]:
                from runtime_catalog_management_e2e import seed_existing, verify as verify_catalogs
                seed_existing(postgres(root, pg_bin, port, 'p03_runtime'),
                              STATE['installation_id'], STATE['instance_id'], run_sql)
                verify_catalogs(runtime_stub, issue_delegation, account_id, STATE['installation_id'],
                                STATE['instance_id'], context, require)
                print('P05 catalog real Identity/Runtime mTLS PostgreSQL checks passed')
                return

            if exact_accounts:
                import runtime_exact_accounts_test
                replay_accounts = runtime_exact_accounts_test.check(
                    runtime_stub, issue_delegation,
                    ({**environment[0], 'PGDATABASE': 'p03_runtime'}, environment[1]),
                    account_id, STATE['adapter'])
                restart_runtime()
                replay_accounts(runtime_stub)
                print('P05 exact account and adapter owner RPCs passed')
                return

            account_scope = platform_pb2.ResourceScope(resources=[
                platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_ACCOUNT, id=account_id)])
            create = identity_pb2.IdentitySetAssignmentRequest(
                context=context(), assignment=identity_pb2.AssignmentSpec(
                    principal_id=enrolled_admin_principal, scope=account_scope,
                    permissions=[policy_pb2.PERMISSION_ACCOUNT_READ]))
            assignment = identity_stub.SetAssignment(create, timeout=10).assignment
            require(bool(assignment.assignment_id) and assignment.version == 1 and
                    assignment.principal_id == enrolled_admin_principal and
                    assignment.scope == account_scope, 'create scoped assignment')
            require(identity_stub.SetAssignment(create, timeout=10).assignment == assignment,
                    'retry create returns the original grant')
            update = identity_pb2.IdentitySetAssignmentRequest()
            update.CopyFrom(create)
            update.assignment.permissions.extend([policy_pb2.PERMISSION_ACCOUNT_MANAGE,
                                                 policy_pb2.PERMISSION_RESOURCE_MANAGE,
                                                 policy_pb2.PERMISSION_RESOURCE_READ])
            update.context.CopyFrom(context())
            update.assignment_id = assignment.assignment_id
            update.expected_version = 1
            updated = identity_stub.SetAssignment(update, timeout=10).assignment
            require(updated.assignment_id == assignment.assignment_id and updated.version == 2,
                    'update grant advances version')
            update.context.CopyFrom(context())
            try:
                identity_stub.SetAssignment(update, timeout=10)
            except grpc.RpcError as error:
                require(error.code() == grpc.StatusCode.ABORTED, 'stale assignment version')
            else:
                raise AssertionError('stale assignment update accepted')

            def list_account_grants(scope):
                return identity_stub.ListAssignments(identity_pb2.IdentityListAssignmentsRequest(
                    context=context(), principal_id=enrolled_admin_principal, scope=scope),
                    timeout=10).assignments

            listed = list_account_grants(account_scope)
            require(len(listed) == 1 and listed[0] == updated, 'list exact updated assignment')
            try:
                list_account_grants(platform_pb2.ResourceScope(resources=[
                    platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_ACCOUNT,
                                             id=str(uuid.uuid4()))]))
            except grpc.RpcError as error:
                require(error.code() == grpc.StatusCode.PERMISSION_DENIED,
                        'cross-scope assignment list denied')
            else:
                raise AssertionError('cross-scope assignment list accepted')
            from runtime_instance_management_e2e import verify as verify_existing_instances
            replay_instance, instance_operation_id = verify_existing_instances(
                runtime_stub, issue_delegation, postgres(root, pg_bin, port, 'p03_runtime'),
                STATE['installation_id'], STATE['instance_id'], context, require, run_sql)
            restart_runtime()
            replay_instance(instance_operation_id, runtime_stub)
            proof = issue_delegation().delegation.proof
            require(bool(proof), 'delegation proof')

            # ---- P05b-2/B1: Control administrator issues an instance-subject parent delegation.
            import base64
            def claims_of(token):
                _, payload, _ = token.split('.')
                return json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))

            instance_id = STATE['instance_id']
            installation_id = STATE['installation_id']
            registered = identity_stub.RegisterPrincipal(
                identity_pb2.IdentityRegisterPrincipalRequest(
                    context=context(), principal_kind='plugin',
                    binding=platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTANCE,
                                                     id=instance_id),
                    allowed_services=['runtime']), timeout=10)
            instance_principal = registered.principal.principal_id
            require(bool(instance_principal), 'instance principal registration')
            identity_sql = postgres(root, pg_bin, port, 'p03_identity')
            activate_registered_principal(identity_stub, registered, identity_sql)

            scope = [platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTANCE, id=instance_id),
                     platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTALLATION,
                                              id=installation_id)]
            permissions = [policy_pb2.PERMISSION_TASK_SCHEDULE, policy_pb2.PERMISSION_TASK_READ]
            parent = identity_stub.IssueDelegation(identity_pb2.IdentityIssueDelegationRequest(
                context=context(), subject_proof=access, audience='runtime',
                scope=platform_pb2.ResourceScope(resources=scope), permissions=permissions,
                client_certificate_sha256=leaf_fingerprint(tls),
                instance_id=instance_id), timeout=10).delegation.proof
            require(bool(parent), 'instance parent delegation proof')
            parent_claims = claims_of(parent)
            parent_body = parent_claims['delegation']
            require(parent_claims['sub'] == instance_principal and
                    parent_claims['aud'] == 'runtime' and
                    parent_body['direct_actor'] == enrolled_control_principal and
                    parent_body['actor_chain'] == [enrolled_control_principal] and
                    parent_body['business_hops'] == '1' and
                    parent_claims['exp'] - parent_claims['iat'] <= 56,
                    'instance parent claims subject/audience/actor/TTL')
            audit_rows = run_sql(identity_sql,
                                 "SELECT count(*) FROM kiarabot.audit_entries WHERE "
                                 "method='IdentityIssueDelegation/InstanceParent'")
            require(int(audit_rows or '0') >= 1, 'instance parent issuance audited')

            runtime_channel = channel(identity_endpoint, tls, 'runtime.pem', 'runtime.key')
            try:
                runtime_identity = identity_pb2_grpc.IdentityServiceStub(runtime_channel)
                child = runtime_identity.ExchangeDelegation(
                    identity_pb2.IdentityExchangeDelegationRequest(
                        context=context(), parent_proof=parent, audience='scheduler',
                        scope=platform_pb2.ResourceScope(resources=scope),
                        permissions=permissions,
                        client_certificate_sha256=leaf_fingerprint_file(tls, 'runtime.pem')),
                    timeout=10).delegation.proof
                child_claims = claims_of(child)
                child_body = child_claims['delegation']
                require(child_claims['sub'] == instance_principal and
                        child_claims['aud'] == 'scheduler' and
                        child_body['business_hops'] == '2' and
                        child_body['actor_chain'] == [enrolled_control_principal,
                                                      enrolled_runtime_principal],
                        'instance parent exchanges to hops2 instance-subject child')
            finally:
                runtime_channel.close()

            scheduler_channel = channel(identity_endpoint, tls, 'scheduler.pem', 'scheduler.key')
            try:
                scheduler_identity = identity_pb2_grpc.IdentityServiceStub(scheduler_channel)
                instance_scope = platform_pb2.ResourceScope(resources=[
                    platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTANCE,
                                             id=instance_id)])
                allowed = scheduler_identity.CheckAuthorization(
                    identity_pb2.IdentityCheckAuthorizationRequest(
                        context=context(), subject_proof=child,
                        full_method='kiarabot.v1.SchedulerService/CreateTask',
                        scope=platform_pb2.ResourceScope(resources=[
                            platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTANCE,
                                                     id=instance_id)])), timeout=10).decision
                require(allowed.allowed, 'scheduler child proof CheckAuthorization allowed')
                wrong_scope = scheduler_identity.CheckAuthorization(
                    identity_pb2.IdentityCheckAuthorizationRequest(
                        context=context(), subject_proof=child,
                        full_method='kiarabot.v1.SchedulerService/CreateTask',
                        scope=platform_pb2.ResourceScope(resources=[
                            platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTANCE,
                                                     id=str(uuid.uuid4()))])), timeout=10).decision
                require(not wrong_scope.allowed and
                        wrong_scope.denial.code == common_pb2.PERMISSION_DENIED,
                        'scheduler child cross-instance scope denied')
                # Minimal Scheduler shape: task.schedule only, INSTANCE scope only.
                short_parent = identity_stub.IssueDelegation(
                    identity_pb2.IdentityIssueDelegationRequest(
                        context=context(), subject_proof=access, audience='runtime',
                        scope=platform_pb2.ResourceScope(resources=[
                            platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTANCE,
                                                     id=instance_id)]),
                        permissions=[policy_pb2.PERMISSION_TASK_SCHEDULE],
                        client_certificate_sha256=leaf_fingerprint(tls),
                        instance_id=instance_id), timeout=10).delegation.proof
                short_channel = channel(identity_endpoint, tls, 'runtime.pem', 'runtime.key')
                try:
                    short_child = identity_pb2_grpc.IdentityServiceStub(
                        short_channel).ExchangeDelegation(
                        identity_pb2.IdentityExchangeDelegationRequest(
                            context=context(), parent_proof=short_parent, audience='scheduler',
                            scope=platform_pb2.ResourceScope(resources=[
                                platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTANCE,
                                                         id=instance_id)]),
                            permissions=[policy_pb2.PERMISSION_TASK_SCHEDULE],
                            client_certificate_sha256=leaf_fingerprint_file(tls, 'runtime.pem')),
                        timeout=10).delegation.proof
                finally:
                    short_channel.close()
                short_allowed = scheduler_identity.CheckAuthorization(
                    identity_pb2.IdentityCheckAuthorizationRequest(
                        context=context(), subject_proof=short_child,
                        full_method='kiarabot.v1.SchedulerService/CreateTask',
                        scope=instance_scope), timeout=10).decision
                require(short_allowed.allowed,
                        'minimal scheduler child INSTANCE/task.schedule allowed')
                # Structurally expired child proof must fail closed before decisions.
                header, payload, signature = short_child.split('.')
                expired_claims = json.loads(base64.urlsafe_b64decode(
                    payload + '=' * (-len(payload) % 4)))
                expired_claims['iat'] = expired_claims['nbf'] = expired_claims['exp'] = 1
                expired_payload = base64.urlsafe_b64encode(
                    json.dumps(expired_claims, separators=(',', ':')).encode()
                ).rstrip(b'=').decode()
                expired_child = header + '.' + expired_payload + '.' + signature
                expired_denied = None
                try:
                    scheduler_identity.CheckAuthorization(
                        identity_pb2.IdentityCheckAuthorizationRequest(
                            context=context(), subject_proof=expired_child,
                            full_method='kiarabot.v1.SchedulerService/CreateTask',
                            scope=instance_scope), timeout=10)
                except grpc.RpcError as error:
                    expired_denied = error.code()
                require(expired_denied in (grpc.StatusCode.UNAUTHENTICATED,
                                           grpc.StatusCode.PERMISSION_DENIED),
                        'expired child proof CheckAuthorization fail-closed')
            finally:
                scheduler_channel.close()

            # ---- P05b-6: admin trigger -> sealed file -> strict reader ----
            sealed_dir = root / 'delegations'
            sealed_dir.mkdir(mode=0o700)
            token_file = root / 'admin-token'
            token_file.write_text(access + '\n')
            token_file.chmod(0o600)
            sealed_config = {
                'identity_endpoint': identity_endpoint,
                'ca_file': str(tls / 'ca.pem'),
                'control_certificate_file': str(tls / 'control.pem'),
                'control_private_key_file': str(tls / 'control.key'),
                'instance_id': instance_id,
                'installation_id': installation_id,
                'output_dir': str(sealed_dir),
                'token_file': str(token_file),
            }
            sealed_config_file = root / 'sealed-refresh.json'
            sealed_config_file.write_text(json.dumps(sealed_config))
            sealed_config_file.chmod(0o600)
            refresh_tool = REPO / 'scripts/deploy/instance-delegation-refresh'
            refresh = subprocess.run(
                [sys.executable, str(refresh_tool), '--config', str(sealed_config_file),
                 '--once'], env=os.environ.copy(), capture_output=True, text=True, timeout=30)
            require(refresh.returncode == 0,
                    f'sealed refresh failed: {refresh.stderr.strip()[-200:]}')
            sealed_path = sealed_dir / ('instance-delegation-' + instance_id + '.json')
            sys.path.insert(0, str(REPO / 'scripts/deploy'))
            import sealed_delegation
            first_sealed = sealed_delegation.read_sealed_delegation(
                str(sealed_path), expected_instance=instance_id,
                expected_installation=installation_id)
            require(first_sealed['expires_at'] - first_sealed['issued_at'] <= 56,
                    'sealed file TTL')
            require(access not in refresh.stdout and access not in refresh.stderr,
                    'sealed tool leaked admin token')
            # Idempotent refresh: same file path, valid content, no temporary residue.
            second = subprocess.run(
                [sys.executable, str(refresh_tool), '--config', str(sealed_config_file),
                 '--once'], env=os.environ.copy(), capture_output=True, text=True, timeout=30)
            require(second.returncode == 0, 'sealed refresh not idempotent')
            require(sealed_delegation.read_sealed_delegation(
                str(sealed_path), expected_instance=instance_id)['instance_id'] == instance_id,
                'sealed refresh replaced with invalid content')
            require(sorted(entry.name for entry in sealed_dir.iterdir()) ==
                    ['instance-delegation-' + instance_id + '.json'],
                    'sealed refresh left temporary files')
            # Wrong instance must be rejected by Identity and must not create a file.
            wrong_config = dict(sealed_config)
            wrong_instance = str(uuid.uuid4())
            wrong_config['instance_id'] = wrong_instance
            wrong_path = root / 'sealed-wrong.json'
            wrong_path.write_text(json.dumps(wrong_config))
            wrong_path.chmod(0o600)
            wrong_run = subprocess.run(
                [sys.executable, str(refresh_tool), '--config', str(wrong_path), '--once'],
                env=os.environ.copy(), capture_output=True, text=True, timeout=30)
            require(wrong_run.returncode != 0, 'wrong instance sealed refresh must fail')
            require(not (sealed_dir / ('instance-delegation-' + wrong_instance + '.json')).exists(),
                    'wrong instance created a sealed file')
            # Unauthorized token must not replace the valid file.
            bad_token = root / 'bad-token'
            bad_token.write_text('not-an-admin-token\n')
            bad_token.chmod(0o600)
            bad_config = dict(sealed_config)
            bad_config['token_file'] = str(bad_token)
            bad_path = root / 'sealed-bad-token.json'
            bad_path.write_text(json.dumps(bad_config))
            bad_path.chmod(0o600)
            before_bad = sealed_path.read_bytes()
            bad_run = subprocess.run(
                [sys.executable, str(refresh_tool), '--config', str(bad_path), '--once'],
                env=os.environ.copy(), capture_output=True, text=True, timeout=30)
            require(bad_run.returncode != 0, 'unauthorized sealed refresh must fail')
            require(sealed_path.read_bytes() == before_bad,
                    'unauthorized sealed refresh replaced the valid file')
            # Existing symlink target must be rejected without following/replacing it.
            link_dir = root / 'delegations-link'
            link_dir.mkdir(mode=0o700)
            victim = root / 'victim'
            victim.write_text('{}')
            victim.chmod(0o600)
            link_path = link_dir / ('instance-delegation-' + instance_id + '.json')
            link_path.symlink_to(victim)
            link_config = dict(sealed_config)
            link_config['output_dir'] = str(link_dir)
            link_config_path = root / 'sealed-link.json'
            link_config_path.write_text(json.dumps(link_config))
            link_config_path.chmod(0o600)
            link_run = subprocess.run(
                [sys.executable, str(refresh_tool), '--config', str(link_config_path), '--once'],
                env=os.environ.copy(), capture_output=True, text=True, timeout=30)
            require(link_run.returncode != 0, 'symlink sealed target must be rejected')
            require(victim.read_text() == '{}' and link_path.is_symlink(),
                    'symlink target was followed or replaced')

            # ---- P05b-7: model.parent delegation and model.sealed file ----
            model_id = STATE['model_id']
            model_scope = [platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_MODEL,
                                                    id=model_id)]
            model_permissions = [policy_pb2.PERMISSION_MODEL_CHAT,
                                 policy_pb2.PERMISSION_MODEL_CALL_INSPECT]
            model_parent = identity_stub.IssueDelegation(
                identity_pb2.IdentityIssueDelegationRequest(
                    context=context(), subject_proof=access, audience='runtime',
                    scope=platform_pb2.ResourceScope(resources=model_scope),
                    permissions=model_permissions,
                    client_certificate_sha256=leaf_fingerprint(tls),
                    instance_id=instance_id), timeout=10).delegation.proof
            model_claims = claims_of(model_parent)
            require(model_claims['sub'] == instance_principal and
                    model_claims['aud'] == 'runtime' and
                    model_claims['delegation']['business_hops'] == '1' and
                    model_claims['exp'] - model_claims['iat'] <= 56,
                    'model parent claims subject/audience/TTL')
            runtime_channel = channel(identity_endpoint, tls, 'runtime.pem', 'runtime.key')
            try:
                model_child = identity_pb2_grpc.IdentityServiceStub(runtime_channel).ExchangeDelegation(
                    identity_pb2.IdentityExchangeDelegationRequest(
                        context=context(), parent_proof=model_parent, audience='model',
                        scope=platform_pb2.ResourceScope(resources=model_scope),
                        permissions=model_permissions,
                        client_certificate_sha256=leaf_fingerprint_file(tls, 'runtime.pem')),
                    timeout=10).delegation.proof
                model_child_claims = claims_of(model_child)
                require(model_child_claims['sub'] == instance_principal and
                        model_child_claims['aud'] == 'model' and
                        model_child_claims['delegation']['business_hops'] == '2',
                        'model parent exchanges to model hops2 child')
            finally:
                runtime_channel.close()

            model_channel = channel(identity_endpoint, tls, 'model.pem', 'model.key')
            try:
                model_identity = identity_pb2_grpc.IdentityServiceStub(model_channel)
                model_allowed = model_identity.CheckAuthorization(
                    identity_pb2.IdentityCheckAuthorizationRequest(
                        context=context(), subject_proof=model_child,
                        full_method='kiarabot.v1.ModelService/Chat',
                        scope=platform_pb2.ResourceScope(resources=model_scope)),
                    timeout=10).decision
                require(model_allowed.allowed and model_allowed.authorization_version > 0 and
                        model_allowed.HasField('checked_at') and model_allowed.checked_at.seconds > 0,
                        'model child proof CheckAuthorization allowed with current version and time')
                model_wrong = model_identity.CheckAuthorization(
                    identity_pb2.IdentityCheckAuthorizationRequest(
                        context=context(), subject_proof=model_child,
                        known_authorization_version=model_allowed.authorization_version,
                        full_method='kiarabot.v1.ModelService/Chat',
                        scope=platform_pb2.ResourceScope(resources=[
                            platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_MODEL,
                                                     id=str(uuid.uuid4()))])), timeout=10).decision
                require(not model_wrong.allowed and
                        model_wrong.denial.code == common_pb2.PERMISSION_DENIED,
                        'model child cross-model scope denied')
            finally:
                model_channel.close()

            model_dir = root / 'delegations-model'
            model_dir.mkdir(mode=0o700)
            model_config = dict(sealed_config)
            model_config.update({'output_dir': str(model_dir), 'scope_kind': 'model',
                                 'model_id': model_id,
                                 'permissions': ['model.chat', 'model.call.inspect']})
            model_config_path = root / 'sealed-model.json'
            model_config_path.write_text(json.dumps(model_config))
            model_config_path.chmod(0o600)
            model_run = subprocess.run(
                [sys.executable, str(refresh_tool), '--config', str(model_config_path), '--once'],
                env=os.environ.copy(), capture_output=True, text=True, timeout=30)
            require(model_run.returncode == 0,
                    f'model sealed refresh failed: {model_run.stderr.strip()[-200:]}')
            model_file = model_dir / ('instance-delegation-' + instance_id + '-model.json')
            model_sealed = sealed_delegation.read_sealed_delegation(
                str(model_file), expected_instance=instance_id, expected_model=model_id)
            require(model_sealed['permissions'] == ['model.chat', 'model.call.inspect'] and
                    model_sealed['scope'] == [{'kind': 'RESOURCE_MODEL', 'id': model_id}],
                    'model sealed envelope shape')
            model_again = subprocess.run(
                [sys.executable, str(refresh_tool), '--config', str(model_config_path), '--once'],
                env=os.environ.copy(), capture_output=True, text=True, timeout=30)
            require(model_again.returncode == 0, 'model sealed refresh not idempotent')
            require(sorted(entry.name for entry in model_dir.iterdir()) == [model_file.name],
                    'model refresh left temporary files')

            # Negative: an unassigned model scope is denied; mixed/non-whitelisted shapes fail.
            foreign_model = None
            try:
                identity_stub.IssueDelegation(identity_pb2.IdentityIssueDelegationRequest(
                    context=context(), subject_proof=access, audience='runtime',
                    scope=platform_pb2.ResourceScope(resources=[
                        platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_MODEL,
                                                 id=str(uuid.uuid4()))]),
                    permissions=[policy_pb2.PERMISSION_MODEL_CHAT],
                    client_certificate_sha256=leaf_fingerprint(tls),
                    instance_id=instance_id), timeout=10)
            except grpc.RpcError as error:
                foreign_model = error.code()
            require(foreign_model in (grpc.StatusCode.PERMISSION_DENIED,
                                      grpc.StatusCode.INVALID_ARGUMENT),
                    'foreign model scope rejected')
            mixed_model = None
            try:
                identity_stub.IssueDelegation(identity_pb2.IdentityIssueDelegationRequest(
                    context=context(), subject_proof=access, audience='runtime',
                    scope=platform_pb2.ResourceScope(resources=[
                        *model_scope,
                        platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTANCE,
                                                 id=instance_id)]),
                    permissions=[policy_pb2.PERMISSION_MODEL_CHAT],
                    client_certificate_sha256=leaf_fingerprint(tls),
                    instance_id=instance_id), timeout=10)
            except grpc.RpcError as error:
                mixed_model = error.code()
            require(mixed_model in (grpc.StatusCode.INVALID_ARGUMENT,
                                    grpc.StatusCode.PERMISSION_DENIED),
                    'mixed model/instance scope rejected')
            model_manage = None
            try:
                identity_stub.IssueDelegation(identity_pb2.IdentityIssueDelegationRequest(
                    context=context(), subject_proof=access, audience='runtime',
                    scope=platform_pb2.ResourceScope(resources=model_scope),
                    permissions=[policy_pb2.PERMISSION_MODEL_MANAGE],
                    client_certificate_sha256=leaf_fingerprint(tls),
                    instance_id=instance_id), timeout=10)
            except grpc.RpcError as error:
                model_manage = error.code()
            require(model_manage in (grpc.StatusCode.INVALID_ARGUMENT,
                                     grpc.StatusCode.PERMISSION_DENIED),
                    'non-whitelisted model permission rejected')
            # Revoke the model grant and verify Exchange of the old model parent fails.
            identity_stub.RevokeAssignment(identity_pb2.IdentityRevokeAssignmentRequest(
                context=context(), assignment_id=STATE['model_assignment'],
                expected_version=1), timeout=10)
            model_revoked = None
            try:
                runtime_channel = channel(identity_endpoint, tls, 'runtime.pem', 'runtime.key')
                try:
                    identity_pb2_grpc.IdentityServiceStub(runtime_channel).ExchangeDelegation(
                        identity_pb2.IdentityExchangeDelegationRequest(
                            context=context(), parent_proof=model_parent, audience='model',
                            scope=platform_pb2.ResourceScope(resources=model_scope),
                            permissions=model_permissions,
                            client_certificate_sha256=leaf_fingerprint_file(tls,
                                                                           'runtime.pem')),
                        timeout=10)
                finally:
                    runtime_channel.close()
            except grpc.RpcError as error:
                model_revoked = error.code()
            require(model_revoked in (grpc.StatusCode.PERMISSION_DENIED,
                                      grpc.StatusCode.UNAUTHENTICATED),
                    'revoked model grant blocks Exchange')

            # Negative: whitelist rejects model.chat bound to an instance resource.
            wrong_permission = None
            try:
                identity_stub.IssueDelegation(identity_pb2.IdentityIssueDelegationRequest(
                    context=context(), subject_proof=access, audience='runtime',
                    scope=platform_pb2.ResourceScope(resources=[
                        platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTANCE,
                                                 id=instance_id)]),
                    permissions=[policy_pb2.PERMISSION_MODEL_CHAT],
                    client_certificate_sha256=leaf_fingerprint(tls),
                    instance_id=instance_id), timeout=10)
            except grpc.RpcError as error:
                wrong_permission = error.code()
            require(wrong_permission in (grpc.StatusCode.INVALID_ARGUMENT,
                                         grpc.StatusCode.PERMISSION_DENIED),
                    'instance parent non-whitelisted permission rejected')

            # Negative: revoking the administrator's exact grant invalidates a later Exchange.
            identity_stub.RevokeAssignment(identity_pb2.IdentityRevokeAssignmentRequest(
                context=context(), assignment_id=STATE['instance_task_assignment'],
                expected_version=1), timeout=10)
            revoked_exchange = None
            try:
                runtime_channel = channel(identity_endpoint, tls, 'runtime.pem', 'runtime.key')
                try:
                    identity_pb2_grpc.IdentityServiceStub(runtime_channel).ExchangeDelegation(
                        identity_pb2.IdentityExchangeDelegationRequest(
                            context=context(), parent_proof=parent, audience='scheduler',
                            scope=platform_pb2.ResourceScope(resources=scope),
                            permissions=permissions,
                            client_certificate_sha256=leaf_fingerprint_file(tls,
                                                                           'runtime.pem')),
                        timeout=10)
                finally:
                    runtime_channel.close()
            except grpc.RpcError as error:
                revoked_exchange = error.code()
            require(revoked_exchange in (grpc.StatusCode.PERMISSION_DENIED,
                                         grpc.StatusCode.UNAUTHENTICATED),
                    'revoked administrator grant blocks Exchange')

            # Negative: a non-authorized administrator scope cannot mint another parent.
            identity_stub.RevokeAssignment(identity_pb2.IdentityRevokeAssignmentRequest(
                context=context(), assignment_id=STATE['manage_assignment'],
                expected_version=1), timeout=10)
            unauthorized_issue = None
            try:
                identity_stub.IssueDelegation(identity_pb2.IdentityIssueDelegationRequest(
                    context=context(), subject_proof=access, audience='runtime',
                    scope=platform_pb2.ResourceScope(resources=scope), permissions=permissions,
                    client_certificate_sha256=leaf_fingerprint(tls),
                    instance_id=instance_id), timeout=10)
            except grpc.RpcError as error:
                unauthorized_issue = error.code()
            require(unauthorized_issue in (grpc.StatusCode.PERMISSION_DENIED,
                                           grpc.StatusCode.UNAUTHENTICATED),
                    'non-authorized administrator cannot mint instance parent')

            # Negative: wrong certificate binding on issuance is rejected before signing.
            wrong_cert = None
            try:
                identity_stub.IssueDelegation(identity_pb2.IdentityIssueDelegationRequest(
                    context=context(), subject_proof=access, audience='runtime',
                    scope=platform_pb2.ResourceScope(resources=scope), permissions=permissions,
                    client_certificate_sha256=leaf_fingerprint_file(tls, 'runtime.pem'),
                    instance_id=instance_id), timeout=10)
            except grpc.RpcError as error:
                wrong_cert = error.code()
            require(wrong_cert == grpc.StatusCode.INVALID_ARGUMENT,
                    'instance parent wrong certificate rejected')

            # Negative: nonexistent instance binding (no arbitrary subject parameter exists).
            missing = None
            try:
                identity_stub.IssueDelegation(identity_pb2.IdentityIssueDelegationRequest(
                    context=context(), subject_proof=access, audience='runtime',
                    scope=platform_pb2.ResourceScope(resources=[
                        platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTANCE,
                                                 id=str(uuid.uuid4()))]),
                    permissions=[policy_pb2.PERMISSION_TASK_READ],
                    client_certificate_sha256=leaf_fingerprint(tls),
                    instance_id=str(uuid.uuid4())), timeout=10)
            except grpc.RpcError as error:
                missing = error.code()
            require(missing in (grpc.StatusCode.NOT_FOUND, grpc.StatusCode.PERMISSION_DENIED),
                    'instance parent missing binding rejected')

            # Negative: cross-instance / non-whitelisted scope.
            cross = None
            try:
                identity_stub.IssueDelegation(identity_pb2.IdentityIssueDelegationRequest(
                    context=context(), subject_proof=access, audience='runtime',
                    scope=platform_pb2.ResourceScope(resources=[
                        platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTANCE,
                                                 id=instance_id),
                        platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_INSTANCE,
                                                 id=str(uuid.uuid4()))]),
                    permissions=[policy_pb2.PERMISSION_TASK_READ],
                    client_certificate_sha256=leaf_fingerprint(tls),
                    instance_id=instance_id), timeout=10)
            except grpc.RpcError as error:
                cross = error.code()
            require(cross in (grpc.StatusCode.INVALID_ARGUMENT, grpc.StatusCode.PERMISSION_DENIED),
                    'instance parent cross-instance scope rejected')

            # B1 negatives changed the administrator's authorization version; re-mint the legacy
            # account delegation for the remaining P13/P14 assertions.
            proof = issue_delegation().delegation.proof
            require(bool(proof), 'post-B1 account delegation proof')

            # ---- end P05b-2/B1 positive/negative issuance ----

            def get_account():
                return runtime_stub.GetAccount(runtime_pb2.RuntimeGetAccountRequest(
                    context=context(delegation=proof),
                    resource=platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_ACCOUNT,
                                                      id=account_id)), timeout=10)

            response = get_account()
            require(response.account.account_id == account_id and
                    response.account.display_name == 'Alice',
                    'real mTLS runtime query allowed by current Identity authority')

            # P13a lifecycle RPCs: the same real Identity delegation now carries resource.manage.
            manage_proof = issue_delegation([
                policy_pb2.PERMISSION_RESOURCE_READ,
                policy_pb2.PERMISSION_RESOURCE_MANAGE]).delegation.proof
            require(bool(manage_proof), 'resource.manage delegation proof')
            deleted = runtime_stub.BeginDelete(runtime_pb2.RuntimeBeginDeleteRequest(
                context=context(delegation=manage_proof),
                resource=platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_ACCOUNT,
                                                  id=account_id),
                expected_version=1), timeout=10)
            operation_ref = deleted.operation
            require(bool(operation_ref.operation_id), 'BeginDelete accepted operation')
            replay_instance(operation_ref.operation_id, runtime_stub)
            operation = runtime_stub.GetOperation(runtime_pb2.RuntimeGetOperationRequest(
                context=context(delegation=manage_proof), operation=operation_ref), timeout=10)
            require(operation.operation.state == platform_pb2.OPERATION_SUCCEEDED,
                    'runtime-only deletion completed operation')
            require(len(operation.operation.participants) == 1 and
                    operation.operation.participants[0].participant == 'runtime',
                    'deletion participant progress projected')
            # An account-scoped reference cannot expose an operation belonging to an instance.
            mismatched_ref = platform_pb2.OperationRef()
            mismatched_ref.CopyFrom(operation_ref)
            mismatched_ref.operation_id = instance_operation_id
            try:
                runtime_stub.GetOperation(runtime_pb2.RuntimeGetOperationRequest(
                    context=context(delegation=manage_proof), operation=mismatched_ref), timeout=10)
            except grpc.RpcError as error:
                require(error.code() == grpc.StatusCode.NOT_FOUND, 'mismatched operation reference')
            else:
                raise AssertionError('mismatched operation reference was accepted')
            restored = runtime_stub.RestoreResource(runtime_pb2.RuntimeRestoreResourceRequest(
                context=context(delegation=manage_proof),
                resource=platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_ACCOUNT,
                                                  id=account_id),
                expected_version=2), timeout=10)
            restored_operation = runtime_stub.GetOperation(
                runtime_pb2.RuntimeGetOperationRequest(
                    context=context(delegation=manage_proof),
                    operation=restored.operation), timeout=10)
            require(restored_operation.operation.state == platform_pb2.OPERATION_SUCCEEDED,
                    'restore completed operation')
            require(get_account().account.account_id == account_id,
                    'restored account remains readable')

            def watch_one(scope, cursor=None):
                request = identity_pb2.IdentityWatchInvalidationsRequest(
                    context=context(), scope=scope, cursor=cursor)
                watch = identity_stub.WatchInvalidations(request, timeout=5)
                try:
                    return next(watch)
                finally:
                    watch.cancel()

            def snapshot(scope, after=None):
                return identity_stub.GetAuthorizationSnapshot(
                    identity_pb2.IdentityGetAuthorizationSnapshotRequest(
                        context=context(), scope=scope, after=after), timeout=5).snapshot

            subscribed = platform_pb2.ResourceScope(resources=[
                *account_scope.resources, platform_pb2.ResourceRef(
                    kind=platform_pb2.RESOURCE_PRINCIPAL, id=enrolled_admin_principal)])
            resync = watch_one(subscribed)
            require(resync.resync_required and resync.HasField('cursor') and
                    not resync.HasField('invalidation'), 'fresh watch signals full resync')
            initial = snapshot(subscribed, resync.cursor)
            require(initial.cursor.epoch == resync.cursor.epoch and
                    initial.cursor.scope == subscribed and
                    any(row == updated for row in initial.assignments),
                    'snapshot includes current grant at its scoped watermark')
            other_scope = platform_pb2.ResourceScope(resources=[platform_pb2.ResourceRef(
                kind=platform_pb2.RESOURCE_ACCOUNT, id=str(uuid.uuid4()))])
            for read in (watch_one, snapshot):
                for cursor, expected in [(None, grpc.StatusCode.PERMISSION_DENIED),
                                         (initial.cursor, grpc.StatusCode.INVALID_ARGUMENT)]:
                    try:
                        read(other_scope, cursor)
                    except grpc.RpcError as error:
                        require(error.code() == expected, 'invalid subscription scope rejected')
                    else:
                        raise AssertionError('invalid subscription scope accepted')
            revoke = identity_pb2.IdentityRevokeAssignmentRequest(
                context=context(), assignment_id=assignment.assignment_id, expected_version=2)
            require(identity_stub.RevokeAssignment(revoke, timeout=10).version == 3,
                    'revoke advances assignment version')
            require(identity_stub.RevokeAssignment(revoke, timeout=10).version == 3,
                    'revoke retry returns original version')
            require(not list_account_grants(account_scope), 'revoked assignment is no longer listed')

            change = watch_one(subscribed, initial.cursor)
            require(change.HasField('invalidation') and not change.resync_required and
                    change.invalidation.principal_id == enrolled_admin_principal and
                    change.invalidation.scope == account_scope and
                    change.invalidation.cursor.scope == subscribed and
                    change.invalidation.cursor.sequence > initial.cursor.sequence and
                    change.invalidation.authorization_version > 0,
                    'watch resumes at the revoke invalidation')
            current = snapshot(subscribed, change.invalidation.cursor)
            require(current.cursor.sequence >= change.invalidation.cursor.sequence and
                    not any(row.assignment_id == assignment.assignment_id
                            for row in current.assignments), 'revoked grant absent from snapshot')
            denied = None
            try:
                get_account()
            except grpc.RpcError as error:
                denied = error.code()
            require(denied in (grpc.StatusCode.PERMISSION_DENIED,
                               grpc.StatusCode.UNAUTHENTICATED),
                    'revoked assignment must fail closed')
            issuance_denied = None
            try:
                issue_delegation()
            except grpc.RpcError as error:
                issuance_denied = error.code()
            require(issuance_denied in (grpc.StatusCode.PERMISSION_DENIED,
                                        grpc.StatusCode.UNAUTHENTICATED),
                    'revoked assignment cannot mint new delegation')

            # P14m: Control-issued runtime delegation for the catalog-scope sensitive reads.
            catalog = [platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_CATALOG,
                                                id='control')]
            audit_proof = issue_delegation([policy_pb2.PERMISSION_AUDIT_READ],
                                           catalog).delegation.proof
            require(bool(audit_proof), 'audit delegation proof')

            def audit_filter(page_size=20, occurred_from=None):
                value = runtime_pb2.RuntimeAuditFilter(
                    scope=platform_pb2.ResourceScope(resources=catalog),
                    page=platform_pb2.SnapshotPage(page_size=page_size))
                if occurred_from is not None:
                    value.occurred_from.CopyFrom(occurred_from)
                return value

            # Success with real data: earlier account reads/deletes/restores wrote runtime audit.
            data_page = runtime_stub.ListAudit(runtime_pb2.RuntimeListAuditRequest(
                context=context(delegation=audit_proof), filter=audit_filter()), timeout=10)
            require(len(data_page.entries) >= 1 and data_page.HasField('checked_at') and
                    all(entry.entry_id and entry.method for entry in data_page.entries),
                    'runtime audit data page through real delegation')
            future = timestamp_pb2.Timestamp(seconds=int(time.time()) + 3600)
            empty_page = runtime_stub.ListAudit(runtime_pb2.RuntimeListAuditRequest(
                context=context(delegation=audit_proof),
                filter=audit_filter(occurred_from=future)), timeout=10)
            require(len(empty_page.entries) == 0 and empty_page.HasField('checked_at') and
                    empty_page.page.page_size == 0,
                    'authorized empty runtime audit page stays a success, not 401')
            audit_proof_for_logs = issue_delegation([policy_pb2.PERMISSION_LOG_READ],
                                                    catalog).delegation.proof
            logs_page = runtime_stub.ListLogs(runtime_pb2.RuntimeListLogsRequest(
                context=context(delegation=audit_proof_for_logs),
                filter=runtime_pb2.RuntimeAuditFilter(
                    scope=platform_pb2.ResourceScope(resources=catalog),
                    page=platform_pb2.SnapshotPage(page_size=20))), timeout=10)
            require(logs_page.HasField('checked_at'), 'runtime log page through real delegation')
            # Permission mismatch: a log.read delegation cannot read audit.
            audit_denied = None
            try:
                runtime_stub.ListAudit(runtime_pb2.RuntimeListAuditRequest(
                    context=context(delegation=audit_proof_for_logs),
                    filter=audit_filter()), timeout=10)
            except grpc.RpcError as error:
                audit_denied = error.code()
            require(audit_denied == grpc.StatusCode.PERMISSION_DENIED,
                    'runtime audit requires audit.read, not log.read')
            # Structural expiry: tamper the unverified claims expiry; Runtime must reject before
            # any query (real cryptographic verification remains Identity CheckAuthorization).
            import base64
            header, payload, signature = audit_proof.split('.')
            claims = json.loads(base64.urlsafe_b64decode(
                payload + '=' * (-len(payload) % 4)))
            claims['iat'] = claims['nbf'] = claims['exp'] = 1
            expired_payload = base64.urlsafe_b64encode(
                json.dumps(claims, separators=(',', ':')).encode()).rstrip(b'=').decode()
            expired_proof = header + '.' + expired_payload + '.' + signature
            expired_denied = None
            try:
                runtime_stub.ListAudit(runtime_pb2.RuntimeListAuditRequest(
                    context=context(delegation=expired_proof), filter=audit_filter()),
                    timeout=10)
            except grpc.RpcError as error:
                expired_denied = error.code()
            require(expired_denied == grpc.StatusCode.UNAUTHENTICATED,
                    'expired/tampered delegation rejected before query')
            admin_credential = json.loads((root / 'enrollment.json').read_text())[
                'password_credential_id']
            identity_stub.RevokeCredential(identity_pb2.IdentityRevokeCredentialRequest(
                context=context(), credential_id=admin_credential,
                expected_version=1), timeout=10)
            next_change = watch_one(subscribed, change.invalidation.cursor)
            require(next_change.HasField('invalidation') and
                    next_change.invalidation.cursor.scope == subscribed and
                    next_change.invalidation.cursor.sequence > change.invalidation.cursor.sequence and
                    next_change.invalidation.principal_id == enrolled_admin_principal,
                    'multi-resource watch resumes after a single-resource event')
            login_denied = None
            try:
                identity_stub.Login(identity_pb2.IdentityLoginRequest(
                    context=context(), username='administrator', password=password), timeout=10)
            except grpc.RpcError as error:
                login_denied = error.code()
            require(login_denied == grpc.StatusCode.UNAUTHENTICATED,
                    'revoked administrator credential rejected')

            # ---- v1.1 Host gate: the real Identity service decides the narrow Runtime gate check
            # over actual mTLS. Runtime's own certificate calls Identity; the Host leaf fingerprint
            # and exact RESOURCE_HOST binding/grant are read from current Identity storage.
            hosts = bootstrap_fixture.HOST_STATE
            host_a, host_b = hosts['host-1'], hosts['host-2']
            runtime_gate_channel = channel(identity_endpoint, tls, 'runtime.pem', 'runtime.key')
            try:
                runtime_gate_stub = identity_pb2_grpc.IdentityServiceStub(runtime_gate_channel)

                def gate_request(host, certificate_name):
                    der = ssl.PEM_cert_to_DER_cert(
                        (tls / certificate_name).read_text())
                    return identity_pb2.IdentityCheckHostGateAuthorizationRequest(
                        context=context(),
                        host=platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_HOST,
                                                      id=host['host_id']),
                        host_certificate_sha256=hashlib.sha256(der).digest())

                def host_gate(host, certificate_name, stub=None):
                    return (stub or runtime_gate_stub).CheckHostGateAuthorization(
                        gate_request(host, certificate_name), timeout=10)

                allowed = host_gate(host_a, 'host-1.pem')
                require(allowed.decision.allowed and
                        allowed.decision.authorization_version > 0 and
                        allowed.decision.HasField('checked_at') and
                        allowed.host_credential_version >= 1 and
                        allowed.host_principal_version >= 1,
                        'Host gate allows the exact current Host leaf and grant')
                wrong_leaf = gate_request(host_a, 'host-1.pem')
                wrong_leaf.host_certificate_sha256 = bytes(
                    [wrong_leaf.host_certificate_sha256[0] ^ 1]) + \
                    wrong_leaf.host_certificate_sha256[1:]
                try:
                    runtime_gate_stub.CheckHostGateAuthorization(wrong_leaf, timeout=10)
                except grpc.RpcError as error:
                    require(error.code() == grpc.StatusCode.UNAUTHENTICATED,
                            'wrong Host leaf fingerprint denied')
                else:
                    raise AssertionError('wrong Host leaf fingerprint accepted')
                try:
                    host_gate(host_b, 'host-1.pem')
                except grpc.RpcError as error:
                    require(error.code() == grpc.StatusCode.UNAUTHENTICATED,
                            'cross-Host certificate binding denied')
                else:
                    raise AssertionError('cross-Host certificate binding accepted')
                missing = host_gate(host_b, 'host-2.pem')
                require(not missing.decision.allowed and missing.decision.HasField('denial') and
                        missing.decision.denial.code == common_pb2.PERMISSION_DENIED,
                        'Host without exact host.execute gets a typed denial decision')
                try:
                    host_gate(host_a, 'host-1.pem', stub=identity_stub)
                except grpc.RpcError as error:
                    require(error.code() == grpc.StatusCode.UNAUTHENTICATED,
                            'non-Runtime caller denied')
                else:
                    raise AssertionError('non-Runtime caller accepted')
                identity_stub.RevokeAssignment(identity_pb2.IdentityRevokeAssignmentRequest(
                    context=context(), assignment_id=host_a['assignment_id'],
                    expected_version=1), timeout=10)
                revoked = host_gate(host_a, 'host-1.pem')
                require(not revoked.decision.allowed and revoked.decision.HasField('denial') and
                        revoked.decision.denial.code == common_pb2.PERMISSION_DENIED,
                        'revoked exact host.execute is denied')
                identity_stub.RevokeCredential(identity_pb2.IdentityRevokeCredentialRequest(
                    context=context(), credential_id=host_a['credential_id'],
                    expected_version=1), timeout=10)
                try:
                    host_gate(host_a, 'host-1.pem')
                except grpc.RpcError as error:
                    require(error.code() == grpc.StatusCode.UNAUTHENTICATED,
                            'revoked Host credential denied')
                else:
                    raise AssertionError('revoked Host credential accepted')
                print('P05 Host gate over real mTLS/Identity storage passed')
            finally:
                runtime_gate_channel.close()

            # The control peer must still be verified against live Identity storage on a
            # receipt replay. Only the owned fixture's Identity DB role loses login.
            run_sql(identity_sql, 'ALTER ROLE p03_identity_runtime NOLOGIN')
            try:
                run_sql(identity_sql, "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                                     "WHERE usename='p03_identity_runtime' AND datname='p03_identity'")
                list_request = identity_pb2.IdentityListAssignmentsRequest(
                    principal_id=enrolled_admin_principal, scope=account_scope)
                for rpc, req in [(identity_stub.ListAssignments, list_request),
                                 (identity_stub.SetAssignment, create),
                                 (identity_stub.RevokeAssignment, revoke)]:
                    old_key = req.context.idempotency_key
                    req.context.CopyFrom(context())
                    if old_key:
                        req.context.idempotency_key = old_key
                    try:
                        rpc(req, timeout=5)
                    except grpc.RpcError as error:
                        detail = dict(error.trailing_metadata()).get('grpc-status-details-bin')
                        require(error.code() == grpc.StatusCode.UNAVAILABLE and detail and
                                platform_pb2.RpcFailure.FromString(detail).error.code ==
                                common_pb2.UPSTREAM_UNAVAILABLE,
                                'assignment dependency rejection must carry upstream failure')
                    else:
                        raise AssertionError('assignment RPC succeeded without Identity storage')
            finally:
                run_sql(identity_sql, 'ALTER ROLE p03_identity_runtime LOGIN')

            identity.send_signal(signal.SIGTERM)
            require(identity.wait(timeout=10) == 0, 'identity graceful stop')
            require(wait_ready(probe_port, False, 20.0),
                    'runtime readiness must fail closed when Identity is unavailable')
            require(runtime.poll() is None, 'runtime process stays alive without Identity')
            # A Runtime configured without identity_endpoint never accepts business commands and is
            # not ready: the missing authorization dependency is explicit fail-closed configuration.
            # The database writer lease is single-process, so stop the authorized runtime first.
            runtime.send_signal(signal.SIGTERM)
            require(runtime.wait(timeout=10) == 0, 'runtime graceful stop')
            fallback_config = dict(config)
            del fallback_config['identity_endpoint']
            fallback_path = root / 'runtime-no-identity.json'
            fallback_path.write_text(json.dumps(fallback_config))
            fallback_path.chmod(0o600)
            fallback, fallback_state = daemon(runtime_binary, fallback_path)
            children.append(fallback)
            require(fallback_state.get('ready') == 'false', 'missing Identity config is not ready')
            require(not wait_ready(int(fallback_state['probe_port']), True, 2.0),
                    'missing Identity config never becomes ready')
            fallback_denied = None
            fallback_channel = channel('127.0.0.1:' + fallback_state['grpc_port'], tls)
            try:
                runtime_pb2_grpc.RuntimeServiceStub(fallback_channel).GetAccount(
                    runtime_pb2.RuntimeGetAccountRequest(
                        context=context(delegation=proof),
                        resource=platform_pb2.ResourceRef(kind=platform_pb2.RESOURCE_ACCOUNT,
                                                          id=account_id)), timeout=10)
            except grpc.RpcError as error:
                fallback_denied = error.code()
            finally:
                fallback_channel.close()
            require(fallback_denied in (grpc.StatusCode.UNAUTHENTICATED,
                                        grpc.StatusCode.UNAVAILABLE,
                                        grpc.StatusCode.PERMISSION_DENIED),
                    'fail-closed authorizer rejects without fake success')
        finally:
            identity_channel.close()
            runtime_channel.close()
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.send_signal(signal.SIGTERM)
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
    print('Real two-process Runtime<->Identity mTLS authorization e2e passed')


def main():
    bootstrap_fixture.main(host_enrollment=True,
                           prepare=prepare, after_bootstrap=lambda root: scenario(
        root, int(sys.argv[2]), Path(sys.argv[6]),
        [str(Path(value).resolve()) for value in sys.argv[7:9]]))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        import grpc
        import traceback
        frames = traceback.extract_tb(error.__traceback__)
        local = next((frame for frame in reversed(frames) if frame.filename.endswith((
            'runtime_exact_accounts_test.py', 'runtime_catalog_management_e2e.py',
            'runtime_instance_management_e2e.py'))),
            next((frame for frame in reversed(frames) if frame.filename.endswith((
                'runtime_identity_e2e_test.py', 'identity_bootstrap_test.py'))), frames[-1]))
        result = error.code().name if isinstance(error, grpc.RpcError) else type(error).__name__
        # Never print exception text: RPC errors and fixture inputs can contain reusable secrets.
        print(f'P05 exact resource failure at {Path(local.filename).name}:{local.lineno}: {result}',
              file=sys.stderr)
        sys.exit(1)
