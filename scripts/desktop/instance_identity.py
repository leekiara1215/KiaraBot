"""Enroll an instance through Identity's public, authorized principal RPCs.

The installer must first grant its Control peer exact INSTANCE principal.manage
and principal.read. This module grants no permissions and performs no SQL. The
resulting principal still needs explicit assignments from the offline owner tool.
"""
from contextlib import contextmanager
import fcntl
import os
import time
import uuid

import layout as lm


class InstanceIdentityError(Exception):
    def __init__(self, code, detail):
        self.code = code
        self.detail = detail
        super().__init__(detail)


def _fail(code, detail):
    raise InstanceIdentityError('identity_' + code, detail)


def _uuid(value):
    try:
        parsed = uuid.UUID(value)
    except (ValueError, TypeError, AttributeError):
        _fail('instance_invalid', 'Instance identity requires a canonical UUID.')
    if str(parsed) != value or parsed.version != 4:
        _fail('instance_invalid', 'Instance identity requires a canonical UUIDv4.')
    return value


def _protocol(layout):
    # The deployment loader resolves packaged generated modules without letting
    # the historical desktop kiarabot.py shadow their package namespace.
    import delegations
    delegations.load_refresher(layout)
    from kiarabot.v1 import identity_pb2, platform_pb2
    return identity_pb2, platform_pb2


@contextmanager
def _connection(layout):
    import grpc
    from kiarabot.v1 import identity_pb2_grpc
    credentials = grpc.ssl_channel_credentials(
        root_certificates=layout.tls('ca.pem').read_bytes(),
        private_key=lm.read_private_file(layout.tls('control.key')).encode(),
        certificate_chain=layout.tls('control.pem').read_bytes())
    port = layout.load_endpoints()['ports']['identity_grpc']
    with grpc.secure_channel('localhost:%d' % port, credentials) as channel:
        yield identity_pb2_grpc.IdentityServiceStub(channel)


def _context(platform, key=''):
    from google.protobuf.timestamp_pb2 import Timestamp
    deadline = Timestamp()
    deadline.FromNanoseconds(int((time.time() + 10) * 1e9))
    return platform.RequestContext(request_id=str(uuid.uuid4()), trace_id=str(uuid.uuid4()),
                                   idempotency_key=key, deadline=deadline)


def _call(method, request):
    import grpc
    try:
        return method(request, timeout=10)
    except grpc.RpcError as error:
        # Never expose RPC details, a credential delivery or certificate material.
        _fail(error.code().name.lower(), 'Identity principal operation failed (%s).' % error.code().name)


def _binding(record, platform, instance_id):
    return record.binding.kind == platform.RESOURCE_INSTANCE and record.binding.id == instance_id


def register_instance_identity(layout, client, instance_id):
    """Return checked IDs/versions, never secret bytes, after one-time activation.

    ``client`` is the outer operation's existing Control client. These principal
    RPCs authenticate the Control mTLS peer directly, so its browser session is
    deliberately not forwarded. No registration or rotation bypasses Identity's
    exact-resource authorization. Retries reuse durable command identities.
    """
    del client
    _uuid(instance_id)
    layout.ensure()
    identity, platform = _protocol(layout)
    path = layout.config_dir / 'instance-identities.json'
    descriptor = os.open(layout.config_dir / '.instance-identities.lock',
                         os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            _fail('operation_in_progress', 'Another instance identity operation is running.')
        document = lm.read_private_json(path, required=False) or {'schema_version': 1, 'instances': {}}
        if document.get('schema_version') != 1 or not isinstance(document.get('instances'), dict):
            _fail('state_invalid', 'Instance identity record is malformed.')
        records = document['instances']
        record = records.get(instance_id)
        if record is None:
            record = {
                'register_key': str(uuid.uuid5(uuid.NAMESPACE_URL, 'kiarabot:principal:' + instance_id)),
                'rotate_key': str(uuid.uuid5(uuid.NAMESPACE_URL, 'kiarabot:activate:' + instance_id)),
            }
            records[instance_id] = record
            lm.write_private_json(path, document)
        if (not isinstance(record, dict) or not isinstance(record.get('register_key'), str)
                or not isinstance(record.get('rotate_key'), str)):
            _fail('state_invalid', 'Instance identity command record is malformed.')
        secret_file = layout.secret('instance-identity-' + instance_id + '.token')
        if secret_file.is_symlink():
            _fail('state_invalid', 'Activation delivery must not be a symbolic link.')
        if secret_file.exists() and not lm.read_private_file(secret_file):
            _fail('secret_missing', 'The activation delivery is empty; retain command identity for recovery.')
        with _connection(layout) as api:
            if not record.get('principal_id'):
                registered = _call(api.RegisterPrincipal, identity.IdentityRegisterPrincipalRequest(
                    context=_context(platform, record['register_key']), principal_kind='plugin',
                    binding=platform.ResourceRef(kind=platform.RESOURCE_INSTANCE, id=instance_id),
                    allowed_services=['runtime']))
                principal, credential = registered.principal, registered.initial_credential
                if (principal.principal_kind != 'plugin' or not _binding(principal, platform, instance_id)
                        or not _binding(credential, platform, instance_id)
                        or credential.principal_id != principal.principal_id
                        or credential.state != identity.CREDENTIAL_PENDING or credential.version != 1):
                    _fail('binding_mismatch', 'Identity registration did not match the requested instance.')
                record.update(principal_id=_uuid(principal.principal_id),
                              credential_id=_uuid(credential.credential_id), initial_version=credential.version)
                lm.write_private_json(path, document)
            principal_id, credential_id = _uuid(record.get('principal_id')), _uuid(record.get('credential_id'))
            if record.get('initial_version') != 1:
                _fail('state_invalid', 'Initial credential version is invalid.')

            def current():
                principal = _call(api.GetPrincipalStatus, identity.IdentityGetPrincipalStatusRequest(
                    context=_context(platform), principal_id=principal_id)).principal
                credential = _call(api.GetCredentialStatus, identity.IdentityGetCredentialStatusRequest(
                    context=_context(platform), credential_id=credential_id)).credential
                if (principal.principal_id != principal_id or principal.principal_kind != 'plugin'
                        or not _binding(principal, platform, instance_id)
                        or credential.credential_id != credential_id or credential.principal_id != principal_id
                        or not _binding(credential, platform, instance_id)):
                    _fail('binding_mismatch', 'Current Identity records belong to a different instance or kind.')
                return principal, credential

            principal, credential = current()
            pending = (principal.state == platform.LIFECYCLE_DISABLED
                       and credential.state == identity.CREDENTIAL_PENDING and credential.version == 1)
            replay_missing_secret = (principal.state == platform.LIFECYCLE_ACTIVE
                                     and credential.state == identity.CREDENTIAL_ACTIVE
                                     and credential.version == 2 and not secret_file.exists())
            if pending or replay_missing_secret:
                # The same key/expected version replays a lost delivery; it never
                # rotates an already activated credential into a fresh version.
                delivery = _call(api.RotateCredential, identity.IdentityRotateCredentialRequest(
                    context=_context(platform, record['rotate_key']), credential_id=credential_id,
                    expected_version=record['initial_version'])).delivery
                if delivery.credential_id != credential_id or delivery.version != 2 or not delivery.new_secret:
                    _fail('activation_invalid', 'Identity credential activation returned an unexpected version.')
                lm.write_private_bytes(secret_file, delivery.new_secret)
                delivery.ClearField('new_secret')
                principal, credential = current()
            if principal.state != platform.LIFECYCLE_ACTIVE or credential.state not in (
                    identity.CREDENTIAL_ACTIVE, identity.CREDENTIAL_EXPIRED):
                _fail('activation_invalid', 'Instance identity is not active; revoked or disabled identities are not revived.')
            # Expiry of this unused workload token does not undo principal
            # activation. Parent delegation uses the administrator session and
            # explicit assignments, not this token. Never silently rotate it.
            if not secret_file.exists():
                _fail('secret_missing', 'The activation delivery is missing; retain command identity for recovery.')
            lm.read_private_file(secret_file)
            record.update(principal_version=principal.version, credential_version=credential.version,
                          credential_state=identity.CredentialState.Name(credential.state), active=True)
            lm.write_private_json(path, document)
            return {'principal_id': principal_id, 'credential_id': credential_id,
                    'principal_version': principal.version, 'credential_version': credential.version,
                    'credential_state': record['credential_state'], 'active': True}
    finally:
        os.close(descriptor)
