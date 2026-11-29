#!/usr/bin/env python3
"""Plugin package registration and Control-side installation/instance/desired-state flows.

Two layers are kept apart on purpose:

* **package layer (offline, trial-safe):** read ``plugins/<name>/plugin.json``, validate it against
  the frozen v1 vocabulary, render the *canonical protobuf* bytes of ``PluginManifest`` and hash
  them. Runtime stores exactly these bytes on ``CreateInstallation`` (``runtime_rpc.cpp:1314-1324``
  serializes the request manifest) and later hands ``sha256(installation.manifest)`` to the Host as
  the package digest (``host_command_snapshot.cpp:44-73``). The Host only launches a package whose
  configured ``sha256`` equals that digest, so the desktop side must use the same canonical bytes;
  ``package``/``hash`` produce exactly that value. No Control/Runtime call happens here - the
  ``--trial-only`` outputs are explicitly not a "plugin enabled" claim.
* **Control layer (product path):** create the installation, create the managed instance
  (with a kind-level instance bootstrap recipient), then set the instance desired state. Every
  call goes through :class:`messaging.ControlClient` and propagates stable codes; a blocked chain
  (missing exact authorization, empty Core launch profile, ...) is reported, never faked.

``validate`` catches local packaging mistakes without any network access.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import sys
import uuid

DESKTOP_DIR = Path(__file__).resolve().parent
REPO_ROOT = DESKTOP_DIR.parents[1]
PLUGINS_DIR = REPO_ROOT / "plugins"

API_VERSION = "kiarabot.plugin.v1"
SUPPORTED_RUNTIMES = {"python-rpc"}
SUPPORTED_ISOLATION = {"process"}
SUBSCRIPTIONS = {
    "event.message.received", "event.message.sent", "event.group.member.changed",
    "event.friend.request", "event.adapter.status.changed", "event.timer.triggered",
}
PERMISSIONS = {
    "message.read", "message.send", "message.react", "message.delete", "member.read",
    "request.read", "adapter.read", "task.schedule", "task.read", "model.chat", "storage.namespace",
    "member.mute", "member.kick", "request.approve",
}
MANIFEST_FIELDS = ("id", "name", "version", "api_version", "runtime", "entrypoint",
                   "capabilities", "permissions", "dependencies", "config_schema",
                   "isolation", "ordered")

PACKAGE_REGISTRY_NAME = "plugin-packages.json"
INSTANCE_REGISTRY_NAME = "plugin-instances.json"


class PluginError(Exception):
    """Stable plugin packaging/deployment failure."""

    def __init__(self, code, detail=""):
        self.code = code
        self.detail = detail
        super().__init__("%s: %s" % (code, detail) if detail else code)

    def as_dict(self):
        value = {"outcome": "failed", "code": self.code}
        if self.detail:
            value["detail"] = self.detail
        return value


# -- canonical PluginManifest protobuf encoding --------------------------------------------

def _varint(value):
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _string_field(number, value):
    if not value:
        return b""
    encoded = value.encode("utf-8")
    return _varint((number << 3) | 2) + _varint(len(encoded)) + encoded


def canonical_manifest_bytes(manifest):
    """Deterministic proto3 encoding of ``PluginManifest`` (fields 1-12, ascending order).

    This mirrors protobuf's standard serialization for a message without maps/extensions: scalars
    and strings in field-number order, empty/default values omitted, repeated strings in order.
    Runtime stores the wire bytes of the same message, so this is the only value the Host package
    digest may be computed from.
    """
    if not isinstance(manifest, dict):
        raise PluginError("invalid_manifest", "manifest must be an object")
    out = bytearray()
    for number, name in ((1, "id"), (2, "name"), (3, "version"), (4, "api_version"),
                         (5, "runtime"), (6, "entrypoint")):
        value = manifest.get(name)
        if value is None:
            continue
        if not isinstance(value, str):
            raise PluginError("invalid_manifest", "%s must be a string" % name)
        out.extend(_string_field(number, value))
    for number, name in ((7, "capabilities"), (8, "permissions"), (9, "dependencies")):
        values = manifest.get(name) or []
        if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
            raise PluginError("invalid_manifest", "%s must be a string list" % name)
        for item in values:
            out.extend(_string_field(number, item))
    config_schema = manifest.get("config_schema")
    if config_schema:
        if not isinstance(config_schema, str):
            raise PluginError("invalid_manifest", "config_schema must be a string")
        # Not implemented in v1: only "" or "{}" is accepted; still serialize what was asked.
        out.extend(_string_field(10, config_schema))
    isolation = manifest.get("isolation")
    if isolation:
        out.extend(_string_field(11, isolation))
    if manifest.get("ordered") is True:
        out.extend(_varint((12 << 3) | 0) + b"\x01")
    return bytes(out)


def manifest_sha256(manifest):
    import hashlib

    return hashlib.sha256(canonical_manifest_bytes(manifest)).hexdigest()


# -- plugin package ------------------------------------------------------------------------

def _require_regular(path, label):
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise PluginError("%s_missing" % label, str(path)) from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise PluginError("%s_not_regular" % label, str(path))
    return path


class PluginPackage:
    """One local plugin package (``plugins/<name>/plugin.json`` + entrypoint module)."""

    def __init__(self, root, *, launch_profile="python"):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise PluginError("plugin_root_missing", str(self.root))
        manifest_path = _require_regular(self.root / "plugin.json", "plugin_manifest")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except ValueError:
            raise PluginError("plugin_manifest_malformed", str(manifest_path)) from None
        if not isinstance(manifest, dict):
            raise PluginError("plugin_manifest_malformed", "manifest must be an object")
        unknown = set(manifest) - set(MANIFEST_FIELDS)
        if unknown:
            raise PluginError("plugin_manifest_unknown_fields", ",".join(sorted(unknown)))
        self.manifest = manifest
        self.launch_profile = launch_profile
        self._validate()

    def _validate(self):
        manifest = self.manifest
        for name in ("id", "name", "version", "api_version", "runtime", "entrypoint"):
            value = manifest.get(name)
            if not isinstance(value, str) or not value:
                raise PluginError("plugin_manifest_invalid", "missing %s" % name)
        if manifest["api_version"] != API_VERSION:
            raise PluginError("plugin_manifest_invalid", "api_version must be %s" % API_VERSION)
        if manifest["runtime"] not in SUPPORTED_RUNTIMES:
            raise PluginError("plugin_manifest_invalid",
                              "runtime %r is not implemented" % manifest["runtime"])
        isolation = manifest.get("isolation", "process")
        if isolation not in SUPPORTED_ISOLATION:
            raise PluginError("plugin_manifest_invalid",
                              "isolation %r is not implemented" % isolation)
        if not isinstance(manifest.get("ordered", False), bool):
            raise PluginError("plugin_manifest_invalid", "ordered must be a boolean")
        capabilities = manifest.get("capabilities") or []
        if not isinstance(capabilities, list) or not all(
                isinstance(item, str) and item in SUBSCRIPTIONS for item in capabilities):
            raise PluginError("plugin_manifest_invalid",
                              "capabilities must be frozen subscription names")
        permissions = manifest.get("permissions") or []
        if not isinstance(permissions, list) or not all(
                isinstance(item, str) and item in PERMISSIONS for item in permissions):
            raise PluginError("plugin_manifest_invalid",
                              "permissions must be frozen permission names")
        if manifest.get("dependencies"):
            raise PluginError("plugin_manifest_invalid", "dependencies are not implemented in v1")
        config_schema = manifest.get("config_schema")
        if config_schema not in (None, "", "{}"):
            raise PluginError("plugin_manifest_invalid",
                              "config_schema must be empty or '{}' in v1")
        module, _, factory = manifest["entrypoint"].partition(":")
        if not module or not factory or not module.replace("_", "").isalnum():
            raise PluginError("plugin_manifest_invalid", "entrypoint must be module:factory")
        module_file = self.root / (module.replace(".", "/") + ".py")
        if not module_file.is_file():
            raise PluginError("plugin_entrypoint_missing", str(module_file))
        # The package root itself must not be a symlink escape.
        if self.root.is_symlink():
            raise PluginError("plugin_root_symlink", str(self.root))

    @property
    def sha256(self):
        return manifest_sha256(self.manifest)

    def package_record(self):
        return {
            "plugin_type_id": self.manifest["id"],
            "root": str(self.root),
            "sha256": self.sha256,
            "launch_profile": self.launch_profile,
            "allowed_argument_names": [],
            "name": self.manifest["name"],
            "version": self.manifest["version"],
            "capabilities": list(self.manifest.get("capabilities") or []),
            "permissions": list(self.manifest.get("permissions") or []),
            "entrypoint": self.manifest["entrypoint"],
        }

    def to_json(self):
        return self.package_record()


def load_package(root, launch_profile="python"):
    return PluginPackage(root, launch_profile=launch_profile)


# -- private registries --------------------------------------------------------------------

def _ensure_private_directory(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise PluginError("directory_unsafe", str(path))
    if info.st_uid != os.getuid():
        raise PluginError("directory_unsafe", "foreign owner: %s" % path)
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(str(path), 0o700)


def _write_private_json(path, document):
    path = Path(path)
    _ensure_private_directory(path.parent)
    temporary = path.parent / (".plugin-%s" % uuid.uuid4().hex)
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(document, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def _read_private_json(path, default):
    path = Path(path)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except ValueError:
        raise PluginError("registry_malformed", str(path)) from None


def package_registry_path(data_dir):
    return Path(data_dir) / "config" / PACKAGE_REGISTRY_NAME


def instance_registry_path(data_dir):
    return Path(data_dir) / "run" / INSTANCE_REGISTRY_NAME


def record_package(data_dir, package):
    path = package_registry_path(data_dir)
    document = _read_private_json(path, {"schema": 1, "packages": []})
    packages = [item for item in document.get("packages", [])
                if item.get("plugin_type_id") != package.manifest["id"]]
    packages.append(package.package_record())
    document = {"schema": 1, "packages": packages}
    _write_private_json(path, document)
    return document


def load_packages(data_dir):
    document = _read_private_json(package_registry_path(data_dir), {"schema": 1, "packages": []})
    return document.get("packages", [])


def record_instance(data_dir, *, installation_id, instance_id, version, desired):
    path = instance_registry_path(data_dir)
    document = _read_private_json(path, {"schema": 1, "instances": []})
    instances = [item for item in document.get("instances", [])
                 if item.get("instance_id") != instance_id]
    instances.append({"installation_id": installation_id, "instance_id": instance_id,
                      "version": str(version), "desired": desired})
    document = {"schema": 1, "instances": instances}
    _write_private_json(path, document)
    return document


def recorded_instance_version(data_dir, instance_id):
    document = _read_private_json(instance_registry_path(data_dir), {"schema": 1, "instances": []})
    for item in document.get("instances", []):
        if item.get("instance_id") == instance_id:
            try:
                return int(item["version"])
            except (KeyError, TypeError, ValueError):
                return None
    return None


def _installation_version(installation):
    state = (installation or {}).get("state") or {}
    try:
        return int(state.get("version") or 0)
    except (TypeError, ValueError):
        return 0


def _instance_state(payload):
    instance = (payload or {}).get("instance") or {}
    state = instance.get("state") or {}
    try:
        version = int(state.get("version") or 0)
    except (TypeError, ValueError):
        version = 0
    return instance, state, version


# -- Control-side flows --------------------------------------------------------------------

def _client(data_dir):
    from messaging import ControlClient, Installation  # noqa: PLC0415 - sibling module

    installation = Installation(data_dir)
    return ControlClient(installation), installation


def install(data_dir, package):
    """``POST /api/v1/installations`` with the canonical manifest (trial: not yet enabled)."""
    client, installation = _client(data_dir)
    created = client.create_installation(
        package.manifest["id"], package.manifest,
        catalog_family="installations",
    )
    installation_id = created["installation_id"]
    record_package(data_dir, package)
    return {
        "outcome": "ok",
        "installation": created,
        "package_sha256": package.sha256,
        "next": "instance --installation-id %s --host-id %s"
                % (installation_id, installation.host_id),
    }


def create_instance(data_dir, *, installation_id, host_id=None, bootstrap_recipient=None):
    client, installation = _client(data_dir)
    payload = client.create_instance(
        installation_id,
        host_id=host_id or installation.host_id,
        bootstrap_recipient_id=bootstrap_recipient,
    )
    instance, state, version = _instance_state(payload)
    instance_id = instance.get("instance_id")
    record_instance(data_dir, installation_id=installation_id, instance_id=instance_id,
                    version=version, desired=state.get("desired"))
    return {"outcome": "ok", "instance": instance,
            "delivery": messaging_delivery_summary(payload.get("delivery")),
            "next": "enable --installation-id %s --instance-id %s" % (installation_id,
                                                                     instance_id)}


def messaging_delivery_summary(delivery):
    if not isinstance(delivery, dict):
        return None
    return {key: delivery.get(key) for key in
            ("delivery_id", "state", "credential_version", "recipient_id", "resource")}


def set_desired(data_dir, *, installation_id, instance_id, desired, expected_version=None):
    client, _ = _client(data_dir)
    if expected_version is None:
        expected_version = recorded_instance_version(data_dir, instance_id)
    if expected_version is None:
        raise PluginError(
            "instance_version_unknown",
            "pass --expected-version (create the instance through this module first)",
        )
    response = client.set_plugin_state(
        installation_id, instance_id, desired, expected_version=expected_version,
    )
    instance, state, version = _instance_state(response)
    record_instance(data_dir, installation_id=installation_id, instance_id=instance_id,
                    version=version, desired=state.get("desired") or desired)
    return {"outcome": "ok", "instance": instance,
            "runtime": (response or {}).get("runtime"),
            "host": (response or {}).get("host"),
            "plugin": (response or {}).get("plugin"),
            "operation": (response or {}).get("operation")}


def provision(data_dir, package, *, bootstrap_recipient=None, expected_version=None):
    """install -> create managed instance -> desired RUNNING; stops at the first stable failure."""
    steps = []
    installed = install(data_dir, package)
    steps.append({"step": "create_installation", "outcome": "ok",
                  "installation_id": installed["installation"]["installation_id"]})
    created = create_instance(
        data_dir, installation_id=installed["installation"]["installation_id"],
        bootstrap_recipient=bootstrap_recipient,
    )
    steps.append({"step": "create_instance", "outcome": "ok",
                  "instance_id": created["instance"]["instance_id"],
                  "delivery": created["delivery"]})
    enabled = set_desired(
        data_dir, installation_id=installed["installation"]["installation_id"],
        instance_id=created["instance"]["instance_id"], desired="DESIRED_RUNNING",
        expected_version=expected_version or created["instance"].get("state", {}).get("version"),
    )
    steps.append({"step": "set_desired_running", "outcome": "ok",
                  "runtime": enabled["runtime"], "host": enabled["host"],
                  "plugin": enabled["plugin"]})
    return {"outcome": "ok", "steps": steps, "enabled": enabled}


# -- CLI -----------------------------------------------------------------------------------

def _print(value):
    print(json.dumps(value, indent=2, sort_keys=True))


def _command_hash(args):
    package = load_package(args.plugin_root, args.launch_profile)
    _print({"outcome": "ok", "plugin_type_id": package.manifest["id"],
            "sha256": package.sha256, "manifest_bytes": len(canonical_manifest_bytes(
                package.manifest)), "manifest": package.manifest})


def _command_validate(args):
    package = load_package(args.plugin_root, args.launch_profile)
    _print({"outcome": "ok", "trial_only": True,
            "plugin_type_id": package.manifest["id"], "sha256": package.sha256,
            "entrypoint": package.manifest["entrypoint"],
            "note": "offline package validation only; this is not a Control/Runtime acceptance"})


def _command_package(args):
    package = load_package(args.plugin_root, args.launch_profile)
    registry = record_package(args.data_dir, package)
    _print({"outcome": "ok", "trial_only": True, "package": package.package_record(),
            "registry": str(package_registry_path(args.data_dir)),
            "packages_total": len(registry["packages"])})


def _command_install(args):
    package = load_package(args.plugin_root, args.launch_profile)
    _print(install(args.data_dir, package))


def _command_instance(args):
    _print(create_instance(
        args.data_dir, installation_id=args.installation_id, host_id=args.host_id,
        bootstrap_recipient=args.bootstrap_recipient,
    ))


def _command_enable(args):
    desired = "DESIRED_RUNNING" if args.desired == "running" else "DESIRED_STOPPED"
    _print(set_desired(
        args.data_dir, installation_id=args.installation_id, instance_id=args.instance_id,
        desired=desired, expected_version=args.expected_version,
    ))


def _command_provision(args):
    package = load_package(args.plugin_root, args.launch_profile)
    _print(provision(args.data_dir, package,
                     bootstrap_recipient=args.bootstrap_recipient,
                     expected_version=args.expected_version))


def _command_status(args):
    packages = load_packages(args.data_dir)
    instances = _read_private_json(instance_registry_path(args.data_dir),
                                   {"schema": 1, "instances": []}).get("instances", [])
    _print({"outcome": "ok", "packages": packages, "instances": instances,
            "package_registry": str(package_registry_path(args.data_dir))})


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=os.environ.get("KIARABOT_DESKTOP_DATA"))
    parser.add_argument("--plugin-root", default=str(PLUGINS_DIR / "local-reply"))
    parser.add_argument("--launch-profile", default="python")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("hash").set_defaults(handler=_command_hash)
    sub.add_parser("validate").set_defaults(handler=_command_validate)
    sub.add_parser("package").set_defaults(handler=_command_package)
    sub.add_parser("status").set_defaults(handler=_command_status)
    install = sub.add_parser("install")
    install.set_defaults(handler=_command_install)
    instance = sub.add_parser("instance")
    instance.add_argument("--installation-id", required=True)
    instance.add_argument("--host-id")
    instance.add_argument("--bootstrap-recipient")
    instance.set_defaults(handler=_command_instance)
    enable = sub.add_parser("enable")
    enable.add_argument("--installation-id", required=True)
    enable.add_argument("--instance-id", required=True)
    enable.add_argument("--desired", choices=("running", "stopped"), default="running")
    enable.add_argument("--expected-version", type=int)
    enable.set_defaults(handler=_command_enable)
    provision_parser = sub.add_parser("provision")
    provision_parser.add_argument("--bootstrap-recipient")
    provision_parser.add_argument("--expected-version", type=int)
    provision_parser.set_defaults(handler=_command_provision)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "data_dir", None):
        args.data_dir = str(REPO_ROOT / "data" / "desktop")
    try:
        args.handler(args)
    except PluginError as error:
        _print(error.as_dict())
        return 1
    except Exception as error:  # noqa: BLE001 - bounded redacted diagnostic
        stable = getattr(error, "as_dict", None)
        if callable(stable) and hasattr(error, "code"):
            _print(stable())
        else:
            _print({"outcome": "failed", "code": "INTERNAL",
                    "detail": error.__class__.__name__})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
