"""Public Identity activation orchestration; no SQL, real credentials or network."""
from contextlib import contextmanager
import json
import stat
import uuid

import pytest

import instance_identity as enrollment
import layout as lm


@pytest.fixture
def fixture(desktop_layout, monkeypatch):
    identity, platform = enrollment._protocol(desktop_layout)
    instance_id, principal_id, credential_id = (str(uuid.uuid4()) for _ in range(3))

    class Api:
        registration_keys = []
        rotation_keys = []
        rotations = 0
        principal_state = platform.LIFECYCLE_DISABLED
        credential_state = identity.CREDENTIAL_PENDING
        credential_version = 1
        fail_registered_once = False
        fail_rotated_once = False
        wrong_binding = False
        wrong_kind = False
        secret = b'private-activation-secret'

        def principal(self):
            return identity.PrincipalRecord(principal_id=principal_id,
                principal_kind='service' if self.wrong_kind else 'plugin',
                binding=platform.ResourceRef(kind=platform.RESOURCE_INSTANCE,
                    id=str(uuid.uuid4()) if self.wrong_binding else instance_id),
                state=self.principal_state, version=self.credential_version)

        def credential(self):
            return identity.CredentialStatus(credential_id=credential_id, principal_id=principal_id,
                binding=platform.ResourceRef(kind=platform.RESOURCE_INSTANCE, id=instance_id),
                state=self.credential_state, version=self.credential_version)

        def RegisterPrincipal(self, request, timeout):
            self.registration_keys.append(request.context.idempotency_key)
            assert request.principal_kind == 'plugin' and list(request.allowed_services) == ['runtime']
            assert request.binding.id == instance_id and timeout == 10
            if self.fail_registered_once:
                self.fail_registered_once = False
                raise enrollment.InstanceIdentityError('identity_deadline_exceeded', 'response lost')
            return identity.IdentityRegisterPrincipalResponse(principal=self.principal(),
                                                               initial_credential=self.credential())

        def GetPrincipalStatus(self, request, timeout):
            assert request.principal_id == principal_id
            return identity.IdentityGetPrincipalStatusResponse(principal=self.principal())

        def GetCredentialStatus(self, request, timeout):
            assert request.credential_id == credential_id
            return identity.IdentityGetCredentialStatusResponse(credential=self.credential())

        def RotateCredential(self, request, timeout):
            self.rotation_keys.append(request.context.idempotency_key)
            assert request.expected_version == 1 and request.credential_id == credential_id
            if self.credential_version == 1:
                self.rotations += 1
                self.credential_version = 2
                self.credential_state = identity.CREDENTIAL_ACTIVE
                self.principal_state = platform.LIFECYCLE_ACTIVE
            else:
                assert self.rotation_keys[-1] == self.rotation_keys[0], 'retry changed command identity'
            if self.fail_rotated_once:
                self.fail_rotated_once = False
                raise enrollment.InstanceIdentityError('identity_deadline_exceeded', 'response lost')
            return identity.IdentityRotateCredentialResponse(delivery=identity.CredentialDelivery(
                credential_id=credential_id, version=2, new_secret=self.secret,
                delivery_receipt_id='delivery-receipt'))

    api = Api()
    @contextmanager
    def connection(layout):
        yield api
    monkeypatch.setattr(enrollment, '_connection', connection)
    monkeypatch.setattr(enrollment, '_protocol', lambda layout: (identity, platform))
    return desktop_layout, instance_id, api, identity, platform


def test_registration_activation_is_private_and_does_not_repeat_rotation(fixture):
    layout, instance, api, _, _ = fixture
    first = enrollment.register_instance_identity(layout, None, instance)
    second = enrollment.register_instance_identity(layout, None, instance)
    assert first == second and first['active'] is True
    assert len(api.registration_keys) == 1 and len(api.rotation_keys) == 1 and api.rotations == 1
    secret = layout.secret('instance-identity-' + instance + '.token')
    assert secret.read_bytes() == api.secret
    assert stat.S_IMODE(secret.stat().st_mode) == 0o600
    assert api.secret.decode() not in json.dumps(first)
    assert api.secret.decode() not in (layout.config_dir / 'instance-identities.json').read_text()


def test_lost_registration_response_reuses_persisted_command(fixture):
    layout, instance, api, _, _ = fixture
    api.fail_registered_once = True
    with pytest.raises(enrollment.InstanceIdentityError):
        enrollment.register_instance_identity(layout, None, instance)
    result = enrollment.register_instance_identity(layout, None, instance)
    assert result['active']
    assert len(api.registration_keys) == 2 and len(set(api.registration_keys)) == 1
    assert api.rotations == 1


def test_lost_activation_response_replays_without_rotating_again(fixture):
    layout, instance, api, _, _ = fixture
    api.fail_rotated_once = True
    with pytest.raises(enrollment.InstanceIdentityError):
        enrollment.register_instance_identity(layout, None, instance)
    assert enrollment.register_instance_identity(layout, None, instance)['active']
    assert len(api.rotation_keys) == 2 and len(set(api.rotation_keys)) == 1 and api.rotations == 1


def test_activation_delivery_write_failure_can_replay(fixture, monkeypatch):
    layout, instance, api, _, _ = fixture
    original = lm.write_private_bytes
    def failed(*args, **kwargs):
        raise OSError('disk full')
    monkeypatch.setattr(lm, 'write_private_bytes', failed)
    with pytest.raises(OSError):
        enrollment.register_instance_identity(layout, None, instance)
    monkeypatch.setattr(lm, 'write_private_bytes', original)
    assert enrollment.register_instance_identity(layout, None, instance)['active']
    assert api.rotations == 1 and len(set(api.rotation_keys)) == 1


@pytest.mark.parametrize('changed', ['wrong_binding', 'wrong_kind'])
def test_existing_identity_is_rechecked_before_use(fixture, changed):
    layout, instance, api, _, _ = fixture
    enrollment.register_instance_identity(layout, None, instance)
    setattr(api, changed, True)
    with pytest.raises(enrollment.InstanceIdentityError) as error:
        enrollment.register_instance_identity(layout, None, instance)
    assert error.value.code == 'identity_binding_mismatch'
    assert api.rotations == 1


@pytest.mark.parametrize('state', ['revoked', 'disabled'])
def test_revoked_or_disabled_identity_is_not_revived(fixture, state):
    layout, instance, api, identity, platform = fixture
    enrollment.register_instance_identity(layout, None, instance)
    if state == 'revoked':
        api.credential_state = identity.CREDENTIAL_REVOKED
    else:
        api.principal_state = platform.LIFECYCLE_DISABLED
    with pytest.raises(enrollment.InstanceIdentityError) as error:
        enrollment.register_instance_identity(layout, None, instance)
    assert error.value.code == 'identity_activation_invalid' and api.rotations == 1


def test_unused_bootstrap_expiry_does_not_rotate_or_disable_active_principal(fixture):
    layout, instance, api, identity, _ = fixture
    enrollment.register_instance_identity(layout, None, instance)
    api.credential_state = identity.CREDENTIAL_EXPIRED
    result = enrollment.register_instance_identity(layout, None, instance)
    assert result['active'] and result['credential_state'] == 'CREDENTIAL_EXPIRED'
    assert api.rotations == 1


def test_instance_identifier_cannot_escape_private_state_directory(desktop_layout):
    with pytest.raises(enrollment.InstanceIdentityError):
        enrollment.register_instance_identity(desktop_layout, None, '../foreign')
    assert not desktop_layout.data_dir.exists()


def test_activation_delivery_symlink_refused_before_rpc(fixture, tmp_path):
    layout, instance, api, _, _ = fixture
    layout.ensure()
    foreign = tmp_path / 'foreign'
    foreign.write_text('untouched')
    layout.secret('instance-identity-' + instance + '.token').symlink_to(foreign)
    with pytest.raises(enrollment.InstanceIdentityError):
        enrollment.register_instance_identity(layout, None, instance)
    assert foreign.read_text() == 'untouched' and api.rotations == 0


def test_rpc_failure_does_not_expose_service_error_details():
    import grpc
    class Rejected(grpc.RpcError):
        def code(self):
            return grpc.StatusCode.PERMISSION_DENIED
        def details(self):
            return 'private-activation-secret'
    def call(request, timeout):
        raise Rejected()
    with pytest.raises(enrollment.InstanceIdentityError) as error:
        enrollment._call(call, None)
    assert error.value.code == 'identity_permission_denied'
    assert 'private-activation-secret' not in error.value.detail
