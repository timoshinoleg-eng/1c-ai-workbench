# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Прямой stdio к готовому bsl-indexer. Не штатный лаунчер Windows и не живая 1С."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "code-index-045"


class DaemonStopError(RuntimeError):
    """`/stop` не отправлен: health или daemon.json не этого процесса."""


class _Slot:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.runtime: dict | None = None

    def adopt(self, proc: subprocess.Popen, runtime: dict) -> None:
        self.proc = proc
        self.runtime = runtime


def _indexer() -> Path:
    candidates = []
    if os.environ.get("BSL_INDEXER"):
        candidates.append(Path(os.environ["BSL_INDEXER"]))
    candidates.extend(
        [
            ROOT / "tools" / "code-index-mcp" / "target" / "release" / "bsl-indexer",
            ROOT / "tools" / "code-index-mcp" / "target" / "release" / "bsl-indexer.exe",
        ]
    )
    for path in candidates:
        if path.is_file():
            return path
    pytest.skip("bsl-indexer is not built; direct stdio is NOT_RUN")


def _close(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.stdin not in (None, subprocess.DEVNULL) and not proc.stdin.closed:
        proc.stdin.close()
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    if proc.stdout not in (None, subprocess.DEVNULL) and proc.stdout is not proc.stderr and not proc.stdout.closed:
        proc.stdout.close()


def _health(opener, runtime: dict) -> dict:
    with opener.open(f"http://127.0.0.1:{runtime['http_port']}/health", timeout=2) as response:
        return json.load(response)


def _belongs_to(runtime: dict, proc: subprocess.Popen, health: dict) -> bool:
    return runtime.get("pid") == proc.pid and runtime.get("http_host") == "127.0.0.1" and health.get("pid") == proc.pid


def _stop_owned(opener, runtime: dict, proc: subprocess.Popen) -> None:
    """POST /stop только если и daemon.json, и /health называют этот процесс."""
    if proc.poll() is not None:
        return
    health = _health(opener, runtime)
    if not _belongs_to(runtime, proc, health):
        raise DaemonStopError("health pid is not the test process; /stop was not sent")
    opener.open(
        urllib.request.Request(
            f"http://127.0.0.1:{runtime['http_port']}/stop",
            data=b"",
            method="POST",
        ),
        timeout=2,
    ).close()
    proc.wait(8)


def _release(opener, slot: _Slot) -> None:
    proc = slot.proc
    if proc is None:
        return
    try:
        if slot.runtime is not None and proc.poll() is None:
            _stop_owned(opener, slot.runtime, proc)
    except DaemonStopError:
        pass
    finally:
        _close(proc)
        slot.proc = None


@contextmanager
def _guard(opener):
    first, second = _Slot(), _Slot()
    try:
        yield first, second
    finally:
        errors: list[BaseException] = []
        for slot in (second, first):
            try:
                _release(opener, slot)
            except BaseException as exc:
                errors.append(exc)
        if errors:
            raise errors[0]


def _daemon(exe: Path, home: Path, root: Path, err) -> tuple[subprocess.Popen, dict]:
    env = dict(os.environ, CODE_INDEX_HOME=str(home), CODE_INDEX_DAEMON_DETACHED="1", NO_COLOR="1")
    (home / "daemon.toml").write_text(
        '[daemon]\nhttp_host = "127.0.0.1"\nhttp_port = 0\n[[paths]]\npath = '
        + json.dumps(root.as_posix())
        + '\nalias = "onec"\nlanguage = "bsl"\n',
        encoding="utf-8",
    )
    proc = subprocess.Popen([str(exe), "daemon", "run"], stdin=subprocess.DEVNULL, stdout=err, stderr=err, env=env)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + 60
    try:
        while time.monotonic() < deadline and proc.poll() is None:
            try:
                runtime = json.loads((home / "daemon.json").read_text(encoding="utf-8"))
                health = _health(opener, runtime)
                paths = health["paths"]
                ready = len(paths) == 1 and os.path.samefile(paths[0]["path"], root) and paths[0]["status"] == "ready"
                if ready and _belongs_to(runtime, proc, health):
                    return proc, runtime
                if runtime.get("pid") not in (None, proc.pid) or (
                    health.get("pid") not in (None, proc.pid) and health.get("pid") != proc.pid
                ):
                    raise DaemonStopError("daemon answered with a pid this test did not start")
            except DaemonStopError:
                raise
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.05)
    except Exception:
        _close(proc)
        raise
    _close(proc)
    raise AssertionError("isolated daemon did not become ready")


def _rpc(server: subprocess.Popen, inbox: queue.Queue, method: str, params: dict | None, ident: int | None):
    message = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        message["params"] = params
    if ident is not None:
        message["id"] = ident
    assert server.stdin is not None
    started = time.perf_counter()
    server.stdin.write(json.dumps(message) + "\n")
    server.stdin.flush()
    if ident is None:
        return None, 0.0
    deadline = time.monotonic() + 20
    while True:
        line = inbox.get(timeout=max(0.1, deadline - time.monotonic()))
        if line is None:
            raise AssertionError("stdio EOF")
        payload = json.loads(line)
        if payload.get("jsonrpc") != "2.0":
            raise AssertionError(f"stdout is not JSON-RPC: {line!r}")
        if payload.get("id") == ident:
            return payload, (time.perf_counter() - started) * 1000


def _serve(exe: Path, home: Path, err) -> tuple[subprocess.Popen, queue.Queue]:
    env = dict(os.environ, CODE_INDEX_HOME=str(home), NO_COLOR="1")
    server = subprocess.Popen(
        [str(exe), "serve", "--config", str(home / "daemon.toml"), "--transport", "stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=err,
        text=True,
        encoding="utf-8",
        env=env,
    )
    inbox: queue.Queue = queue.Queue()

    def read() -> None:
        assert server.stdout is not None
        for line in server.stdout:
            inbox.put(line)
        inbox.put(None)

    threading.Thread(target=read, daemon=True).start()
    return server, inbox


def test_stdio_session_is_isolated_and_timed() -> None:
    exe = _indexer()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with (
        tempfile.TemporaryDirectory(prefix="wb-own-") as own_tmp,
        tempfile.TemporaryDirectory(prefix="wb-other-") as other_tmp,
        tempfile.TemporaryFile() as err,
        _guard(opener) as (other, own),
    ):
        own_home, other_home = Path(own_tmp), Path(other_tmp)
        own_root, other_root = own_home / "mirror", other_home / "mirror"
        shutil.copytree(FIXTURE, own_root)
        shutil.copytree(FIXTURE, other_root)
        other.adopt(*_daemon(exe, other_home, other_root, err))
        own.adopt(*_daemon(exe, own_home, own_root, err))
        server = None
        try:
            server, inbox = _serve(exe, own_home, err)
            init, init_ms = _rpc(
                server,
                inbox,
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "stdio-contract", "version": "0"},
                },
                1,
            )
            assert "result" in init
            _rpc(server, inbox, "notifications/initialized", None, None)
            listed, list_ms = _rpc(server, inbox, "tools/list", {}, 2)
            names = {item["name"] for item in listed["result"]["tools"]}
            assert "get_object_profile" in names
            source = next(own_root.rglob("*.bsl"))
            expected = source.read_text(encoding="utf-8-sig").splitlines()[0]
            reply, read_ms = _rpc(
                server,
                inbox,
                "tools/call",
                {
                    "name": "read_file",
                    "arguments": {
                        "repo": "onec",
                        "path": source.relative_to(own_root).as_posix(),
                        "line_start": 1,
                        "line_end": 1,
                    },
                },
                3,
            )
            result = reply["result"]
            assert not result.get("isError")
            body = result.get("structuredContent") or json.loads(result["content"][0]["text"])
            assert expected in body.get("result", body).get("content", "")
            print("RPC_AFTER_READY_NOT_COLD_START", flush=True)
            print(f"TIMING_INITIALIZE_MS {init_ms:.1f}", flush=True)
            print(f"TIMING_FIRST_LIST_MS {list_ms:.1f}", flush=True)
            print(f"TIMING_READ_FILE_MS {read_ms:.1f}", flush=True)
            assert own.runtime is not None and own.proc is not None
            _stop_owned(opener, own.runtime, own.proc)
            assert own.proc.poll() is not None
            assert other.proc is not None and other.runtime is not None
            assert _health(opener, other.runtime)["pid"] == other.proc.pid
        finally:
            _close(server)


def test_second_daemon_failure_stops_the_first() -> None:
    exe = _indexer()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    port = None
    with (
        tempfile.TemporaryDirectory(prefix="wb-first-") as first_tmp,
        tempfile.TemporaryFile() as err,
        pytest.raises(RuntimeError, match="second daemon failed"),
    ):
        home = Path(first_tmp)
        root = home / "mirror"
        shutil.copytree(FIXTURE, root)
        with _guard(opener) as (first, _second):
            first.adopt(*_daemon(exe, home, root, err))
            assert first.runtime is not None
            port = first.runtime["http_port"]
            raise RuntimeError("second daemon failed")
    assert port is not None
    with pytest.raises(OSError):
        opener.open(f"http://127.0.0.1:{port}/health", timeout=2)


def test_stop_is_not_sent_for_a_foreign_pid() -> None:
    exe = _indexer()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        with (
            tempfile.TemporaryDirectory(prefix="wb-foreign-") as tmp,
            tempfile.TemporaryFile() as err,
            _guard(opener) as (slot, _unused),
        ):
            home = Path(tmp)
            root = home / "mirror"
            shutil.copytree(FIXTURE, root)
            slot.adopt(*_daemon(exe, home, root, err))
            assert slot.runtime is not None and slot.proc is not None
            with pytest.raises(DaemonStopError):
                _stop_owned(opener, slot.runtime, stranger)
            assert stranger.poll() is None
            assert _health(opener, slot.runtime)["pid"] == slot.proc.pid
            assert slot.proc.poll() is None
    finally:
        _close(stranger)


def test_missing_index_refuses_on_jsonrpc_stdout() -> None:
    exe = _indexer()
    with tempfile.TemporaryDirectory(prefix="wb-empty-") as empty, tempfile.TemporaryFile() as err:
        home = Path(empty)
        (home / "daemon.toml").write_text(
            '[daemon]\nhttp_host = "127.0.0.1"\nhttp_port = 0\n[[paths]]\npath = '
            + json.dumps((home / "missing-mirror").as_posix())
            + '\nalias = "onec"\nlanguage = "bsl"\n',
            encoding="utf-8",
        )
        server, inbox = _serve(exe, home, err)
        try:
            _rpc(
                server,
                inbox,
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "stdio-contract", "version": "0"},
                },
                1,
            )
            _rpc(server, inbox, "notifications/initialized", None, None)
            refused, _elapsed = _rpc(
                server,
                inbox,
                "tools/call",
                {
                    "name": "read_file",
                    "arguments": {
                        "repo": "onec",
                        "path": "CommonModules/ПилотИндекса/Ext/Module.bsl",
                        "line_start": 1,
                        "line_end": 1,
                    },
                },
                2,
            )
        finally:
            _close(server)
        text = json.dumps(refused, ensure_ascii=False)
        assert "daemon_offline" in text
        assert "Демон не найден" in text
        assert refused.get("jsonrpc") == "2.0"
