# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Штатный serve --path из каталога с пробелами и кириллицей."""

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
MODULE = "CommonModules/ПилотИндекса/Ext/Module.bsl"
QUOTE = "&НаСервере"


def _indexer() -> Path:
    explicit = os.environ.get("BSL_INDEXER")
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            pytest.fail(f"BSL_INDEXER does not exist: {path}")
        return path
    for path in (
        ROOT / "tools" / "code-index-mcp" / "target" / "release" / "bsl-indexer",
        ROOT / "tools" / "code-index-mcp" / "target" / "release" / "bsl-indexer.exe",
    ):
        if path.is_file():
            return path
    return pytest.skip("bsl-indexer is not built")


def _close(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if proc.stdin not in (None, subprocess.DEVNULL) and not proc.stdin.closed:
        proc.stdin.close()
    if proc.poll() is None:
        try:
            proc.wait(8)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    for stream in (proc.stdout, proc.stderr):
        if stream not in (None, subprocess.DEVNULL) and not stream.closed:
            stream.close()


def _index(exe: Path, mirror: Path, home: Path) -> None:
    env = dict(os.environ, CODE_INDEX_HOME=str(home), NO_COLOR="1")
    subprocess.run([str(exe), "init", "--path", str(mirror)], check=True, env=env)
    subprocess.run([str(exe), "index", str(mirror), "--force"], check=True, env=env)


def _serve(exe: Path, cwd: Path, mirror: Path, home: Path) -> subprocess.Popen:
    env = dict(os.environ, CODE_INDEX_HOME=str(home), NO_COLOR="1")
    return subprocess.Popen(
        [str(exe), "serve", "--path", f"onec={mirror}", "--transport", "stdio"],
        cwd=str(cwd),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )


def _rpc_session(proc: subprocess.Popen):
    inbox: queue.Queue[str | None] = queue.Queue()

    def read() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            inbox.put(line)
        inbox.put(None)

    threading.Thread(target=read, daemon=True).start()

    def rpc(method: str, params: dict | None, req_id: int | None):
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if req_id is not None:
            message["id"] = req_id
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        if req_id is None:
            return None
        deadline = time.monotonic() + 20
        while True:
            line = inbox.get(timeout=max(0.1, deadline - time.monotonic()))
            if line is None:
                err = proc.stderr.read() if proc.stderr else ""
                raise RuntimeError(f"stdio EOF: {err[-1500:]}")
            payload = json.loads(line)
            if payload.get("id") == req_id:
                return payload

    init = rpc(
        "initialize",
        {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "serve-path", "version": "1"},
        },
        1,
    )
    assert "result" in init
    rpc("notifications/initialized", None, None)
    return rpc


def _tool_text(reply: dict) -> str:
    content = reply["result"]["content"][0]["text"]
    return content


def _runtime(home: Path) -> dict:
    return json.loads((home / "daemon.json").read_text(encoding="utf-8"))


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        probe = subprocess.run(
            ["powershell", "-NoProfile", "-Command", f"Get-Process -Id {pid} -ErrorAction SilentlyContinue"],
            capture_output=True,
            text=True,
        )
        return probe.returncode == 0 and str(pid) in probe.stdout
    return Path(f"/proc/{pid}").exists()


def test_serve_path_from_cyrillic_directory_lists_profile_and_stops_owned_daemon():
    exe = _indexer()
    with tempfile.TemporaryDirectory(prefix="1с стенд ") as raw:
        root = Path(raw)
        mirror = root / "зеркало фикстуры"
        home = root / "состояние индекса"
        shutil.copytree(FIXTURE, mirror)
        home.mkdir()
        _index(exe, mirror, home)

        foreign = subprocess.Popen(
            ["ping", "-t", "127.0.0.1"] if os.name == "nt" else ["sleep", "30"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        proc = None
        try:
            proc = _serve(exe, root, mirror, home)
            rpc = _rpc_session(proc)
            listed = rpc("tools/list", {}, 2)
            names = [tool["name"] for tool in listed["result"]["tools"]]
            assert "get_object_profile" in names
            assert "read_file" in names

            profile = json.loads(
                _tool_text(
                    rpc(
                        "tools/call",
                        {
                            "name": "get_object_profile",
                            "arguments": {"repo": "onec", "full_name": "CommonModule.ПилотИндекса"},
                        },
                        3,
                    )
                )
            )
            body = profile.get("result", profile)
            assert body["full_name"] == "CommonModule.ПилотИндекса"
            assert body["name"] == "ПилотИндекса"
            assert body["modules"][0]["object_id"] == "22222222-2222-2222-2222-222222222222"
            assert body["modules"][0]["code_path"] == MODULE
            read = json.loads(
                _tool_text(
                    rpc(
                        "tools/call",
                        {
                            "name": "read_file",
                            "arguments": {
                                "repo": "onec",
                                "path": MODULE,
                                "line_start": 1,
                                "line_end": 1,
                            },
                        },
                        4,
                    )
                )
            )
            read_body = read.get("result", read)
            assert QUOTE in read_body.get("content", "")
            toml = (home / "daemon.toml").read_text(encoding="utf-8")
            assert 'language = "bsl"' in toml
            runtime = _runtime(home)
            owned_pid = runtime["pid"]
            assert _pid_alive(owned_pid)
            _close(proc)
            proc = None
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and _pid_alive(owned_pid):
                time.sleep(0.1)
            assert not _pid_alive(owned_pid)
            assert foreign.poll() is None
        finally:
            _close(proc)
            if foreign.poll() is None:
                foreign.terminate()
                foreign.wait(5)


def test_missing_index_names_reason_and_next_step():
    exe = _indexer()
    with tempfile.TemporaryDirectory(prefix="1с нет индекса ") as raw:
        root = Path(raw)
        mirror = root / "зеркало"
        home = root / "состояние"
        shutil.copytree(FIXTURE, mirror)
        home.mkdir()
        proc = subprocess.run(
            [str(exe), "serve", "--path", f"onec={mirror}", "--transport", "stdio"],
            cwd=str(root),
            env=dict(os.environ, CODE_INDEX_HOME=str(home), NO_COLOR="1"),
            input="",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        text = (proc.stderr or "") + (proc.stdout or "")
        assert proc.returncode != 0
        assert "Индекс отсутствует" in text
        assert "04_index_1c_dump.ps1" in text
        assert not (mirror / ".code-index" / "index.db").exists()


def test_stopped_daemon_names_reason_and_next_step():
    exe = _indexer()
    with tempfile.TemporaryDirectory(prefix="1с демон ") as raw:
        root = Path(raw)
        mirror = root / "зеркало"
        home = root / "состояние"
        shutil.copytree(FIXTURE, mirror)
        home.mkdir()
        _index(exe, mirror, home)
        proc = _serve(exe, root, mirror, home)
        try:
            rpc = _rpc_session(proc)
            runtime = _runtime(home)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            request = urllib.request.Request(
                f"http://127.0.0.1:{runtime['http_port']}/stop",
                method="POST",
            )
            with opener.open(request, timeout=3):
                pass
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and _pid_alive(runtime["pid"]):
                time.sleep(0.1)
            assert not _pid_alive(runtime["pid"])
            reply = rpc(
                "tools/call",
                {
                    "name": "read_file",
                    "arguments": {"repo": "onec", "path": MODULE, "line_start": 1, "line_end": 1},
                },
                3,
            )
            text = _tool_text(reply)
            assert "daemon_offline" in text
            assert "остановлен" in text
            assert "Следующий шаг" in text
        finally:
            _close(proc)


def _read_quote(rpc) -> str:
    read = json.loads(
        _tool_text(
            rpc(
                "tools/call",
                {
                    "name": "read_file",
                    "arguments": {"repo": "onec", "path": MODULE, "line_start": 1, "line_end": 1},
                },
                5,
            )
        )
    )
    return read.get("result", read).get("content", "")


def test_second_client_on_same_home_is_refused_until_first_closes():
    exe = _indexer()
    with tempfile.TemporaryDirectory(prefix="1с два клиента ") as raw:
        root = Path(raw)
        mirror = root / "зеркало"
        home = root / "состояние"
        shutil.copytree(FIXTURE, mirror)
        home.mkdir()
        _index(exe, mirror, home)
        first = _serve(exe, root, mirror, home)
        second = None
        try:
            first_rpc = _rpc_session(first)
            assert QUOTE in _read_quote(first_rpc)
            second = _serve(exe, root, mirror, home)
            try:
                second_code = second.wait(8)
            except subprocess.TimeoutExpired:
                second.kill()
                second.wait(5)
                raise AssertionError("second serve stayed connected to a daemon owned by the first client")
            err = second.stderr.read() if second.stderr else ""
            assert second_code != 0
            assert "Параллельный запуск не поддерживается" in err
            assert "Следующий шаг" in err
            assert QUOTE in _read_quote(first_rpc)
        finally:
            _close(second)
            _close(first)

        again = _serve(exe, root, mirror, home)
        try:
            again_rpc = _rpc_session(again)
            assert QUOTE in _read_quote(again_rpc)
        finally:
            _close(again)


def test_foreign_daemon_in_another_home_keeps_answering():
    exe = _indexer()
    with tempfile.TemporaryDirectory(prefix="1с чужой демон ") as raw:
        root = Path(raw)
        mirror = root / "зеркало"
        home = root / "состояние"
        foreign_mirror = root / "чужое зеркало"
        foreign_home = root / "чужое состояние"
        shutil.copytree(FIXTURE, mirror)
        shutil.copytree(FIXTURE, foreign_mirror)
        home.mkdir()
        foreign_home.mkdir()
        _index(exe, mirror, home)
        _index(exe, foreign_mirror, foreign_home)
        (foreign_home / "daemon.toml").write_text(
            '[daemon]\nhttp_host = "127.0.0.1"\nhttp_port = 0\n[[paths]]\npath = '
            + json.dumps(foreign_mirror.as_posix(), ensure_ascii=False)
            + '\nalias = "onec"\nlanguage = "bsl"\n',
            encoding="utf-8",
        )
        foreign_env = dict(
            os.environ,
            CODE_INDEX_HOME=str(foreign_home),
            CODE_INDEX_DAEMON_DETACHED="1",
            NO_COLOR="1",
        )
        foreign = subprocess.Popen(
            [str(exe), "daemon", "run"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=foreign_env,
        )
        proc = None
        try:
            deadline = time.monotonic() + 30
            foreign_runtime = None
            while time.monotonic() < deadline and foreign.poll() is None:
                runtime_path = foreign_home / "daemon.json"
                if runtime_path.is_file():
                    foreign_runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
                    if foreign_runtime.get("pid") == foreign.pid:
                        break
                time.sleep(0.1)
            assert foreign_runtime is not None
            assert foreign_runtime["pid"] == foreign.pid
            proc = _serve(exe, root, mirror, home)
            rpc = _rpc_session(proc)
            assert QUOTE in _read_quote(rpc)
            _close(proc)
            proc = None
            assert foreign.poll() is None
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(
                f"http://127.0.0.1:{foreign_runtime['http_port']}/health", timeout=3
            ) as response:
                health = json.load(response)
            assert health["pid"] == foreign.pid
            assert health["paths"][0]["status"] == "ready"
        finally:
            _close(proc)
            if foreign.poll() is None:
                foreign.terminate()
                try:
                    foreign.wait(5)
                except subprocess.TimeoutExpired:
                    foreign.kill()
                    foreign.wait(5)


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object cleanup")
def test_failed_job_attach_stops_the_child_daemon():
    exe = _indexer()
    with tempfile.TemporaryDirectory(prefix="1с job ") as raw:
        root = Path(raw)
        mirror = root / "зеркало"
        home = root / "состояние"
        shutil.copytree(FIXTURE, mirror)
        home.mkdir()
        _index(exe, mirror, home)
        before = _bsl_pids()
        proc = subprocess.run(
            [str(exe), "serve", "--path", f"onec={mirror}", "--transport", "stdio"],
            cwd=str(root),
            env=dict(
                os.environ,
                CODE_INDEX_HOME=str(home),
                CODE_INDEX_TEST_FAIL_JOB_ATTACH="1",
                NO_COLOR="1",
            ),
            input="",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        text = (proc.stderr or "") + (proc.stdout or "")
        assert proc.returncode != 0
        assert "Job Object" in text
        assert "Дочерний процесс остановлен" in text
        leftover = _bsl_pids() - before
        assert not leftover
        assert not (home / "daemon.json").exists()


def _bsl_pids() -> set[int]:
    if os.name != "nt":
        return set()
    probe = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'bsl-indexer.exe' } | ForEach-Object { $_.ProcessId }",
        ],
        capture_output=True,
        text=True,
    )
    pids = set()
    for line in probe.stdout.splitlines():
        line = line.strip()
        if line.isdigit():
            pids.add(int(line))
    return pids
