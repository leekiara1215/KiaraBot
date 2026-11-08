#!/usr/bin/env python3
"""Install-state document compatible with the Rust launcher schema v1.

The document at ``<data>/install-state.json`` is the authoritative record of what
the install engine intended and what it observed. The Rust launcher
(``launcher/core/src/state.rs``) reads the same file, so this module mirrors its
invariants exactly:

* ``schema_version`` is 1;
* ``install_id`` is non-empty, step ids are unique/non-empty, at least one step;
* ``pending`` steps carry no timestamps, ``running`` steps carry only a start
  timestamp, terminal steps carry both and ``finished >= started``;
* ``failed``/``unknown`` steps must carry a stable ``error_code``;
* at most one ``running`` step, ``updated_at_ms >= created_at_ms``;
* ``phase`` is exactly the value derived from the step statuses
  (``unknown_outcome`` > ``blocked`` > ``complete`` > first non-succeeded step's phase).

No secret ever enters this document.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import time
import uuid

STATE_SCHEMA_VERSION = 1
BACKEND_NATIVE = "native"

PHASE_PREPARING = "preparing"
PHASE_RESOURCES_VERIFIED = "resources_verified"
PHASE_SECRETS_READY = "secrets_ready"
PHASE_CLUSTER_READY = "cluster_ready"
PHASE_DATABASES_READY = "databases_ready"
PHASE_IDENTITY_READY = "identity_ready"
PHASE_PUBLISHED = "published"
PHASE_COMPLETE = "complete"
PHASE_BLOCKED = "blocked"
PHASE_UNKNOWN_OUTCOME = "unknown_outcome"

INSTALL_PHASES = (
    PHASE_PREPARING,
    PHASE_RESOURCES_VERIFIED,
    PHASE_SECRETS_READY,
    PHASE_CLUSTER_READY,
    PHASE_DATABASES_READY,
    PHASE_IDENTITY_READY,
    PHASE_PUBLISHED,
    PHASE_COMPLETE,
    PHASE_BLOCKED,
    PHASE_UNKNOWN_OUTCOME,
)

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"
STATUS_UNKNOWN = "unknown"

STEP_STATUSES = (STATUS_PENDING, STATUS_RUNNING, STATUS_SUCCEEDED, STATUS_FAILED, STATUS_UNKNOWN)

#: Install step plan in execution order. ``id`` matches the desktop contract,
#: ``phase`` is the launcher phase a step belongs to.
INSTALL_STEPS = (
    ("resources.verify", PHASE_PREPARING),
    ("dirs.create", PHASE_RESOURCES_VERIFIED),
    ("secrets.generate", PHASE_SECRETS_READY),
    ("tls.generate", PHASE_SECRETS_READY),
    ("pg.cluster.init", PHASE_CLUSTER_READY),
    ("db.initialize.identity", PHASE_DATABASES_READY),
    ("db.initialize.runtime", PHASE_DATABASES_READY),
    ("db.initialize.scheduler", PHASE_DATABASES_READY),
    ("db.initialize.model", PHASE_DATABASES_READY),
    ("identity.bootstrap", PHASE_IDENTITY_READY),
    ("config.publish", PHASE_PUBLISHED),
)

STEP_PHASES = dict(INSTALL_STEPS)
STEP_IDS = tuple(step_id for step_id, _phase in INSTALL_STEPS)

#: Stable error codes; ``state_unknown_outcome`` matches the launcher's own code
#: for a step that was interrupted while running.
ERROR_STATE_MALFORMED = "state_malformed"
ERROR_STATE_UNSUPPORTED_SCHEMA = "state_unsupported_schema"
ERROR_STATE_WRITE_FAILED = "state_write_failed"
ERROR_STATE_UNKNOWN_OUTCOME = "state_unknown_outcome"
ERROR_STATE_STEP_BLOCKED = "state_step_blocked"
ERROR_STATE_NOT_RESUMABLE = "state_not_resumable"


class StateError(Exception):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def now_ms():
    return int(time.time() * 1000)


def _step(step_id, phase, status=STATUS_PENDING):
    return {
        "id": step_id,
        "phase": phase,
        "status": status,
        "started_at_ms": None,
        "finished_at_ms": None,
        "detail": None,
        "error_code": None,
    }


class InstallState:
    """Python mirror of the Rust ``InstallState`` document."""

    def __init__(self, document):
        self.schema_version = int(document.get("schema_version", 0))
        self.install_id = document.get("install_id", "")
        self.backend = document.get("backend", BACKEND_NATIVE)
        self.release_version = document.get("release_version", "")
        self.phase = document.get("phase", PHASE_PREPARING)
        self.steps = [dict(step) for step in document.get("steps", [])]
        self.created_at_ms = int(document.get("created_at_ms", 0))
        self.updated_at_ms = int(document.get("updated_at_ms", 0))

    # -- construction --------------------------------------------------------
    @classmethod
    def fresh(cls, install_id, release_version, step_ids=STEP_IDS):
        now = now_ms()
        return cls(
            {
                "schema_version": STATE_SCHEMA_VERSION,
                "install_id": install_id,
                "backend": BACKEND_NATIVE,
                "release_version": release_version,
                "phase": PHASE_PREPARING,
                "steps": [_step(step_id, STEP_PHASES[step_id]) for step_id in step_ids],
                "created_at_ms": now,
                "updated_at_ms": now,
            }
        )

    @classmethod
    def load(cls, path):
        """Load and validate the state document; ``None`` when absent."""
        path = Path(path)
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as error:
            raise StateError(ERROR_STATE_MALFORMED, "cannot read %s: %s" % (path, error)) from None
        try:
            document = json.loads(raw)
        except ValueError:
            raise StateError(ERROR_STATE_MALFORMED, "install state is not valid JSON: %s" % path) from None
        if not isinstance(document, dict):
            raise StateError(ERROR_STATE_MALFORMED, "install state is not a JSON object")
        probe = document.get("schema_version")
        if not isinstance(probe, int):
            raise StateError(ERROR_STATE_MALFORMED, "install state has no schema_version")
        if probe != STATE_SCHEMA_VERSION:
            raise StateError(
                ERROR_STATE_UNSUPPORTED_SCHEMA,
                "install state schema %s is not supported (expected %s)"
                % (probe, STATE_SCHEMA_VERSION),
            )
        state = cls(document)
        state.validate()
        return state

    # -- serialization -------------------------------------------------------
    def to_document(self):
        document = {
            "schema_version": self.schema_version,
            "install_id": self.install_id,
            "backend": self.backend,
            "release_version": self.release_version,
            "phase": self.phase,
            "steps": [],
            "created_at_ms": self.created_at_ms,
            "updated_at_ms": self.updated_at_ms,
        }
        for step in self.steps:
            entry = {"id": step["id"], "phase": step["phase"], "status": step["status"]}
            for key in ("started_at_ms", "finished_at_ms", "detail", "error_code"):
                if step.get(key) is not None:
                    entry[key] = step[key]
            document["steps"].append(entry)
        return document

    def save(self, path):
        self.validate()
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(self.to_document(), indent=2) + "\n"
        temporary = path.parent / (".state-%s" % secrets.token_hex(8))
        descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(str(temporary), str(path))
        except BaseException:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            raise
        # Directory entry durability on Unix.
        try:
            directory = os.open(str(path.parent), os.O_RDONLY)
        except OSError:
            directory = None
        if directory is not None:
            try:
                os.fsync(directory)
            finally:
                os.close(directory)

    # -- invariants ----------------------------------------------------------
    def validate(self):
        if self.schema_version != STATE_SCHEMA_VERSION:
            raise StateError(
                ERROR_STATE_UNSUPPORTED_SCHEMA,
                "install state schema %s is not supported" % self.schema_version,
            )
        if not isinstance(self.install_id, str) or not self.install_id.strip():
            raise StateError(ERROR_STATE_MALFORMED, "install state has an empty install id")
        if self.backend not in ("compose", "native"):
            raise StateError(ERROR_STATE_MALFORMED, "install state has an invalid backend")
        if not self.steps:
            raise StateError(ERROR_STATE_MALFORMED, "install state has no steps")
        seen = set()
        running = 0
        for step in self.steps:
            step_id = step.get("id")
            if not isinstance(step_id, str) or not step_id.strip():
                raise StateError(ERROR_STATE_MALFORMED, "install state has a step with an empty id")
            if step_id in seen:
                raise StateError(
                    ERROR_STATE_MALFORMED, "install state has a duplicate step id %s" % step_id
                )
            seen.add(step_id)
            if step.get("phase") not in INSTALL_PHASES:
                raise StateError(
                    ERROR_STATE_MALFORMED, "step %s has an invalid phase" % step_id
                )
            status = step.get("status")
            if status not in STEP_STATUSES:
                raise StateError(
                    ERROR_STATE_MALFORMED, "step %s has an invalid status" % step_id
                )
            started = step.get("started_at_ms")
            finished = step.get("finished_at_ms")
            if status == STATUS_PENDING:
                if started is not None or finished is not None:
                    raise StateError(
                        ERROR_STATE_MALFORMED, "pending step %s carries timestamps" % step_id
                    )
            elif status == STATUS_RUNNING:
                running += 1
                if started is None or finished is not None:
                    raise StateError(
                        ERROR_STATE_MALFORMED,
                        "running step %s must have only a start timestamp" % step_id,
                    )
            else:
                if started is None or finished is None:
                    raise StateError(
                        ERROR_STATE_MALFORMED,
                        "terminal step %s lacks start/finish timestamps" % step_id,
                    )
                if finished < started:
                    raise StateError(
                        ERROR_STATE_MALFORMED, "step %s finishes before it starts" % step_id
                    )
                if status in (STATUS_FAILED, STATUS_UNKNOWN):
                    code = step.get("error_code")
                    if not isinstance(code, str) or not code.strip():
                        raise StateError(
                            ERROR_STATE_MALFORMED,
                            "step %s has an unresolved outcome without a stable error code"
                            % step_id,
                        )
        if running > 1:
            raise StateError(
                ERROR_STATE_MALFORMED, "install state has more than one running step"
            )
        if self.updated_at_ms < self.created_at_ms:
            raise StateError(
                ERROR_STATE_MALFORMED, "install state was updated before it was created"
            )
        if self.phase not in INSTALL_PHASES:
            raise StateError(ERROR_STATE_MALFORMED, "install state has an invalid phase")
        derived = self.derive_phase()
        if self.phase != derived:
            raise StateError(
                ERROR_STATE_MALFORMED,
                "install phase %s does not match step statuses (%s)" % (self.phase, derived),
            )

    # -- state machine -------------------------------------------------------
    def derive_phase(self):
        if not self.steps:
            return PHASE_PREPARING
        statuses = [step.get("status") for step in self.steps]
        if STATUS_UNKNOWN in statuses:
            return PHASE_UNKNOWN_OUTCOME
        if STATUS_FAILED in statuses:
            return PHASE_BLOCKED
        if all(status == STATUS_SUCCEEDED for status in statuses):
            return PHASE_COMPLETE
        for step in self.steps:
            if step.get("status") != STATUS_SUCCEEDED:
                return step.get("phase", PHASE_PREPARING)
        return PHASE_PREPARING

    def is_complete(self):
        return self.phase == PHASE_COMPLETE

    def is_blocked(self):
        return self.phase in (PHASE_BLOCKED, PHASE_UNKNOWN_OUTCOME)

    def is_resumable(self):
        if self.phase in (PHASE_COMPLETE, PHASE_BLOCKED, PHASE_UNKNOWN_OUTCOME):
            return False
        return not any(
            step.get("status") in (STATUS_FAILED, STATUS_UNKNOWN, STATUS_RUNNING)
            for step in self.steps
        )

    def step(self, step_id):
        for step in self.steps:
            if step.get("id") == step_id:
                return step
        raise StateError(ERROR_STATE_MALFORMED, "unknown install step %s" % step_id)

    def next_pending_step(self):
        if self.is_blocked():
            return None
        if any(step.get("status") == STATUS_RUNNING for step in self.steps):
            return None
        for step in self.steps:
            if step.get("status") == STATUS_PENDING:
                return step
        return None

    def begin_step(self, step_id):
        if self.phase == PHASE_COMPLETE:
            raise StateError(ERROR_STATE_NOT_RESUMABLE, "install is complete; step %s cannot start" % step_id)
        if self.phase == PHASE_BLOCKED:
            raise StateError(
                ERROR_STATE_STEP_BLOCKED,
                "install is blocked by a failed step; %s must not run before investigation" % step_id,
            )
        if self.phase == PHASE_UNKNOWN_OUTCOME:
            raise StateError(
                ERROR_STATE_STEP_BLOCKED,
                "install has an unknown outcome; %s must not be re-run blindly" % step_id,
            )
        if any(step.get("status") == STATUS_RUNNING for step in self.steps):
            raise StateError(
                ERROR_STATE_STEP_BLOCKED, "another step is still running; %s cannot start" % step_id
            )
        step = self.step(step_id)
        if step.get("status") != STATUS_PENDING:
            raise StateError(
                ERROR_STATE_STEP_BLOCKED, "step %s is not pending (%s)" % (step_id, step.get("status"))
            )
        timestamp = now_ms()
        step["status"] = STATUS_RUNNING
        step["started_at_ms"] = timestamp
        step["finished_at_ms"] = None
        step["detail"] = None
        step["error_code"] = None
        self.updated_at_ms = max(self.updated_at_ms, timestamp)
        self.phase = self.derive_phase()

    def finish_step(self, step_id, succeeded, error_code=None, detail=None):
        step = self.step(step_id)
        if step.get("status") != STATUS_RUNNING:
            raise StateError(
                ERROR_STATE_STEP_BLOCKED, "step %s is not running; outcome rejected" % step_id
            )
        timestamp = now_ms()
        started = step.get("started_at_ms") or timestamp
        step["finished_at_ms"] = max(timestamp, started)
        if succeeded:
            step["status"] = STATUS_SUCCEEDED
            step["error_code"] = None
            step["detail"] = detail
        else:
            step["status"] = STATUS_FAILED
            step["error_code"] = error_code or "internal"
            step["detail"] = detail
        self.updated_at_ms = max(self.updated_at_ms, step["finished_at_ms"])
        self.phase = self.derive_phase()

    def mark_step_unknown(self, step_id, detail=None):
        step = self.step(step_id)
        if step.get("status") != STATUS_RUNNING:
            raise StateError(
                ERROR_STATE_STEP_BLOCKED, "step %s is not running; unknown outcome rejected" % step_id
            )
        timestamp = now_ms()
        started = step.get("started_at_ms") or timestamp
        step["status"] = STATUS_UNKNOWN
        step["finished_at_ms"] = max(timestamp, started)
        step["error_code"] = ERROR_STATE_UNKNOWN_OUTCOME
        step["detail"] = detail or "install engine exited while this step was running"
        self.updated_at_ms = max(self.updated_at_ms, step["finished_at_ms"])
        self.phase = self.derive_phase()

    def mark_interrupted_as_unknown(self):
        """Convert orphaned ``running`` steps into ``unknown`` outcomes.

        Mirrors the launcher recovery: an interrupted step is never assumed
        succeeded and never blindly re-run.
        """
        changed = False
        timestamp = now_ms()
        for step in self.steps:
            if step.get("status") != STATUS_RUNNING:
                continue
            started = step.get("started_at_ms")
            step["status"] = STATUS_UNKNOWN
            step["finished_at_ms"] = max(timestamp, started or timestamp)
            step["error_code"] = ERROR_STATE_UNKNOWN_OUTCOME
            step["detail"] = "launcher exited while this step was running"
            changed = True
        if changed:
            self.updated_at_ms = max(self.updated_at_ms, timestamp)
            self.phase = self.derive_phase()
        return changed

    # -- reporting -----------------------------------------------------------
    def blocked_reason(self):
        for step in self.steps:
            if step.get("status") == STATUS_FAILED:
                return (
                    "install step `%s` failed with %s; verify the real resource state and the "
                    "remediation before retrying" % (step["id"], step.get("error_code") or "no error code")
                )
        for step in self.steps:
            if step.get("status") == STATUS_UNKNOWN:
                return (
                    "install step `%s` has an unknown outcome; verify the real resource state "
                    "before retrying (do not blindly rerun)" % step["id"]
                )
        if self.phase in (PHASE_BLOCKED, PHASE_UNKNOWN_OUTCOME):
            return (
                "installation is blocked and requires operator investigation before it can be resumed"
            )
        return None

    def summary(self):
        succeeded = sum(1 for step in self.steps if step.get("status") == STATUS_SUCCEEDED)
        return {
            "schema_version": self.schema_version,
            "install_id": self.install_id,
            "backend": self.backend,
            "release_version": self.release_version,
            "phase": self.phase,
            "steps": len(self.steps),
            "steps_succeeded": succeeded,
            "resumable": self.is_resumable(),
            "blocked_reason": self.blocked_reason(),
            "updated_at_ms": self.updated_at_ms,
        }


def new_install_id():
    """UUIDv4 text, same shape the launcher writes."""
    return str(uuid.uuid4())


def write_blocked_state(path, install_id, release_version, failed_step, error_code, detail):
    """Write a fresh state document whose only terminal mark is the failed step.

    Used when the install cannot even start (e.g. missing resources): the state
    records the real intent/outcome instead of leaving a stale document behind.
    """
    state = InstallState.fresh(install_id, release_version)
    for step in state.steps:
        if step["id"] == failed_step:
            timestamp = now_ms()
            step["status"] = STATUS_FAILED
            step["started_at_ms"] = timestamp
            step["finished_at_ms"] = timestamp
            step["error_code"] = error_code
            step["detail"] = detail
            break
    state.updated_at_ms = now_ms()
    state.phase = state.derive_phase()
    state.save(path)
    return state
