# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Контракт штатного stdio поверх готового bsl-indexer. Не второй лаунчер и не живая 1С."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "code-index-045"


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


def _close(proc: subprocess.Popen) -> None:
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


def _stop(opener, port: int, proc: subprocess.Popen) -> None:
    try:
        opener.open(
            urllib.request.Request(f"http://127.0.0.1:{port}/stop", data=b"", method="POST"),
            timeout=2,
        ).close()
        proc.wait(8)
    except (OSError, subprocess.TimeoutExpired):
        _close(proc)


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
    while time.monotonic() < deadline and proc.poll() is None:
        try:
            runtime = json.loads((home / "daemon.json").read_text(encoding="utf-8"))
            with opener.open(f"http://127.0.0.1:{runtime['http_port']}/health", timeout=0.5) as response:
                paths = json.load(response)["paths"]
            if len(paths) == 1 and os.path.samefile(paths[0]["path"], root) and paths[0]["status"] == "ready":
                return proc, runtime
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(0.05)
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
    ):
        own_home, other_home = Path(own_tmp), Path(other_tmp)
        own_root, other_root = own_home / "mirror", other_home / "mirror"
        shutil.copytree(FIXTURE, own_root)
        shutil.copytree(FIXTURE, other_root)
        other, other_rt = _daemon(exe, other_home, other_root, err)
        own, own_rt = _daemon(exe, own_home, own_root, err)
        server, inbox = _serve(exe, own_home, err)
        try:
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
            print(f"TIMING_INITIALIZE_MS {init_ms:.1f}", flush=True)
            print(f"TIMING_FIRST_LIST_MS {list_ms:.1f}", flush=True)
            print(f"TIMING_READ_FILE_MS {read_ms:.1f}", flush=True)
        finally:
            _close(server)
            _stop(opener, own_rt["http_port"], own)
        assert own.poll() is not None
        with opener.open(f"http://127.0.0.1:{other_rt['http_port']}/health", timeout=2) as response:
            assert response.status == 200
        assert other.poll() is None
        _stop(opener, other_rt["http_port"], other)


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
