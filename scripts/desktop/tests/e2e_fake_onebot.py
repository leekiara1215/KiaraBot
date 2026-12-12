#!/usr/bin/env python3
"""CI-runnable fake OneBot closed loop for the desktop business chain.

What actually runs (no real QQ, no PostgreSQL, no C++ Runtime process):

1. a **fake OneBot V11 platform** on loopback (authenticated forward WebSocket): answers
   ``get_login_info``/``get_status`` and records Action calls such as ``send_group_msg``;
2. the **real NoneBot adapter process** (``python -m kiarabot_adapter_nonebot`` from
   ``adapters/nonebot/.venv``) started through :class:`scripts.desktop.adapter.AdapterProcess`
   with the frozen P07 environment and the controlled 0600 bootstrap credential file;
3. a real gRPC **AdapterBridge fixture** (``adapters/nonebot/tests/fake_target_runtime.py``) that
   authenticates the bootstrap credential, reads the registration frame, ACKs the platform event
   and dispatches the plugin Action back to the adapter;
4. the **real shipped plugin** ``plugins/local-reply`` driven by the real SDK runner against the
   SDK's own gRPC PluginBridge fixture (``kiarabot_sdk.testing.FakeTargetRuntime``). The fixture's
   action policy forwards the plugin's Action to (3), so the flow is
   fake platform event -> real adapter ingress -> plugin event -> real ``local-reply`` Action ->
   real adapter Action execution -> fake platform reply.

The only fakes are the two Runtime *bridges* (fixtures shipped by the adapter and SDK projects) and
the OneBot platform. Adapter protocol handling, event mapping, plugin code, SDK protocol, Action
encoding and the credential-file path are the real implementations. This proves the message loop
can be automated without QQ; it does not replace acceptance against the real target Runtime/Control
stack (see ``docs/plans/desktop-messaging-gaps.md``).

Run (any Python; the script re-execs itself with the locked Adapter interpreter):

    python3 scripts/desktop/tests/e2e_fake_onebot.py

Exit code 0 = loop closed; non-zero = stable failure with a JSON report on stdout.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import time
import traceback
import uuid

DESKTOP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = DESKTOP_DIR.parents[1]
ADAPTER_PACKAGE = REPO_ROOT / "adapters" / "nonebot"
ADAPTER_VENV_PYTHON = ADAPTER_PACKAGE / ".venv" / "bin" / "python"
ADAPTER_SOURCE = ADAPTER_PACKAGE / "src"
ADAPTER_TESTS = ADAPTER_PACKAGE / "tests"
SDK_SOURCE = REPO_ROOT / "sdk" / "python" / "src"
SDK_GENERATED = REPO_ROOT / "sdk" / "python" / "build" / "generated"
PLUGIN_ROOT = REPO_ROOT / "plugins" / "local-reply"

ONEBOT_TOKEN = "kiarabot-fake-onebot-token"
ONEBOT_SELF_ID = "10001"
GROUP_ID = "20001"
USER_ID = "10002"
REPLY_PREFIX = "收到："

STAGES = []


class LoopFailure(RuntimeError):
    code = "LOOP_FAILED"


def stage(name):
    STAGES.append({"stage": name, "at": time.strftime("%H:%M:%S")})


def require(condition, label, code="LOOP_FAILED"):
    if not condition:
        failure = LoopFailure(label)
        failure.code = code
        raise failure


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


# -- interpreter bootstrap ---------------------------------------------------------------

def _with_paths(environment):
    existing = environment.get("PYTHONPATH", "")
    # NOTE: scripts/desktop must NOT be on this path: the W2-01 CLI is named kiarabot.py and
    # would shadow the generated kiarabot.v1 namespace package. The adapter module is loaded
    # from its file path below instead.
    parts = [str(SDK_GENERATED), str(SDK_SOURCE), str(ADAPTER_SOURCE), str(ADAPTER_TESTS)]
    environment["PYTHONPATH"] = os.pathsep.join(
        parts + ([existing] if existing else [])
    )
    return environment


def _ensure_interpreter():
    """Re-exec with the locked Adapter interpreter when the current one lacks grpc/websockets."""
    try:
        import grpc  # noqa: F401
        import websockets  # noqa: F401
        return
    except ImportError:
        pass
    if not ADAPTER_VENV_PYTHON.is_file():
        raise SystemExit(
            "adapter venv interpreter is missing: %s (run uv sync in adapters/nonebot first)"
            % ADAPTER_VENV_PYTHON
        )
    environment = _with_paths(dict(os.environ))
    os.execve(str(ADAPTER_VENV_PYTHON), [str(ADAPTER_VENV_PYTHON), __file__, *sys.argv[1:]],
              environment)


_ensure_interpreter()
# Generated protos first so the ``kiarabot`` namespace package wins over same-named CLI files.
for _path in (str(SDK_GENERATED), str(SDK_SOURCE), str(ADAPTER_SOURCE), str(ADAPTER_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import grpc  # noqa: E402
from websockets.asyncio.server import serve  # noqa: E402
from kiarabot.v1 import actions_pb2 as actions  # noqa: E402
from kiarabot.v1 import common_pb2 as common  # noqa: E402
from kiarabot.v1 import events_pb2 as events  # noqa: E402
from kiarabot.v1 import platform_pb2 as platform  # noqa: E402
from kiarabot.v1 import plugins_pb2 as plugins  # noqa: E402

import importlib.util  # noqa: E402


def _load_adapter_module():
    """Load scripts/desktop/adapter.py by path (avoids the kiarabot.py CLI name clash)."""
    spec = importlib.util.spec_from_file_location("desktop_adapter", DESKTOP_DIR / "adapter.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


adapter_module = _load_adapter_module()
import tls_fixture  # noqa: E402
from fake_target_runtime import FakeTargetRuntime as FakeAdapterRuntime  # noqa: E402

ADAPTER_INSTANCE_ID = str(uuid.uuid4())
ACCOUNT_ID = str(uuid.uuid4())
PLUGIN_INSTANCE_ID = str(uuid.uuid4())


# -- fake OneBot platform ------------------------------------------------------------------

def message_event(message_id: int, text: str) -> dict:
    now = int(time.time())
    return {
        "time": now, "self_id": int(ONEBOT_SELF_ID), "post_type": "message",
        "message_type": "group", "sub_type": "normal", "message_id": message_id,
        "group_id": GROUP_ID, "user_id": USER_ID, "raw_message": text, "font": 0,
        "sender": {"user_id": int(USER_ID), "nickname": "tester"},
        "message": [{"type": "text", "data": {"text": text}}],
        "original_message": [{"type": "text", "data": {"text": text}}],
    }


class FakeOneBot:
    """Loopback OneBot V11 forward WebSocket platform with authenticated echoes."""

    def __init__(self):
        self.calls = []
        self.sockets = []
        self.connections = 0
        self.port = 0
        self._server = None

    async def start(self):
        self._server = await serve(self._handle, "127.0.0.1", 0, max_size=1 << 20)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def send_event(self, event):
        sent = 0
        for socket in list(self.sockets):
            try:
                await socket.send(json.dumps(event))
                sent += 1
            except Exception:  # noqa: BLE001 - stale socket after adapter restart
                if socket in self.sockets:
                    self.sockets.remove(socket)
        return sent

    async def _handle(self, socket):
        headers = socket.request.headers
        if headers.get("Authorization") != "Bearer " + ONEBOT_TOKEN:
            await socket.close(code=1008)
            return
        self.connections += 1
        self.sockets.append(socket)
        await socket.send(json.dumps({
            "time": int(time.time()), "self_id": int(ONEBOT_SELF_ID), "post_type": "meta_event",
            "meta_event_type": "lifecycle", "sub_type": "connect",
        }))
        try:
            async for encoded in socket:
                call = json.loads(encoded)
                self.calls.append(call)
                kind = call.get("action")
                echo = call.get("echo")
                if kind == "get_login_info":
                    data = {"user_id": int(ONEBOT_SELF_ID), "nickname": "fake-onebot"}
                elif kind == "get_status":
                    data = {"online": True, "good": True}
                elif kind == "get_version_info":
                    data = {"app_name": "fake-onebot", "app_version": "1",
                            "protocol_version": "v11"}
                elif kind in ("send_group_msg", "send_private_msg"):
                    data = {"message_id": 9000 + len(self.calls)}
                else:
                    await socket.send(json.dumps({
                        "status": "failed", "retcode": 1404, "data": None,
                        "message": "unsupported_action", "echo": echo,
                    }))
                    continue
                await socket.send(json.dumps({"status": "ok", "retcode": 0, "data": data,
                                              "echo": echo}))
        except Exception:  # noqa: BLE001 - platform disconnect is part of the flow
            pass
        finally:
            if socket in self.sockets:
                self.sockets.remove(socket)

    def replies(self):
        return [call for call in self.calls
                if call.get("action") in ("send_group_msg", "send_private_msg")]


# -- plugin bridge glue --------------------------------------------------------------------

def build_plugin_event(source):
    """Copy the adapter-produced EventEnvelope; the plugin consumer needs the same identity."""
    event = events.EventEnvelope()
    event.CopyFrom(source)
    return event


async def run_loop(report, workdir):
    from kiarabot_sdk import runtime as sdk_runtime
    from kiarabot_sdk.testing import FakeTargetRuntime as FakePluginRuntime

    stage("fake OneBot platform start")
    onebot = await FakeOneBot().start()
    report["onebot_port"] = onebot.port

    stage("adapter bridge fixture start")
    certificate, private_key = tls_fixture.write_server_tls(workdir / "adapter-tls")
    trust = tls_fixture.write_trust_file(workdir / "adapter-tls", certificate)
    credential = FakeAdapterRuntime.credential("desktop-e2e-adapter")
    bootstrap_file = tls_fixture.write_bootstrap_secret(workdir / "adapter-tls", credential)
    adapter_runtime = FakeAdapterRuntime(str(certificate), str(private_key),
                                         heartbeat_interval=5, authorization_lifetime=56.0,
                                         io_timeout=5.0)
    adapter_runtime.add_bootstrap(credential, instance_id=ADAPTER_INSTANCE_ID)
    await adapter_runtime._server.start()

    stage("SDK plugin bridge fixture start")
    plugin_runtime = FakePluginRuntime(features=("action.result.v1",))
    await plugin_runtime.__aenter__()
    report["plugin_bridge_endpoint"] = plugin_runtime.endpoint

    adapter = None
    plugin_task = None
    stop_event = asyncio.Event()
    try:
        stage("real adapter process start")
        config = adapter_module.AdapterConfig(
            adapter_instance_id=ADAPTER_INSTANCE_ID, account_id=ACCOUNT_ID,
            bridge_endpoint=adapter_runtime.endpoint, ca_file=trust,
            bootstrap_file=bootstrap_file, onebot_ws_url="ws://127.0.0.1:%d" % onebot.port,
            onebot_token=ONEBOT_TOKEN, onebot_self_id=ONEBOT_SELF_ID,
            outbox_path=workdir / "adapter-outbox.db", health_port=free_port(),
            python=ADAPTER_VENV_PYTHON, data_dir=workdir,
            log_path=workdir / "adapter.log",
        )
        adapter = adapter_module.AdapterProcess(config)
        started = adapter.start()
        report["adapter_pid"] = started["pid"]
        report["adapter_health_port"] = started["health_port"]
        # Readiness polling blocks; run it in a worker thread so the in-process gRPC/WS
        # fixtures keep serving the adapter while we wait.
        readiness = await asyncio.to_thread(adapter.wait_ready, 45.0)
        require(readiness.get("ready") is True, "adapter readiness", "ADAPTER_NOT_READY")
        report["adapter_readiness"] = readiness
        stage("adapter bridge + platform connected")

        # -- the real shipped plugin over the real SDK runtime -----------------------------
        stage("real local-reply plugin start")
        manifest = sdk_runtime.load_manifest(PLUGIN_ROOT / "plugin.json")
        sys.path.insert(0, str(PLUGIN_ROOT))
        module_name, _, factory_name = manifest.entrypoint.partition(":")
        plugin_module = importlib.import_module(module_name)
        plugin = getattr(plugin_module, factory_name)()
        options = sdk_runtime.Options(
            endpoint=plugin_runtime.endpoint, token=plugin_runtime.token,
            tls_root_cert=plugin_runtime.root_cert, instance_id=PLUGIN_INSTANCE_ID,
            io_timeout=5.0, hook_timeout=45.0, heartbeat_interval=5.0, retry_delay=0.1,
        )
        runner = sdk_runtime.Runner(manifest, plugin, options)
        plugin_task = asyncio.create_task(runner.run(stop_event))
        for _ in range(300):
            if not plugin_runtime.registrations.empty():
                break
            await asyncio.sleep(0.1)
        require(not plugin_runtime.registrations.empty(), "plugin SDK registration",
                "PLUGIN_NOT_REGISTERED")
        report["plugin_registered"] = True
        stage("plugin registered with PluginBridge")

        # -- forward the plugin Action to the real adapter and answer it -------------------
        dispatched = {}

        def action_policy(body, request, sequence):
            del sequence
            if body == "action_query":
                return {"error": common.NOT_FOUND}
            if body == "action":
                envelope = request.action.action
                result = asyncio.create_task(forward_action(envelope, request.action.request_id))
                dispatched[id(envelope)] = result
                return None
            return {"error": common.CAPABILITY_NOT_SUPPORTED}

        async def forward_action(envelope, request_id):
            try:
                await adapter_runtime.dispatch_action(envelope)
                action_id = envelope.action_id
                connection = adapter_runtime.active
                for _ in range(300):
                    connection = adapter_runtime.active
                    if connection is None:
                        await asyncio.sleep(0.05)
                        continue
                    results = [item for item in connection.action_results
                               if item.action_id == action_id]
                    evidence = [item for item in connection.action_evidence
                                if item.action_id == action_id]
                    if results:
                        response = plugins.CoreToPlugin(action_response=(
                            plugins.PluginActionResponse(request_id=request_id,
                                                         result=results[-1])))
                        await plugin_runtime.outgoing.put(response)
                        report["adapter_action_result"] = {
                            "action_id": action_id,
                            "status": actions.ActionStatus.Name(results[-1].status),
                            "outcome": results[-1].execution_outcome,
                        }
                        return
                    if evidence:
                        await plugin_runtime.outgoing.put(plugins.CoreToPlugin(
                            action_response=plugins.PluginActionResponse(
                                request_id=request_id,
                                error=common.Error(code=common.UPSTREAM_UNAVAILABLE,
                                                   message="EVIDENCE_ONLY"))))
                        report["adapter_action_evidence"] = action_id
                        return
                    await asyncio.sleep(0.05)
                report.setdefault("notes", []).append("adapter Action result timeout")
            except Exception as error:  # noqa: BLE001 - reported through the loop failure
                report.setdefault("notes", []).append(
                    "forward_action error: %s" % error.__class__.__name__)
                await plugin_runtime.outgoing.put(plugins.CoreToPlugin(
                    action_response=plugins.PluginActionResponse(
                        request_id=request_id,
                        error=common.Error(code=common.INTERNAL, message="FORWARD_FAILED"))))

        plugin_runtime.action_policy = action_policy

        # -- platform event -> adapter ingress -> Runtime ACK -> plugin delivery ------------
        stage("fake platform pushes one group message")
        sent = await onebot.send_event(message_event(70001, "hello-desktop"))
        require(sent >= 1, "adapter platform socket", "PLATFORM_NOT_CONNECTED")
        adapter_event = None
        for _ in range(400):
            connection = adapter_runtime.active
            if connection is not None:
                messages = [item for item in connection.events
                            if item.HasField("message_received")]
                if messages:
                    adapter_event = messages[-1]
                    break
            await asyncio.sleep(0.05)
        require(adapter_event is not None, "adapter ingress event persisted by bridge",
                "EVENT_NOT_ACCEPTED")
        require(adapter_event.event_id, "event identity")
        report["adapter_event"] = {
            "event_id": adapter_event.event_id,
            "conversation": adapter_event.message_received.conversation.id,
            "plain_text": adapter_event.message_received.message.plain_text,
        }
        stage("adapter event ACKed; delivering to plugin")
        delivered = build_plugin_event(adapter_event)
        await plugin_runtime.send_event(delivered)

        # -- wait for the plugin Action to reach the platform ------------------------------
        stage("waiting for plugin reply Action at the fake platform")
        deadline = time.monotonic() + 45.0
        while time.monotonic() < deadline:
            replies = onebot.replies()
            if replies:
                break
            await asyncio.sleep(0.05)
        require(onebot.replies(), "plugin reply Action reached fake platform", "ACTION_NOT_SENT")
        reply = onebot.replies()[-1]
        report["platform_reply"] = reply
        text = _reply_text(reply)
        require(text.startswith(REPLY_PREFIX), "reply text prefix", "REPLY_TEXT_MISMATCH")
        require(text == REPLY_PREFIX + "hello-desktop", "reply text echo",
                "REPLY_TEXT_MISMATCH")
        require(reply.get("params", {}).get("group_id") in (int(GROUP_ID), GROUP_ID),
                "reply conversation", "REPLY_TARGET_MISMATCH")

        # The adapter must report a known-succeeded result for the plugin Action; this closes
        # the result/receipt leg instead of only observing the platform call.
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline and "adapter_action_result" not in report:
            await asyncio.sleep(0.05)
        require("adapter_action_result" in report, "adapter Action result reported",
                "ACTION_RESULT_MISSING")
        require(report["adapter_action_result"]["status"] == "SUCCEEDED",
                "adapter Action status SUCCEEDED", "ACTION_RESULT_NOT_SUCCEEDED")
        require(report["adapter_action_result"]["outcome"]
                == platform.EXECUTION_KNOWN_SUCCEEDED,
                "adapter Action known-succeeded outcome", "ACTION_RESULT_NOT_KNOWN")
        stage("closed loop verified")

        # The plugin must have submitted exactly one Action for one event.
        action_requests = [body for body, _request in plugin_runtime.action_requests]
        require(action_requests.count("action") == 1,
                "exactly one plugin Action was submitted", "ACTION_COUNT_MISMATCH")
        report["plugin_action_requests"] = action_requests
        report["adapter_calls"] = [call.get("action") for call in onebot.calls]
        return True
    finally:
        stage("cleanup")
        stop_event.set()
        if plugin_task is not None:
            try:
                await asyncio.wait_for(plugin_task, 10)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                plugin_task.cancel()
        if adapter is not None:
            try:
                report["adapter_stop"] = await asyncio.to_thread(adapter.stop)
            except Exception as error:  # noqa: BLE001 - cleanup diagnostics only
                report["adapter_stop"] = {"outcome": "failed",
                                          "code": error.__class__.__name__}
        await plugin_runtime.__aexit__(None, None, None)
        await adapter_runtime._server.stop(0)
        await onebot.stop()


def _reply_text(reply):
    message = reply.get("params", {}).get("message")
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        parts = []
        for segment in message:
            if isinstance(segment, dict) and segment.get("type") == "text":
                parts.append(str((segment.get("data") or {}).get("text", "")))
        return "".join(parts)
    return ""


# -- main ----------------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep-workdir", action="store_true",
                        help="keep temporary certificates/logs for inspection")
    args = parser.parse_args(argv)
    report = {"outcome": "failed", "stages": STAGES}
    workdir = Path(tempfile.mkdtemp(prefix="kiarabot-fake-onebot-"))
    os.chmod(workdir, 0o700)
    started = time.monotonic()
    try:
        asyncio.run(run_loop(report, workdir))
        report["outcome"] = "ok"
        report["elapsed_seconds"] = round(time.monotonic() - started, 2)
        report["closed_loop"] = True
        report["workdir"] = str(workdir)
    except LoopFailure as failure:
        report.update({"outcome": "failed", "code": failure.code, "detail": str(failure)})
    except Exception as error:  # noqa: BLE001 - bounded redacted diagnostic
        report.update({"outcome": "failed", "code": "INTERNAL",
                       "detail": "%s: %s" % (error.__class__.__name__, str(error)[:300])})
        report["traceback"] = traceback.format_exc()[-1500:]
    finally:
        if not args.keep_workdir and report.get("outcome") != "ok":
            report["log_tail"] = _log_tail(workdir)
        if not args.keep_workdir:
            shutil.rmtree(workdir, ignore_errors=True)
        report["stages"] = STAGES
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report.get("outcome") == "ok" else 1


def _log_tail(workdir):
    tail = {}
    for name in ("adapter.log",):
        path = workdir / name
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            tail[name] = text[-2000:]
    return tail


if __name__ == "__main__":
    raise SystemExit(main())
