# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
# SPDX-License-Identifier: MIT
from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_passport_review_materials import DUMP, OBJECT, collector, saved_args


def live_args(tmp_path: Path) -> list[str]:
    args = saved_args(tmp_path / "result")
    index = args.index("--saved-responses")
    args[index : index + 2] = ["--binary", str(tmp_path / "fake-indexer")]
    return args


def test_live_limits_default_and_explicit_cli(tmp_path: Path) -> None:
    args = collector._parse_args(live_args(tmp_path))
    assert (args.daemon_timeout_seconds, args.rpc_timeout_seconds) == (60, 20)
    args = collector._parse_args([*live_args(tmp_path), "--daemon-timeout-seconds", "300", "--rpc-timeout-seconds", "45"])
    assert (args.daemon_timeout_seconds, args.rpc_timeout_seconds) == (300, 45)


@pytest.mark.parametrize(
    "flag,invalid",
    (
        ("--daemon-timeout-seconds", "0"),
        ("--daemon-timeout-seconds", "3601"),
        ("--rpc-timeout-seconds", "-1"),
        ("--rpc-timeout-seconds", "NaN"),
        ("--rpc-timeout-seconds", "inf"),
        ("--rpc-timeout-seconds", "601"),
        ("--rpc-timeout-seconds", "1.5"),
    ),
)
def test_rejects_invalid_cli_limits_without_output(tmp_path: Path, flag: str, invalid: str) -> None:
    with pytest.raises(SystemExit) as exc:
        collector.main([*live_args(tmp_path), flag, invalid])
    assert exc.value.code == 2  # argparse usage error, not an index diagnostic.
    assert not (tmp_path / "result").exists()


def test_replay_rejects_irrelevant_live_option(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        collector.main([*saved_args(tmp_path / "result"), "--rpc-timeout-seconds", "30"])
    assert not (tmp_path / "result").exists()


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Process:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO()
        self.code: int | None = None

    def poll(self) -> int | None:
        return self.code

    def terminate(self) -> None:
        self.code = -15

    def wait(self, timeout: float | None = None) -> int:
        assert self.code is not None
        return self.code


class FakeLive:
    """Deterministic clock, local subprocess/health endpoints and RPC lines.

    All snapshot verification/copy and report generation are production code on
    the checked-in tiny public fixture. No external process or network runs.
    """

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ready_after: float, flood: bool = False) -> None:
        self.binary = tmp_path / "fake-indexer"
        self.binary.write_bytes(b"synthetic fake")
        self.clock = Clock()
        self.ready_after = ready_after
        self.flood = flood
        self.flood_interval = 0.35
        self.daemon = Process(100)
        self.serve = Process(101)
        self.launched: list[Process] = []
        self.home: Path | None = None
        self.stops = 0
        self.rpc_reads = 0
        self.response_queue = [
            b'{"jsonrpc":"2.0","id":1,"result":{}}\n',
            b'{"jsonrpc":"2.0","id":2,"result":{"tools":[]}}\n',
        ]
        monkeypatch.setattr(collector, "time", self.clock)
        monkeypatch.setattr(collector.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout="fake", stderr=""))
        monkeypatch.setattr(collector.subprocess, "Popen", self.popen)
        monkeypatch.setattr(collector.urllib.request, "build_opener", lambda *_: self)
        monkeypatch.setattr(collector, "queue", SimpleNamespace(Queue=lambda: self, Empty=collector.queue.Empty))

    def popen(self, args: list[str], **kwargs: Any) -> Process:
        self.home = Path(kwargs["env"]["CODE_INDEX_HOME"])
        if args[1] == "daemon":
            (self.home / "daemon.json").write_text(
                json.dumps({"pid": self.daemon.pid, "http_host": "127.0.0.1", "http_port": 12345}), encoding="utf-8"
            )
            self.launched.append(self.daemon)
            return self.daemon
        assert args[1] == "serve"
        self.launched.append(self.serve)
        return self.serve

    def open(self, request: Any, timeout: float) -> io.BytesIO:
        if not isinstance(request, str):
            assert request.full_url.endswith("/stop")
            self.stops += 1
            self.daemon.terminate()
            return io.BytesIO(b"")
        assert request.endswith("/health")
        assert self.home is not None
        return io.BytesIO(
            json.dumps(
                {
                    "paths": [
                        {
                            "path": str(self.home / "mirror"),
                            "status": "ready" if self.clock.now >= self.ready_after else "indexing",
                        }
                    ]
                }
            ).encode()
        )

    def put(self, item: Any) -> None:
        # The fake stdout reader has no actual data; get() below scripts it.
        pass

    def get(self, timeout: float) -> bytes:
        self.rpc_reads += 1
        if self.flood and self.rpc_reads <= 4:
            self.clock.now += self.flood_interval
            return b'{"jsonrpc":"2.0","id":999,"result":{}}\n'
        return self.response_queue.pop(0)


def test_readiness_timeout_stops_only_owned_daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live = FakeLive(tmp_path, monkeypatch, ready_after=2)
    with pytest.raises(collector.ReviewCollectionError, match=r"1 сек"):
        collector.run_live_stdio(live.binary, DUMP, OBJECT, "bsl", daemon_timeout_seconds=1)
    assert live.launched == [live.daemon]
    assert live.daemon.poll() is not None
    assert live.stops == 0  # never POST /stop on an unready runtime.
    assert live.home is not None and not live.home.exists()


def test_explicit_longer_readiness_wait_succeeds_and_reports_stages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    live = FakeLive(tmp_path, monkeypatch, ready_after=2)
    result = collector.run_live_stdio(live.binary, DUMP, OBJECT, "bsl", daemon_timeout_seconds=4, rpc_timeout_seconds=1)
    assert "tools-list.stdio.json" in result["responses"]
    assert live.clock.now >= 2
    assert live.daemon.poll() is not None and live.serve.poll() is not None
    assert live.stops == 1
    assert live.home is not None and not live.home.exists()
    assert any("mirror-copy" in entry for entry in result["log"])
    assert any("snapshot-after-copy" in entry for entry in result["log"])
    assert any("daemon-ready" in entry for entry in result["log"])
    assert "mirror-copy" in capsys.readouterr().err


def test_unrelated_responses_never_extend_rpc_deadline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = FakeLive(tmp_path, monkeypatch, ready_after=0, flood=True)
    with pytest.raises(collector.ReviewCollectionError, match=r"initialize.*1 сек"):
        collector.run_live_stdio(live.binary, DUMP, OBJECT, "bsl", rpc_timeout_seconds=1)
    assert live.daemon.poll() is not None and live.serve.poll() is not None
    assert live.stops == 1
    assert live.rpc_reads < 5
    assert live.home is not None and not live.home.exists()


def test_default_rpc_deadline_does_not_accept_late_reply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live = FakeLive(tmp_path, monkeypatch, ready_after=0, flood=True)
    live.flood_interval = 8.0
    with pytest.raises(collector.ReviewCollectionError, match=r"initialize.*20 сек"):
        collector.run_live_stdio(live.binary, DUMP, OBJECT, "bsl")
    assert live.daemon.poll() is not None and live.serve.poll() is not None


@pytest.mark.parametrize("keyword,value", (("daemon_timeout_seconds", 0), ("rpc_timeout_seconds", float("nan"))))
def test_invalid_direct_api_limit_refused_before_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    keyword: str,
    value: Any,
) -> None:
    live = FakeLive(tmp_path, monkeypatch, ready_after=0)
    with pytest.raises(collector.ReviewCollectionError, match="timeout"):
        collector.run_live_stdio(live.binary, DUMP, OBJECT, "bsl", **{keyword: value})
    assert not live.launched


def test_live_version_timeout_preserves_diagnostic_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live = FakeLive(tmp_path, monkeypatch, ready_after=0)

    def time_out(*_args: Any, **kwargs: Any) -> None:
        raise collector.subprocess.TimeoutExpired("fake --version", kwargs["timeout"])

    monkeypatch.setattr(collector.subprocess, "run", time_out)
    args = [*live_args(tmp_path), "--daemon-timeout-seconds", "100", "--rpc-timeout-seconds", "30"]
    assert collector.main(args) == collector.EXIT_INDEX_UNAVAILABLE
    output = tmp_path / "result"
    assert (output / "raw/live-stdio-error.json").is_file()
    run = json.loads((output / "run.json").read_bytes())
    assert run["live_limits_seconds"] == {"daemon_ready": 100, "rpc_response": 30}
    assert run["automatic_confirmations"] == 0 and run["whole_export_verified"] is False
    assert any("mirror-copy" in entry for entry in run["log"])
    assert any("snapshot-after-copy" in entry for entry in run["log"])
    assert not live.launched


@pytest.mark.parametrize("ready_after, phase, outcome", [(2, "daemon-ready", "not_ready"), (0, "rpc-initialize", "timeout")])
def test_structured_deadline(tmp_path, monkeypatch, capsys, ready_after, phase, outcome):
    monkeypatch.setenv("WORKBENCH_PHASES", "1")
    live = FakeLive(tmp_path, monkeypatch, ready_after=ready_after, flood=True)
    with pytest.raises(collector.ReviewCollectionError):
        collector.run_live_stdio(live.binary, DUMP, OBJECT, "bsl", daemon_timeout_seconds=1, rpc_timeout_seconds=1)
    events = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    assert any(e["event"] == "limits" and e["daemon_seconds"] == e["rpc_seconds"] == 1 for e in events)
    assert any(e["phase"] == phase and e["event"] == outcome and e["elapsed_ns"] >= 0 for e in events)
    assert str(tmp_path) not in str(events)
