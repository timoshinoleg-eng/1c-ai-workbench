"""Score one 20-question pilot journal.

This is not ``scripts/26_run_prism_eval.py``. PRISM checks indexer citations
on a synthetic fixture and does not measure search, agent answers, or time.
This tool only adds up a journal. It does not launch MCP, read a 1C dump,
or turn a synthetic fixture into a real 1C run.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

PROTOCOL_QUESTIONS = 20
MIN_CORRECT = 18
MIN_SAVINGS = 0.30
MODES = ("rg", "workbench", "regsorm")
SOURCE_FORMATS = ("configurator", "edt")
TIME_FIELDS = ("search_seconds", "review_seconds", "fix_seconds")

REASON_TEXT = {
    "invalid_format": "некорректный формат",
    "mixed_source_format": "смешаны EDT и выгрузка Конфигуратора",
    "question_count": "заявленный набор не из 20 вопросов",
    "duplicate_declaration": "в заявленном наборе повторяется ID",
    "duplicate": "дубликат вопроса",
    "missing_question": "пропуск вопроса",
    "missing_mode": "нет режима rg, workbench или regsorm",
    "missing_time": "отсутствует время",
    "recovery_unmeasured": "время восстановления не измерено",
    "undeclared_question": "ответ вне заявленного набора",
    "accuracy": "верных ответов Workbench меньше 18 из 20",
    "critical": "есть критическая ошибка Workbench",
    "time_savings": "экономия полного времени Workbench против rg меньше 30%",
    "baseline_time": "полное время rg неполное или неположительное",
}

ATTRIBUTION_TEXT = {
    "index_miss": "индекс не нашёл",
    "agent_did_not_call": "агент не вызвал",
    "agent_distorted": "агент исказил ответ",
    "insufficient_data": "данных недостаточно",
    "not_recorded": "трасса не записана",
    "no_fault": "трасса не показывает пропуск",
}


def synthetic_honest_journal() -> dict[str, Any]:
    """Synthetic threshold pass. Not a 1C dump and not a real pilot."""
    question_ids = [f"q{number:02d}" for number in range(1, PROTOCOL_QUESTIONS + 1)]
    answers: list[dict[str, Any]] = []
    for question_id in question_ids:
        answers.append(_row(question_id, "rg", correct=True, search=40, review=10, fix=0))
        wrong = question_id in {"q19", "q20"}
        answers.append(
            _row(
                question_id,
                "workbench",
                correct=not wrong,
                search=40 if wrong else 20,
                review=20 if wrong else 5,
                fix=30 if wrong else 0,
            )
        )
        answers.append(_row(question_id, "regsorm", correct=True, search=30, review=10, fix=0))
    return {
        "schema_version": 1,
        "synthetic": True,
        "source_format": "configurator",
        "question_ids": question_ids,
        "answers": answers,
    }


def _row(
    question_id: str,
    mode: str,
    *,
    correct: bool,
    search: int,
    review: int,
    fix: int,
) -> dict[str, Any]:
    return {
        "question_id": question_id,
        "mode": mode,
        "correct": correct,
        "critical": False,
        "search_seconds": search,
        "review_seconds": review,
        "fix_seconds": fix,
    }


def _is_time(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _whole(value: float) -> int | float:
    if value == int(value):
        return int(value)
    return value


def classify_observation(observation: object) -> dict[str, Any]:
    """Classify a trace only when the journal actually recorded one.

    A successful ``rg`` fallback never clears an indexer miss. Missing fields
    stay ``insufficient_data`` instead of becoming a guessed cause.
    """
    if observation is None:
        return {"label": "not_recorded", "rg_fallback_hit": None, "fallback_clears_miss": False}
    if not isinstance(observation, dict):
        return {"label": "insufficient_data", "rg_fallback_hit": None, "fallback_clears_miss": False}

    required = ("indexer_called", "indexer_found", "agent_called_indexer", "agent_distorted")
    if any(key not in observation or not isinstance(observation[key], bool) for key in required):
        fallback = observation.get("rg_fallback_hit")
        fallback_hit = fallback if isinstance(fallback, bool) else None
        return {"label": "insufficient_data", "rg_fallback_hit": fallback_hit, "fallback_clears_miss": False}

    fallback = observation.get("rg_fallback_hit")
    fallback_hit = fallback if isinstance(fallback, bool) else None
    if observation["indexer_called"] and not observation["indexer_found"]:
        label = "index_miss"
    elif not observation["agent_called_indexer"]:
        label = "agent_did_not_call"
    elif observation["agent_distorted"]:
        label = "agent_distorted"
    elif observation["indexer_called"] and observation["indexer_found"]:
        label = "no_fault"
    else:
        label = "insufficient_data"
    return {"label": label, "rg_fallback_hit": fallback_hit, "fallback_clears_miss": False}


def score_journal(journal: object) -> dict[str, Any]:
    reasons: list[str] = []
    if not isinstance(journal, dict):
        return _report(reasons=["invalid_format"], source_format=None, synthetic=False, question_ids=[])

    synthetic = journal.get("synthetic") is True
    source_format = journal.get("source_format")
    if journal.get("schema_version") != 1 or source_format not in SOURCE_FORMATS:
        reasons.append("invalid_format")
    question_ids = journal.get("question_ids")
    answers = journal.get("answers")
    if not isinstance(question_ids, list) or not isinstance(answers, list):
        reasons.append("invalid_format")
        question_ids = []
        answers = []
    ids_are_strings = all(isinstance(question_id, str) and question_id for question_id in question_ids)
    if not ids_are_strings:
        reasons.append("invalid_format")
    else:
        if len(question_ids) != PROTOCOL_QUESTIONS:
            reasons.append("question_count")
        if len(question_ids) != len(set(question_ids)):
            reasons.append("duplicate_declaration")

    declared = [question_id for question_id in question_ids if isinstance(question_id, str)]
    declared_set = set(declared)
    parsed: dict[str, dict[str, dict[str, Any]]] = {mode: {} for mode in MODES}
    duplicates: dict[str, list[str]] = {mode: [] for mode in MODES}
    attributions: dict[str, dict[str, dict[str, Any]]] = {mode: {} for mode in MODES}

    for answer in answers:
        parsed_row = _parse_answer(answer, source_format, declared_set, reasons)
        if parsed_row is None:
            continue
        mode = parsed_row["mode"]
        question_id = parsed_row["question_id"]
        if question_id in parsed[mode]:
            duplicates[mode].append(question_id)
            continue
        parsed[mode][question_id] = parsed_row
        attributions[mode][question_id] = parsed_row["attribution"]

    modes: dict[str, Any] = {}
    for mode in MODES:
        modes[mode] = _mode_stats(declared, parsed[mode], duplicates[mode], reasons)

    structural = {
        "invalid_format",
        "mixed_source_format",
        "question_count",
        "duplicate_declaration",
        "duplicate",
        "missing_question",
        "missing_mode",
        "missing_time",
        "recovery_unmeasured",
        "undeclared_question",
    }
    structurally_sound = not any(reason in reasons for reason in structural)
    rg_seconds = modes["rg"]["full_seconds"]
    workbench_seconds = modes["workbench"]["full_seconds"]
    savings: int | float | None = None
    if structurally_sound:
        if not isinstance(rg_seconds, (int, float)) or not isinstance(workbench_seconds, (int, float)) or rg_seconds <= 0:
            reasons.append("baseline_time")
        else:
            savings = _whole((rg_seconds - workbench_seconds) / rg_seconds)
            if modes["workbench"]["correct"] < MIN_CORRECT:
                reasons.append("accuracy")
            if modes["workbench"]["critical"] != 0:
                reasons.append("critical")
            if savings < MIN_SAVINGS:
                reasons.append("time_savings")

    unique_reasons = list(dict.fromkeys(reasons))
    threshold_met = not unique_reasons and source_format in SOURCE_FORMATS
    return _report(
        reasons=unique_reasons,
        source_format=source_format if source_format in SOURCE_FORMATS else None,
        synthetic=synthetic,
        question_ids=declared,
        modes=modes,
        attributions=attributions,
        savings=savings,
        threshold_met=threshold_met,
        comparison_complete=structurally_sound and "baseline_time" not in unique_reasons,
    )


def _parse_answer(
    answer: object,
    source_format: object,
    declared: set[str],
    reasons: list[str],
) -> dict[str, Any] | None:
    if not isinstance(answer, dict):
        reasons.append("invalid_format")
        return None
    row_format = answer.get("source_format", source_format)
    if "source_format" in answer and row_format != source_format:
        reasons.append("mixed_source_format")
        return None
    question_id = answer.get("question_id")
    mode = answer.get("mode")
    if not isinstance(question_id, str) or mode not in MODES:
        reasons.append("invalid_format")
        return None
    if question_id not in declared:
        reasons.append("undeclared_question")
        return None
    correct = answer.get("correct")
    critical = answer.get("critical")
    if not isinstance(correct, bool) or not isinstance(critical, bool) or (correct and critical):
        reasons.append("invalid_format")
        return None
    times: dict[str, int | float | None] = {}
    for field in TIME_FIELDS:
        value = answer.get(field, None)
        if value is None:
            times[field] = None
            reasons.append("missing_time")
            if field == "fix_seconds" and not correct:
                reasons.append("recovery_unmeasured")
        elif not _is_time(value):
            reasons.append("invalid_format")
            return None
        else:
            times[field] = value
    observation = answer.get("observation")
    if "observation" not in answer:
        observation = None
    return {
        "question_id": question_id,
        "mode": mode,
        "correct": correct,
        "critical": critical,
        "times": times,
        "attribution": classify_observation(observation),
    }


def _mode_stats(
    declared: list[str],
    rows: dict[str, dict[str, Any]],
    duplicate_ids: list[str],
    reasons: list[str],
) -> dict[str, Any]:
    missing = [question_id for question_id in declared if question_id not in rows and question_id not in duplicate_ids]
    if duplicate_ids:
        reasons.append("duplicate")
    if missing:
        reasons.append("missing_question")
    if not rows and not duplicate_ids:
        reasons.append("missing_mode")

    unmeasured = [
        question_id for question_id, row in rows.items() if any(row["times"][field] is None for field in TIME_FIELDS)
    ]
    recovery = [
        question_id for question_id, row in rows.items() if not row["correct"] and row["times"]["fix_seconds"] is None
    ]
    complete = not duplicate_ids and not missing and not unmeasured and len(rows) == len(declared) and len(declared) > 0
    correct = sum(1 for row in rows.values() if row["correct"])
    critical = sum(1 for row in rows.values() if row["critical"])
    incorrect_ids = [question_id for question_id, row in rows.items() if not row["correct"]]
    full_seconds: int | float | None = None
    if complete:
        full_seconds = _whole(sum(float(row["times"][field]) for row in rows.values() for field in TIME_FIELDS))
    return {
        "correct": correct if complete else None,
        "incorrect": len(incorrect_ids) if complete else None,
        "critical": critical if complete else None,
        "declared": len(declared),
        "full_seconds": full_seconds,
        "missing_ids": missing,
        "duplicate_ids": list(dict.fromkeys(duplicate_ids)),
        "unmeasured_time_ids": unmeasured,
        "unmeasured_recovery_ids": recovery,
        "included_incorrect_ids": incorrect_ids if complete else [],
        "complete": complete,
    }


def _report(
    *,
    reasons: list[str],
    source_format: str | None,
    synthetic: bool,
    question_ids: list[str],
    modes: dict[str, Any] | None = None,
    attributions: dict[str, dict[str, dict[str, Any]]] | None = None,
    savings: int | float | None = None,
    threshold_met: bool = False,
    comparison_complete: bool = False,
) -> dict[str, Any]:
    empty_mode = {
        "correct": None,
        "incorrect": None,
        "critical": None,
        "declared": len(question_ids),
        "full_seconds": None,
        "missing_ids": [],
        "duplicate_ids": [],
        "unmeasured_time_ids": [],
        "unmeasured_recovery_ids": [],
        "included_incorrect_ids": [],
        "complete": False,
    }
    mode_report = modes or {mode: dict(empty_mode) for mode in MODES}
    configurator_threshold = bool(threshold_met and source_format == "configurator")
    edt_threshold = bool(threshold_met and source_format == "edt")
    return {
        "schema_version": 1,
        "report_kind": "pilot-journal-summary",
        "synthetic": synthetic,
        "real_1c_run_verified": False,
        "claims_real_1c_run": False,
        "source_format": source_format,
        "question_ids": question_ids,
        "question_count": len(question_ids),
        "modes": mode_report,
        "attributions": attributions or {mode: {} for mode in MODES},
        "workbench_vs_rg": {
            "correct": None if modes is None else modes["workbench"]["correct"],
            "critical": None if modes is None else modes["workbench"]["critical"],
            "full_seconds_workbench": None if modes is None else modes["workbench"]["full_seconds"],
            "full_seconds_rg": None if modes is None else modes["rg"]["full_seconds"],
            "time_savings_ratio": savings,
        },
        "comparison_complete": comparison_complete,
        "threshold_met": threshold_met,
        "counts_as_configurator_threshold": configurator_threshold,
        "counts_as_edt_threshold": edt_threshold,
        "verdict": "PASS" if threshold_met else "FAIL",
        "gate_reasons": reasons,
        "disclaimer": (
            "Синтетический журнал. Это не прогон на выгрузке 1С."
            if synthetic
            else "Сборщик только сложил журнал. Прогон на 1С он не выполнял и не подтверждает."
        ),
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Сводка журнала пилота",
        "",
        report["disclaimer"],
        "PRISM (`scripts/26_run_prism_eval.py`) сюда не входит: это цитаты индексатора на фикстуре, не 20 вопросов.",
        f"Формат выгрузки: `{report['source_format'] or 'не задан'}`. EDT и Конфигуратор в одну сводку не смешиваются.",
        "",
        "| Режим | Верные | Критические | Полное время, с |",
        "| --- | ---: | ---: | ---: |",
    ]
    notes: list[str] = []
    for mode in MODES:
        stats = report["modes"][mode]
        lines.append(
            f"| {mode} | {_ratio(stats['correct'], stats['declared'])} | {_cell(stats['critical'])} | "
            f"{_cell(stats['full_seconds'])} |"
        )
        if stats["included_incorrect_ids"]:
            joined = ", ".join(stats["included_incorrect_ids"])
            notes.append(f"{mode}: неверные ответы оставлены в точности и времени: {joined}.")
        if stats["missing_ids"]:
            notes.append(f"{mode}: пропущены {', '.join(stats['missing_ids'])}.")
        if stats["duplicate_ids"]:
            notes.append(f"{mode}: дубликаты {', '.join(stats['duplicate_ids'])}.")
    savings = report["workbench_vs_rg"]["time_savings_ratio"]
    savings_text = "не посчитана" if savings is None else f"{savings * 100:.1f}%"
    lines.extend(
        [
            "",
            f"Экономия полного времени Workbench против rg: {savings_text} (порог 30%).",
            f"Сравнение полное: {'да' if report['comparison_complete'] else 'нет'}.",
            (
                "Порог Конфигуратора: PASS."
                if report["counts_as_configurator_threshold"]
                else "Порог Конфигуратора: не зачтён."
            ),
            (
                "Порог EDT: PASS. Это не зачёт выгрузки Конфигуратора."
                if report["counts_as_edt_threshold"]
                else "Порог EDT: не зачтён."
            ),
            f"Вердикт журнала: **{report['verdict']}**.",
        ]
    )
    if notes:
        lines.append("")
        lines.extend(notes)
    if report["gate_reasons"]:
        translated = ", ".join(REASON_TEXT[reason] for reason in report["gate_reasons"])
        lines.append(f"Почему не зелёный: {translated}.")
    lines.extend(["", "## Трасса", ""])
    lines.extend(_trace_lines(report))
    lines.append("")
    return "\n".join(lines)


def _ratio(correct: object, declared: object) -> str:
    if not isinstance(correct, int) or not isinstance(declared, int):
        return "не посчитано"
    return f"{correct}/{declared}"


def _cell(value: object) -> str:
    if value is None:
        return "не посчитано"
    return str(value)


def _trace_lines(report: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    recorded = False
    for mode in MODES:
        for question_id, item in report["attributions"][mode].items():
            label = item["label"]
            if label == "not_recorded":
                continue
            recorded = True
            fallback = ""
            if label == "index_miss" and item["rg_fallback_hit"] is True:
                fallback = "; запасной rg пропуск индексатора не отменяет"
            lines.append(f"- {mode} {question_id}: {ATTRIBUTION_TEXT[label]}{fallback}.")
    if not recorded:
        lines.append("Прямой вызов индексатора и трасса агента не переданы: причину пропуска не выдумываем.")
    return lines


def self_check() -> tuple[str, list[tuple[str, bool]]]:
    honest = synthetic_honest_journal()
    honest_report = score_journal(honest)
    critical_report = score_journal(_mutate_workbench(honest, "q19", critical=True))
    duplicate = json.loads(json.dumps(honest))
    duplicate["answers"].append(_row("q19", "workbench", correct=True, search=1, review=0, fix=0))
    duplicate_report = score_journal(duplicate)
    skipped = json.loads(json.dumps(honest))
    skipped["answers"] = [
        answer for answer in skipped["answers"] if not (answer["mode"] == "workbench" and answer["question_id"] == "q20")
    ]
    skipped_report = score_journal(skipped)
    kept = json.loads(json.dumps(honest))
    for answer in kept["answers"]:
        if answer["mode"] == "workbench" and answer["correct"] is False:
            answer["fix_seconds"] = 500
    kept_report = score_journal(kept)
    illusion = (1000 - 450) / 1000
    checks = [
        (
            "honest_pass",
            honest_report["verdict"] == "PASS"
            and honest_report["counts_as_configurator_threshold"] is True
            and honest_report["real_1c_run_verified"] is False,
        ),
        ("one_critical", critical_report["verdict"] == "FAIL" and "critical" in critical_report["gate_reasons"]),
        (
            "duplicate",
            duplicate_report["verdict"] == "FAIL" and duplicate_report["workbench_vs_rg"]["time_savings_ratio"] is None,
        ),
        (
            "skipped_question",
            skipped_report["verdict"] == "FAIL" and skipped_report["workbench_vs_rg"]["time_savings_ratio"] is None,
        ),
        (
            "kept_failures_block_false_savings",
            kept_report["verdict"] == "FAIL"
            and kept_report["modes"]["workbench"]["correct"] == 18
            and kept_report["workbench_vs_rg"]["time_savings_ratio"] is not None
            and kept_report["workbench_vs_rg"]["time_savings_ratio"] < MIN_SAVINGS
            and kept_report["workbench_vs_rg"]["time_savings_ratio"] != illusion,
        ),
    ]
    return render_markdown(honest_report), checks


def _mutate_workbench(journal: dict[str, Any], question_id: str, **changes: Any) -> dict[str, Any]:
    clone = json.loads(json.dumps(journal))
    for answer in clone["answers"]:
        if answer["mode"] == "workbench" and answer["question_id"] == question_id:
            answer.update(changes)
    return clone


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Score a 20-question pilot journal. Does not run 1C.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--journal", type=Path, help="Path to one journal JSON file.")
    source.add_argument("--self-check", action="store_true", help="Run the synthetic journal checks.")
    parser.add_argument("--json", action="store_true", help="Print JSON instead of Markdown.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.self_check:
        markdown, checks = self_check()
        failed = [name for name, passed in checks if not passed]
        if args.json:
            payload = {"checks": [{"name": name, "passed": passed} for name, passed in checks], "failed": failed}
            sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        else:
            sys.stdout.write(markdown)
            sys.stdout.write("\n## Синтетические проверки\n\n")
            for name, passed in checks:
                sys.stdout.write(f"- {name}: {'PASS' if passed else 'FAIL'}\n")
            sys.stdout.write("\nЭти проверки не являются прогоном на 1С.\n")
        return 1 if failed else 0

    try:
        journal = json.loads(args.journal.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"Не прочитан журнал: {exc}\n")
        return 2
    report = score_journal(journal)
    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(render_markdown(report))
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
