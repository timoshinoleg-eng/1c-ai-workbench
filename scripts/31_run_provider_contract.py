from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from provider_contract.suite import run_suite


def _sha() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        return "unknown"
    return result.stdout.strip()


def _markdown(report: dict[str, object]) -> str:
    lines = [
        "# Provider contract report",
        "",
        f"SHA: `{report.get('sha', 'unknown')}`",
        "Network: loopback only. Live provider calls: not run.",
        "",
        "| Provider | Mock | Live |",
        "| --- | --- | --- |",
    ]
    providers = report.get("providers")
    if not isinstance(providers, list):
        raise AssertionError("report has no providers")
    rows = [item for item in providers if isinstance(item, dict)]
    for item in rows:
        lines.append(f"| {item['provider']} | {item['mock']} | {item['live']} |")
    for item in rows:
        lines.append("")
        lines.append(f"## {item['provider']}")
        scenarios = item.get("scenarios")
        if isinstance(scenarios, list):
            for scenario in scenarios:
                if isinstance(scenario, dict):
                    lines.append(f"- {scenario['name']}: {scenario['status']} — {scenario['detail']}")
        contracts = item.get("contracts")
        if isinstance(contracts, list):
            lines.append("")
            lines.append("Contracts:")
            for url in contracts:
                lines.append(f"- {url}")
    lines.append("")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Loopback provider contract. Does not call external providers.")
    parser.add_argument("--json-report", type=Path)
    parser.add_argument("--markdown-report", type=Path)
    args = parser.parse_args()
    report = run_suite(ROOT)
    report["sha"] = _sha()
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    markdown = _markdown(report)
    # The mock uses synthetic secrets. A leaked value must fail the command even if a scenario missed it.
    for secret in (
        "synthetic-gigachat-authorization-key",
        "synthetic-deepseek-api-key",
        "synthetic-access-token-1",
        "synthetic-access-token-2",
    ):
        if secret in rendered or secret in markdown:
            print("secret appeared in the report", file=sys.stderr)
            return 1
    print(markdown, end="")
    if args.json_report:
        args.json_report.parent.mkdir(parents=True, exist_ok=True)
        args.json_report.write_text(rendered + "\n", encoding="utf-8")
    if args.markdown_report:
        args.markdown_report.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_report.write_text(markdown, encoding="utf-8")
    providers = report["providers"]
    if not isinstance(providers, list):
        return 1
    if any(isinstance(item, dict) and item.get("mock") != "MOCK_PASS" for item in providers):
        return 1
    if any(isinstance(item, dict) and item.get("live") != "LIVE_NOT_RUN" for item in providers):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
