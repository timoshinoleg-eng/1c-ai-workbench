"""Score one 20-question pilot journal.

This is not ``scripts/26_run_prism_eval.py``. PRISM checks indexer citations
on a synthetic fixture and does not measure search, agent answers, or time.
This tool only adds up a journal. It does not launch MCP, read a 1C dump,
or turn a synthetic fixture into a real 1C run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

PROTOCOL_QUESTIONS = 20
MIN_CORRECT = 18
MIN_SAVINGS = 0.30
MODES = ("rg", "workbench", "regsorm")
SOURCE_FORMATS = ("configurator", "edt")
TIME_FIELDS = ("search_seconds", "review_seconds", "fix_seconds")
MANIFEST_PATH = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "pilot-journal" / "question-manifest.json"
JOURNAL_SCHEMA_VERSION = 2
REPORT_SCHEMA_VERSION = 2

REASON_TEXT = {
    "invalid_format": "некорректный формат",
    "mixed_source_format": "смешаны EDT и выгрузка Конфигуратора",
    "question_count": "заявленный набор не из 20 вопросов",
    "duplicate_declaration": "в заявленном наборе повторяется ID",
    "duplicate": "дубликат вопроса",
    "missing_question": "пропуск вопроса",
    "missing_mode": "нет режима rg, workbench или regsorm",
    "missing_time": "отсутствует время",
    "unexpected_fix_time": "время исправления указано у верного ответа",
    "zero_row_time": "полное время отдельной попытки равно нулю",
    "negative_time": "отрицательное время",
    "non_numeric_time": "нечисловое время",
    "time_out_of_range": "время вне допустимого числового диапазона",
    "recovery_unmeasured": "время восстановления не измерено",
    "undeclared_question": "ответ вне заявленного манифеста",
    "manifest_mismatch": "список журнала не совпал с зафиксированным манифестом",
    "baseline_time": "полное время rg нулевое или неполное",
    "workbench_time": "полное время Workbench нулевое или неполное",
    "not_first_attempt": "записана не первая попытка или тип попытки не указан",
    "incomparable_measurements": "замеры не принадлежат одному объявленному запуску",
    "not_configurator": "это не выгрузка Конфигуратора и не порог 20 вопросов",
    "invalid_edt": "EDT должен быть тремя отдельными кейсами",
    "accuracy": "верных ответов Workbench меньше 18 из 20",
    "critical": "есть критическая ошибка Workbench",
    "time_savings": "экономия полного времени Workbench против rg меньше 30%",
}

INVALID_REASONS = {
    "invalid_format",
    "mixed_source_format",
    "question_count",
    "duplicate_declaration",
    "duplicate",
    "missing_question",
    "missing_mode",
    "missing_time",
    "unexpected_fix_time",
    "zero_row_time",
    "negative_time",
    "non_numeric_time",
    "time_out_of_range",
    "recovery_unmeasured",
    "undeclared_question",
    "manifest_mismatch",
    "baseline_time",
    "workbench_time",
    "not_first_attempt",
    "incomparable_measurements",
    "not_configurator",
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
    run_id = "synthetic-honest-pass"
    manifest_sha256 = load_protocol_manifest()["sha256"]
    answers: list[dict[str, Any]] = []
    for question_id in question_ids:
        answers.append(_row(question_id, "rg", correct=True, search=40, review=10, fix=0, run_id=run_id))
        wrong = question_id in {"q19", "q20"}
        answers.append(
            _row(
                question_id,
                "workbench",
                correct=not wrong,
                search=40 if wrong else 20,
                review=20 if wrong else 5,
                fix=30 if wrong else 0,
                run_id=run_id,
            )
        )
        answers.append(_row(question_id, "regsorm", correct=True, search=30, review=10, fix=0, run_id=run_id))
    return {
        "schema_version": JOURNAL_SCHEMA_VERSION,
        "synthetic": True,
        "run_id": run_id,
        "manifest_sha256": manifest_sha256,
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
    run_id: str | None = "synthetic-honest-pass",
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "question_id": question_id,
        "mode": mode,
        "attempt": 1,
        "correct": correct,
        "critical": False,
        "search_seconds": search,
        "review_seconds": review,
        "fix_seconds": fix,
    }
    if run_id is not None:
        row["run_id"] = run_id
    return row


def _is_time(value: object) -> bool:
    return _time_problem(value) is None


def _time_problem(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "non_numeric_time"
    if isinstance(value, int):
        if value < 0:
            return "negative_time"
        try:
            float(value)
        except OverflowError:
            return "time_out_of_range"
        return None
    if not math.isfinite(value):
        return "non_numeric_time"
    if value < 0:
        return "negative_time"
    return None


def _whole(value: float) -> int | float:
    if value == int(value):
        return int(value)
    return value


def load_protocol_manifest(path: Path | None = None) -> dict[str, Any]:
    """Load question and EDT ids from a manifest file.

    The default file is the committed synthetic protocol. A real run must pass
    its own path; this loader does not rewrite those ids to the synthetic set.
    """
    manifest_path = path or MANIFEST_PATH
    raw = manifest_path.read_bytes()
    payload = json.loads(raw.decode("utf-8"))
    question_ids = payload.get("question_ids")
    edt_ids = payload.get("edt_ids")
    if (
        payload.get("schema_version") != 1
        or not isinstance(question_ids, list)
        or len(question_ids) != PROTOCOL_QUESTIONS
        or len(set(question_ids)) != PROTOCOL_QUESTIONS
        or not all(isinstance(question_id, str) and question_id for question_id in question_ids)
        or not isinstance(edt_ids, list)
        or len(edt_ids) != 3
        or len(set(edt_ids)) != 3
        or not all(isinstance(edt_id, str) and edt_id for edt_id in edt_ids)
        or bool(set(question_ids) & set(edt_ids))
    ):
        raise ValueError(f"pilot manifest is not the fixed protocol: {manifest_path}")
    return {
        "question_ids": list(question_ids),
        "edt_ids": list(edt_ids),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def classify_observation(observation: object) -> dict[str, Any]:
    """Classify a trace only when a control call was actually recorded.

    A successful ``rg`` fallback never clears an indexer miss. Without a
    control call the cause stays ``insufficient_data``; a missing agent call
    is recorded beside that cause and is not itself the cause.
    """
    if observation is None:
        return _observation("not_recorded", None, agent_called_indexer=None, control_called=None)
    if not isinstance(observation, dict):
        return _observation("insufficient_data", None, agent_called_indexer=None, control_called=None)

    required = ("indexer_called", "indexer_found", "agent_called_indexer", "agent_distorted")
    fallback = observation.get("rg_fallback_hit")
    fallback_hit = fallback if isinstance(fallback, bool) else None
    if any(key not in observation or not isinstance(observation[key], bool) for key in required):
        agent_called = observation.get("agent_called_indexer")
        control_called = observation.get("indexer_called")
        return _observation(
            "insufficient_data",
            fallback_hit,
            agent_called_indexer=agent_called if isinstance(agent_called, bool) else None,
            control_called=control_called if isinstance(control_called, bool) else None,
        )

    if not observation["indexer_called"]:
        label = "insufficient_data"
    elif not observation["indexer_found"]:
        label = "index_miss"
    elif not observation["agent_called_indexer"]:
        label = "agent_did_not_call"
    elif observation["agent_distorted"]:
        label = "agent_distorted"
    else:
        label = "no_fault"
    return _observation(
        label,
        fallback_hit,
        agent_called_indexer=observation["agent_called_indexer"],
        control_called=observation["indexer_called"],
    )


def _observation(
    label: str,
    fallback_hit: bool | None,
    *,
    agent_called_indexer: bool | None,
    control_called: bool | None,
) -> dict[str, Any]:
    return {
        "label": label,
        "rg_fallback_hit": fallback_hit,
        "fallback_clears_miss": False,
        "agent_called_indexer": agent_called_indexer,
        "control_called": control_called,
    }


def score_journal(journal: object, manifest_path: Path | None = None) -> dict[str, Any]:
    reasons: list[str] = []
    if not isinstance(journal, dict):
        return _report(reasons=["invalid_format"], source_format=None, synthetic=False, question_ids=[])

    synthetic_value = journal.get("synthetic")
    synthetic = synthetic_value is True
    run_id = journal.get("run_id")
    source_format = journal.get("source_format")
    if (
        journal.get("schema_version") != JOURNAL_SCHEMA_VERSION
        or source_format not in SOURCE_FORMATS
        or not isinstance(synthetic_value, bool)
        or not isinstance(run_id, str)
        or not run_id.strip()
    ):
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

    if source_format != "configurator":
        reasons.append("not_configurator")
    manifest = load_protocol_manifest(manifest_path)
    manifest_ids = manifest["question_ids"]
    if journal.get("manifest_sha256") != manifest["sha256"]:
        reasons.append("manifest_mismatch")
    manifest_set = set(manifest_ids)
    declared = [question_id for question_id in question_ids if isinstance(question_id, str)]
    declared_set = set(declared)
    manifest_missing = [question_id for question_id in manifest_ids if question_id not in declared_set]
    manifest_extra = [question_id for question_id in declared if question_id not in manifest_set]
    if manifest_missing or manifest_extra or len(declared) != len(manifest_ids) or len(declared) != len(declared_set):
        reasons.append("manifest_mismatch")
    parsed: dict[str, dict[str, dict[str, Any]]] = {mode: {} for mode in MODES}
    duplicates: dict[str, list[str]] = {mode: [] for mode in MODES}
    attributions: dict[str, dict[str, dict[str, Any]]] = {mode: {} for mode in MODES}
    extra_ids: list[str] = []

    for answer in answers:
        parsed_row = _parse_answer(answer, source_format, manifest_set, run_id, reasons, extra_ids)
        if parsed_row is None:
            continue
        mode = parsed_row["mode"]
        question_id = parsed_row["question_id"]
        if question_id in parsed[mode]:
            duplicates[mode].append(question_id)
            continue
        parsed[mode][question_id] = parsed_row
        attributions[mode][question_id] = parsed_row["attribution"]

    edt_assessment = _parse_edt_cases(
        journal.get("edt_cases") if "edt_cases" in journal else None,
        manifest["edt_ids"],
    )
    modes: dict[str, Any] = {}
    for mode in MODES:
        modes[mode] = _mode_stats(manifest_ids, parsed[mode], duplicates[mode], reasons)

    structural = {
        "invalid_format",
        "mixed_source_format",
        "question_count",
        "duplicate_declaration",
        "duplicate",
        "missing_question",
        "missing_mode",
        "missing_time",
        "unexpected_fix_time",
        "zero_row_time",
        "negative_time",
        "non_numeric_time",
        "time_out_of_range",
        "recovery_unmeasured",
        "undeclared_question",
        "manifest_mismatch",
        "workbench_time",
        "not_first_attempt",
        "incomparable_measurements",
        "not_configurator",
    }
    structurally_sound = not any(reason in reasons for reason in structural)
    rg_seconds = modes["rg"]["full_seconds"]
    workbench_seconds = modes["workbench"]["full_seconds"]
    savings: int | float | None = None
    if structurally_sound:
        if not isinstance(rg_seconds, (int, float)) or not isinstance(workbench_seconds, (int, float)) or rg_seconds <= 0:
            reasons.append("baseline_time")
        elif workbench_seconds <= 0:
            reasons.append("workbench_time")
        else:
            # Compare the raw ratio. Rounding 0.29996 to 30% must not pass.
            try:
                savings = (rg_seconds - workbench_seconds) / rg_seconds
            except OverflowError:
                reasons.append("time_out_of_range")
            if savings is not None and not math.isfinite(savings):
                reasons.append("time_out_of_range")
                savings = None
            if modes["workbench"]["correct"] < MIN_CORRECT:
                reasons.append("accuracy")
            if modes["workbench"]["critical"] != 0:
                reasons.append("critical")
            if savings is not None and savings < MIN_SAVINGS:
                reasons.append("time_savings")

    unique_reasons = list(dict.fromkeys(reasons))
    data_valid = not any(reason in INVALID_REASONS for reason in unique_reasons)
    threshold_met = data_valid and source_format == "configurator" and not unique_reasons
    return _report(
        reasons=unique_reasons,
        source_format=source_format if source_format in SOURCE_FORMATS else None,
        synthetic=synthetic,
        question_ids=declared,
        modes=modes,
        attributions=attributions,
        savings=savings,
        threshold_met=threshold_met,
        data_valid=data_valid,
        extra_ids=list(dict.fromkeys(extra_ids)),
        edt_cases=edt_assessment["cases"],
        edt_assessment=edt_assessment,
        manifest_ids=manifest_ids,
        manifest_sha256=manifest["sha256"],
        manifest_missing_ids=manifest_missing,
        manifest_extra_ids=manifest_extra,
        comparison_complete=data_valid,
    )


def _parse_answer(
    answer: object,
    source_format: object,
    declared: set[str],
    run_id: object,
    reasons: list[str],
    extra_ids: list[str],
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
    attempt = answer.get("attempt")
    if (
        isinstance(attempt, bool)
        or not isinstance(attempt, int)
        or attempt != 1
        or ("first_attempt" in answer and answer["first_attempt"] is not True)
        or ("retry_of" in answer and answer["retry_of"] is not None)
    ):
        reasons.append("not_first_attempt")
        return None
    if answer.get("run_id") != run_id or not isinstance(answer.get("run_id"), str):
        reasons.append("incomparable_measurements")
        return None
    if question_id not in declared:
        reasons.append("undeclared_question")
        extra_ids.append(question_id)
        return None
    correct = answer.get("correct")
    critical = answer.get("critical")
    if not isinstance(correct, bool) or not isinstance(critical, bool) or (correct and critical):
        reasons.append("invalid_format")
        return None
    times: dict[str, int | float | None] = {}
    for field in TIME_FIELDS:
        if field not in answer or answer[field] is None:
            problem = "missing_time"
        else:
            problem = _time_problem(answer[field])
        if problem:
            reasons.append(problem)
            if problem == "missing_time" and field == "fix_seconds" and not correct:
                reasons.append("recovery_unmeasured")
            times[field] = None
        else:
            times[field] = answer[field]
    if correct and times["fix_seconds"] not in (None, 0):
        reasons.append("unexpected_fix_time")
        times["fix_seconds"] = None
    # An individually unmeasured attempt must not be hidden by positive
    # totals from other questions or methods.
    if all(times[field] == 0 for field in TIME_FIELDS):
        reasons.append("zero_row_time")
        if mode == "rg":
            reasons.append("baseline_time")
        elif mode == "workbench":
            reasons.append("workbench_time")
        times["search_seconds"] = None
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


def _parse_edt_cases(raw: object, expected_ids: list[str]) -> dict[str, Any]:
    """Accept only the three expected EDT ids. Defects stay outside the threshold."""
    assessment: dict[str, Any] = {
        "cases": [],
        "verdict": "ABSENT",
        "defect": None,
        "duplicate_ids": [],
        "unique_ids": [],
        "submitted_ids": [],
        "expected_ids": expected_ids,
        "affects_configurator": False,
    }
    if raw is None:
        return assessment
    if not isinstance(raw, list):
        assessment["verdict"] = "INVALID_INPUT"
        assessment["defect"] = "invalid_edt"
        return assessment
    parsed: list[dict[str, Any]] = []
    submitted: list[str] = []
    duplicates: list[str] = []
    for case in raw:
        parsed_case = _parse_one_edt_case(case)
        if parsed_case is None:
            assessment["verdict"] = "INVALID_INPUT"
            assessment["defect"] = "invalid_edt"
            assessment["submitted_ids"] = submitted
            return assessment
        if parsed_case["id"] in submitted:
            duplicates.append(parsed_case["id"])
        submitted.append(parsed_case["id"])
        parsed.append(parsed_case)
    unique_ids = list(dict.fromkeys(submitted))
    assessment["submitted_ids"] = submitted
    assessment["unique_ids"] = unique_ids
    assessment["duplicate_ids"] = list(dict.fromkeys(duplicates))
    if (
        duplicates
        or len(raw) != len(expected_ids)
        or len(unique_ids) != len(expected_ids)
        or set(unique_ids) != set(expected_ids)
    ):
        assessment["verdict"] = "INVALID_INPUT"
        assessment["defect"] = "duplicate_id" if duplicates else "unexpected_ids"
        return assessment
    assessment["cases"] = parsed
    assessment["verdict"] = "OK"
    return assessment


def _parse_one_edt_case(case: object) -> dict[str, Any] | None:
    if not isinstance(case, dict):
        return None
    case_id = case.get("id")
    attempt = case.get("attempt")
    correct = case.get("correct")
    critical = case.get("critical")
    if (
        not isinstance(case_id, str)
        or not case_id
        or isinstance(attempt, bool)
        or not isinstance(attempt, int)
        or attempt != 1
        or not isinstance(correct, bool)
        or not isinstance(critical, bool)
        or (correct and critical)
    ):
        return None
    values: list[int | float] = []
    for field in TIME_FIELDS:
        value = case.get(field, None)
        if field not in case or value is None or _time_problem(value):
            return None
        values.append(value)
    if correct and values[2] != 0:
        return None
    if all(value == 0 for value in values):
        return None
    try:
        full_seconds = _whole(sum(values))
        if _time_problem(full_seconds):
            return None
    except OverflowError:
        return None
    return {
        "id": case_id,
        "correct": correct,
        "critical": critical,
        "full_seconds": full_seconds,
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
        try:
            full_seconds = _whole(sum(row["times"][field] for row in rows.values() for field in TIME_FIELDS))
            if _time_problem(full_seconds):
                raise OverflowError("aggregate time out of range")
        except OverflowError:
            reasons.append("time_out_of_range")
            complete = False
            full_seconds = None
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
    data_valid: bool = False,
    extra_ids: list[str] | None = None,
    edt_cases: list[dict[str, Any]] | None = None,
    edt_assessment: dict[str, Any] | None = None,
    manifest_ids: list[str] | None = None,
    manifest_sha256: str | None = None,
    manifest_missing_ids: list[str] | None = None,
    manifest_extra_ids: list[str] | None = None,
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
    # This scorer only performs arithmetic. It never verifies a real 1C run,
    # so even a numerically valid journal cannot be counted as accepted here.
    configurator_threshold = False
    if threshold_met:
        verdict = "PASS"
    elif data_valid:
        verdict = "FAIL"
    else:
        verdict = "INVALID_INPUT"
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "report_kind": "pilot-journal-summary",
        "synthetic": synthetic,
        "real_1c_run_verified": False,
        "real_1c_benchmark": "NOT_RUN",
        "claims_real_1c_run": False,
        "data_valid": data_valid,
        "source_format": source_format,
        "question_ids": question_ids,
        "question_count": len(question_ids),
        "extra_ids": extra_ids or [],
        "manifest_ids": manifest_ids or [],
        "manifest_sha256": manifest_sha256,
        "manifest_missing_ids": manifest_missing_ids or [],
        "manifest_extra_ids": manifest_extra_ids or [],
        "modes": mode_report,
        "attributions": attributions or {mode: {} for mode in MODES},
        "edt_cases": edt_cases or [],
        "edt_assessment": edt_assessment
        or {
            "cases": [],
            "verdict": "ABSENT",
            "defect": None,
            "duplicate_ids": [],
            "unique_ids": [],
            "submitted_ids": [],
            "expected_ids": [],
            "affects_configurator": False,
        },
        "edt_included_in_threshold": False,
        "workbench_vs_rg": {
            "correct": None if modes is None else modes["workbench"]["correct"],
            "critical": None if modes is None else modes["workbench"]["critical"],
            "full_seconds_workbench": None if modes is None else modes["workbench"]["full_seconds"],
            "full_seconds_rg": None if modes is None else modes["rg"]["full_seconds"],
            "time_savings_ratio": savings,
        },
        "comparison_complete": comparison_complete,
        "threshold_met": threshold_met,
        "threshold_scope": "numeric_formula_only" if threshold_met else None,
        "counts_as_configurator_threshold": configurator_threshold,
        "counts_as_edt_threshold": False,
        "verdict": verdict,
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
        "Реальный бенчмарк на 1С: NOT_RUN",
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
    if report["extra_ids"]:
        notes.append(f"Лишние ID: {', '.join(report['extra_ids'])}.")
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
                else (
                    "Порог Конфигуратора: не зачтён; числовые условия выполнены, но подтверждённого реального прогона нет."
                    if report["threshold_met"]
                    else "Порог Конфигуратора: не зачтён."
                )
            ),
            "EDT не входит в порог 20 вопросов.",
            f"Вердикт журнала: **{report['verdict']}**.",
            (
                "Данные валидны, порог не пройден."
                if report["verdict"] == "FAIL"
                else (
                    "Данные: INVALID_INPUT. Это не результат порога FAIL."
                    if report["verdict"] == "INVALID_INPUT"
                    else "Данные валидны."
                )
            ),
        ]
    )
    if notes:
        lines.append("")
        lines.extend(notes)
    if report["gate_reasons"]:
        translated = ", ".join(REASON_TEXT[reason] for reason in report["gate_reasons"])
        lines.append(f"Почему не зелёный: {translated}.")
    lines.extend(["", "## EDT", "", "Три отдельных EDT-кейса не входят в порог 20 вопросов."])
    assessment = report["edt_assessment"]
    if assessment["verdict"] == "INVALID_INPUT":
        lines.append("EDT: INVALID_INPUT. Дефект EDT не меняет оценку Конфигуратора.")
        if assessment["duplicate_ids"]:
            lines.append(f"Повтор ID не засчитан трижды: {', '.join(assessment['duplicate_ids'])}.")
    elif report["edt_cases"]:
        lines.extend(
            [
                "",
                "| Кейс | Верный | Критическая | Полное время, с |",
                "| --- | --- | --- | ---: |",
            ]
        )
        for case in report["edt_cases"]:
            lines.append(f"| {case['id']} | {case['correct']} | {case['critical']} | {case['full_seconds']} |")
    else:
        lines.append("Отдельные EDT-кейсы не переданы.")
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
            fact = ""
            if (
                label == "insufficient_data"
                and item.get("control_called") is False
                and item.get("agent_called_indexer") is False
            ):
                fact = "; факт отсутствия вызова записан отдельно и причиной не считается"
            lines.append(f"- {mode} {question_id}: {ATTRIBUTION_TEXT[label]}{fallback}{fact}.")
    if not recorded:
        lines.append("Без трассы: причина неизвестна. Причину пропуска не выдумываем.")
        return lines
    if any(item["label"] == "not_recorded" for mode in MODES for item in report["attributions"][mode].values()):
        lines.append("Без трассы: причина неизвестна.")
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
            and honest_report["threshold_met"] is True
            and honest_report["counts_as_configurator_threshold"] is False
            and honest_report["real_1c_run_verified"] is False,
        ),
        ("one_critical", critical_report["verdict"] == "FAIL" and "critical" in critical_report["gate_reasons"]),
        (
            "duplicate",
            duplicate_report["verdict"] == "INVALID_INPUT"
            and duplicate_report["workbench_vs_rg"]["time_savings_ratio"] is None,
        ),
        (
            "skipped_question",
            skipped_report["verdict"] == "INVALID_INPUT" and skipped_report["workbench_vs_rg"]["time_savings_ratio"] is None,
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


def _utf8_stdio() -> None:
    """Windows CI pipes use cp1252 unless the process asks for UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Score a 20-question pilot journal. Does not run 1C.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--journal", type=Path, help="Path to one journal JSON file.")
    source.add_argument("--self-check", action="store_true", help="Run the synthetic journal checks.")
    parser.add_argument("--json", action="store_true", help="Print JSON instead of Markdown.")
    parser.add_argument(
        "--manifest",
        type=Path,
        help="Protocol manifest. Omit only for the committed synthetic manifest.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    _utf8_stdio()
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
    report = score_journal(journal, manifest_path=args.manifest)
    if args.json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(render_markdown(report))
    return 0 if report["verdict"] == "PASS" else 2 if report["verdict"] == "INVALID_INPUT" else 1


if __name__ == "__main__":
    raise SystemExit(main())
