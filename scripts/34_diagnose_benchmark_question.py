# SPDX-FileCopyrightText: 2026 1C AI Workbench contributors
#
# SPDX-License-Identifier: MIT

"""Диагностика одного вопроса бенчмарка по сохранённым данным.

Команда читает эталон, контрольный вызов, трассу агента или её отсутствие,
исходный вердикт оператора и отметку о fallback. Журнал, correct, времена и
вердикт агрегатора не меняет. Живой MCP, модель и сеть не вызывает.
Совпадение пути, диапазона, владельца и точного текста цитаты проверяется
внутри одной находки. Противоречивый владелец не угадывается: нужна карта
или ручная сверка. Повтор после первого вызова с другими аргументами не
засчитывается как первая попытка. Совпадение цитаты не считается проверкой
бизнес-условия.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

SCHEMA = "1c-benchmark-question-diagnosis"
SCHEMA_VERSION = 1
ROOT = Path(__file__).resolve().parents[1]
REPLAY_BUNDLE = ROOT / "tests" / "fixtures" / "benchmark-diagnosis" / "published-replay.json"
REPLAY_EXPECTED = ROOT / "tests" / "fixtures" / "benchmark-diagnosis" / "published-replay.expected.json"

REASON_CONTROL_NOT_RUN = "контроль не выполнен"
REASON_TIMEOUT = "таймаут"
REASON_TRUNCATED = "обрезанный ответ"
REASON_TRANSPORT = "ошибка транспорта"
REASON_ARGUMENTS = "отличающиеся аргументы"
REASON_INCOMPLETE = "неполный ответ"
REASON_INDEX_MISS = "полный адресный ответ без эталона"
REASON_AGENT_SKIPPED = "агент не вызвал нужный инструмент"
REASON_AGENT_FILTER = "агент вызвал с другим путём или фильтром"
REASON_RETRY = "повторная попытка вместо первой"
REASON_ANSWER_WRONG = "инструмент вернул доказательство, но исходный ответ неверный"
REASON_RG_SAVED = "rg спас ответ после промаха"
REASON_FALSE_MATCH = "ложное совпадение"
REASON_QUOTE = "неверная цитата"
REASON_UNDETERMINED = "причина не установлена"
REASON_EVIDENCE_KEPT = "доказательство дошло до ответа"

_COMPACT_LINE = re.compile(r"^(\d+): (.*)$")
_INDEXER_DEFECT_REASONS = {REASON_INDEX_MISS}

NEXT_ACTION = {
    REASON_CONTROL_NOT_RUN: "Снять контрольный вызов без модели и сохранить первый tools/list и ответ инструмента.",
    REASON_TIMEOUT: "Повторить тот же контрольный вызов; таймаут не записывать в дефект индексатора.",
    REASON_TRUNCATED: "Повторить вызов с большим limit; обрезанный ответ не считать промахом индекса.",
    REASON_TRANSPORT: "Восстановить stdio-сессию и повторить вызов; ошибку транспорта не относить к индексу.",
    REASON_ARGUMENTS: "Сверить аргументы с эталонным вызовом; отличающийся путь или фильтр не считать дефектом индекса.",
    REASON_INCOMPLETE: "Сохранить полный ответ инструмента; неполный ответ не записывать в дефект индексатора.",
    REASON_INDEX_MISS: "Проверить индекс на эталонном пути и диапазоне; полный адресный ответ эталон не вернул.",
    REASON_AGENT_SKIPPED: "В трассе вызвать тот же инструмент, что нашёл эталон на контроле.",
    REASON_AGENT_FILTER: "Повторить вызов агента с эталонным путём и фильтром.",
    REASON_RETRY: "Засчитывать только первую попытку; повторный успех не отменяет первую ошибку.",
    REASON_ANSWER_WRONG: "Разобрать исходный ответ оператора: доказательство в выдаче было, correct не менять.",
    REASON_RG_SAVED: "Оставить исходный correct как есть; отдельно зафиксировать, что rg закрыл промах.",
    REASON_FALSE_MATCH: "Сверять путь, диапазон и владельца в одной находке, а не поиском строк по всему JSON.",
    REASON_QUOTE: "Сверить точный текст цитаты и диапазон строк в одной находке; путь, диапазон и владелец без цитаты не засчитываются.",
    REASON_UNDETERMINED: "Дописать недостающие поля из списка missing и повторить диагностику.",
    REASON_EVIDENCE_KEPT: "Исходный вердикт оставить без изменений; доказательство в сохранённых данных есть.",
}


class DiagnosisError(ValueError):
    """Вход диагностики не является читаемым JSON-объектом."""


def diagnose(bundle: object) -> dict[str, Any]:
    """Вернуть диагноз одного вопроса. Входной объект не изменяется."""

    if not isinstance(bundle, dict):
        return _undetermined(None, ["вход должен быть JSON-объектом"], None, None)

    etalon = bundle.get("etalon")
    control = bundle.get("control")
    trace = bundle.get("trace") if "trace" in bundle else None
    verdict = bundle.get("verdict")
    fallback = bundle.get("fallback")
    module_map = bundle.get("module_map")
    preserved = _preserve_verdict(verdict)
    question_id = _question_id(etalon, verdict)

    missing = _missing_inputs(etalon, verdict, fallback)
    if missing:
        return _result(question_id, REASON_UNDETERMINED, None, "Недостаточно входных данных.", missing, preserved, False)

    assert isinstance(etalon, dict)
    assert isinstance(verdict, dict)
    assert isinstance(fallback, dict)

    etalon_problem = _etalon_problem(etalon)
    if etalon_problem:
        return _result(question_id, REASON_UNDETERMINED, None, etalon_problem, [etalon_problem], preserved, False)

    if _control_not_run(control):
        return _result(
            question_id,
            REASON_CONTROL_NOT_RUN,
            "control",
            "Контрольный вызов без модели не сохранён, поэтому промах индекса или агента не устанавливается.",
            ["сохранённый контрольный вызов"],
            preserved,
            False,
        )

    if not isinstance(control, dict):
        return _result(
            question_id,
            REASON_UNDETERMINED,
            "control",
            "Контрольный вызов записан в неизвестном виде.",
            ["объект контрольного вызова"],
            preserved,
            False,
        )

    control_issue = _call_issue(control, "control")
    if control_issue is not None:
        reason, explanation, missing_fields = control_issue
        return _result(question_id, reason, "control", explanation, missing_fields, preserved, False)

    needed_tool = str(etalon["needed_tool"])
    expected_arguments = etalon.get("needed_arguments")
    if control.get("tool") != needed_tool or not _arguments_match(control.get("arguments"), expected_arguments):
        return _result(
            question_id,
            REASON_ARGUMENTS,
            "control",
            "Контрольный вызов сделан другим инструментом или с другим путём либо фильтром. Это не дефект индексатора.",
            [],
            preserved,
            False,
        )

    parsed = _parse_tool_payload(control)
    if parsed["status"] != "ok":
        return _result(
            question_id,
            parsed["reason"],
            "control",
            parsed["explanation"],
            parsed["missing"],
            preserved,
            False,
        )

    control_match = _match_etalon(etalon, parsed["findings"], module_map)
    if control_match["owner_gap"]:
        return _result(
            question_id,
            REASON_UNDETERMINED,
            "control",
            "Путь и диапазон эталона есть в одной находке, но владелец не подтверждён: данных нет или источники противоречат друг другу.",
            ["карта владельца или ручная сверка"],
            preserved,
            False,
        )
    if control_match["quote_mismatch"]:
        return _result(
            question_id,
            REASON_QUOTE,
            "control",
            "В ответе есть запись с эталонными путём, диапазоном и владельцем, но текст цитаты не совпал.",
            [],
            preserved,
            False,
        )
    if control_match["false_match"]:
        return _result(
            question_id,
            REASON_FALSE_MATCH,
            "control",
            control_match["false_explanation"],
            [],
            preserved,
            False,
        )

    control_found = control_match["matched"]
    fallback_saved = fallback.get("used") is True and fallback.get("rg_hit") is True
    original_correct = verdict.get("correct")

    if not control_found:
        if fallback_saved and original_correct is True:
            return _result(
                question_id,
                REASON_RG_SAVED,
                "fallback",
                "Контроль вернул полный адресный ответ без эталона, после этого rg спас ответ. Исходный correct не меняется.",
                [],
                preserved,
                False,
            )
        if fallback_saved and original_correct is not True:
            return _result(
                question_id,
                REASON_UNDETERMINED,
                "fallback",
                "Отметка fallback и исходный correct противоречат друг другу.",
                ["согласованные correct и отметка fallback"],
                preserved,
                False,
            )
        if original_correct is True and not fallback_saved:
            return _result(
                question_id,
                REASON_UNDETERMINED,
                "control",
                "Контроль не нашёл эталон, а исходный correct истинный без отметки, что rg спас ответ.",
                ["отметка fallback или объяснение верного ответа"],
                preserved,
                False,
            )
        return _result(
            question_id,
            REASON_INDEX_MISS,
            "control",
            "Контроль выполнен с эталонными аргументами и вернул полный ответ, но эталон в одной находке не найден.",
            [],
            preserved,
            True,
        )

    if trace is None:
        return _result(
            question_id,
            REASON_UNDETERMINED,
            "control",
            "Контроль нашёл эталон, но трасса агента не передана. Пропуск вызова не угадывается.",
            ["трасса попытки агента или явное отсутствие шагов"],
            preserved,
            False,
        )
    if not isinstance(trace, dict) or not isinstance(trace.get("steps"), list):
        return _result(
            question_id,
            REASON_UNDETERMINED,
            "trace",
            "Трасса агента записана в неизвестном виде.",
            ["трасса со списком steps"],
            preserved,
            False,
        )

    steps = [step for step in trace["steps"] if isinstance(step, dict)]
    needed_steps = [step for step in steps if step.get("tool") == needed_tool]
    if not needed_steps:
        step_ref = _step_ref(steps[-1]) if steps else "trace"
        return _result(
            question_id,
            REASON_AGENT_SKIPPED,
            step_ref,
            "Контроль нашёл эталон, но агент не вызвал нужный инструмент.",
            [],
            preserved,
            False,
        )

    first_needed = needed_steps[0]
    if not _arguments_match(first_needed.get("arguments"), expected_arguments):
        step_ref = _step_ref(first_needed)
        if len(needed_steps) > 1:
            return _result(
                question_id,
                REASON_RETRY,
                step_ref,
                "Первый вызов нужного инструмента был с другими аргументами; последующий вызов не засчитывается как первая попытка.",
                [],
                preserved,
                False,
            )
        return _result(
            question_id,
            REASON_AGENT_FILTER,
            step_ref,
            "Агент вызвал нужный инструмент с другим путём или фильтром.",
            [],
            preserved,
            False,
        )

    agent_step = first_needed
    step_ref = _step_ref(agent_step)
    agent_issue = _call_issue(agent_step, step_ref)
    if agent_issue is not None:
        reason, explanation, missing_fields = agent_issue
        return _result(question_id, reason, step_ref, explanation, missing_fields, preserved, False)

    agent_parsed = _parse_tool_payload(agent_step)
    if agent_parsed["status"] != "ok":
        return _result(
            question_id,
            agent_parsed["reason"],
            step_ref,
            agent_parsed["explanation"],
            agent_parsed["missing"],
            preserved,
            False,
        )

    agent_match = _match_etalon(etalon, agent_parsed["findings"], module_map)
    if agent_match["owner_gap"]:
        return _result(
            question_id,
            REASON_UNDETERMINED,
            step_ref,
            "Ответ агента содержит путь и диапазон, но владелец не подтверждён: данных нет или источники противоречат друг другу.",
            ["карта владельца или ручная сверка"],
            preserved,
            False,
        )
    if agent_match["quote_mismatch"]:
        return _result(
            question_id,
            REASON_QUOTE,
            step_ref,
            "В ответе агента есть запись с эталонными путём, диапазоном и владельцем, но текст цитаты не совпал.",
            [],
            preserved,
            False,
        )
    if agent_match["false_match"]:
        return _result(
            question_id,
            REASON_FALSE_MATCH,
            step_ref,
            agent_match["false_explanation"],
            [],
            preserved,
            False,
        )
    if not agent_match["matched"]:
        if fallback_saved and original_correct is True:
            return _result(
                question_id,
                REASON_RG_SAVED,
                "fallback",
                "Инструмент агента не вернул эталон в одной находке, после этого rg спас ответ. Исходный correct не меняется.",
                [],
                preserved,
                False,
            )
        return _result(
            question_id,
            REASON_UNDETERMINED,
            step_ref,
            "Контроль нашёл эталон, агент вызвал тот же инструмент, но в ответе агента эталона нет.",
            ["полный ответ агента или повторный контрольный вызов"],
            preserved,
            False,
        )

    if original_correct is False:
        return _result(
            question_id,
            REASON_ANSWER_WRONG,
            step_ref,
            "Инструмент вернул эталон как одну находку, но исходный ответ оператора отмечен неверным. Correct не пересчитывается.",
            [],
            preserved,
            False,
        )
    if original_correct is True:
        return _result(
            question_id,
            REASON_EVIDENCE_KEPT,
            step_ref,
            "Эталон найден в одной находке контроля и агента. Исходный вердикт не меняется.",
            [],
            preserved,
            False,
        )
    return _result(
        question_id,
        REASON_UNDETERMINED,
        step_ref,
        "Исходный correct не является логическим значением.",
        ["исходный вердикт оператора correct"],
        preserved,
        False,
    )


def replay_published() -> tuple[dict[str, Any], dict[str, Any]]:
    """Прочитать опубликованный replay и ожидаемый диагноз из checkout."""

    bundle = _read_json(REPLAY_BUNDLE)
    expected = _read_json(REPLAY_EXPECTED)
    return diagnose(bundle), expected


def diagnosis_matches_expected(actual: dict[str, Any], expected: dict[str, Any]) -> bool:
    keys = ("reason", "trace_step", "question_id", "indexer_defect")
    return all(actual.get(key) == expected.get(key) for key in keys)


def _missing_inputs(etalon: object, verdict: object, fallback: object) -> list[str]:
    missing: list[str] = []
    if not isinstance(etalon, dict):
        missing.append("эталон одного вопроса")
    if not isinstance(verdict, dict):
        missing.append("исходный вердикт оператора")
    elif not isinstance(verdict.get("correct"), bool):
        missing.append("исходный correct оператора")
    if not isinstance(fallback, dict):
        missing.append("отметка оператора о fallback")
    elif not isinstance(fallback.get("used"), bool) or not isinstance(fallback.get("rg_hit"), bool):
        missing.append("used и rg_hit в отметке fallback")
    if isinstance(etalon, dict) and isinstance(verdict, dict):
        etalon_id = etalon.get("question_id")
        verdict_id = verdict.get("question_id")
        if (
            not isinstance(etalon_id, str)
            or not etalon_id
            or not isinstance(verdict_id, str)
            or not verdict_id
            or etalon_id != verdict_id
        ):
            missing.append("согласованный question_id эталона и вердикта")
    return missing


def _etalon_problem(etalon: dict[str, Any]) -> str | None:
    required = ("question_id", "owner", "path", "line_start", "line_end", "quote", "needed_tool", "needed_arguments")
    for key in required:
        if key not in etalon:
            return f"в эталоне нет поля {key}"
    if not isinstance(etalon.get("question_id"), str) or not etalon["question_id"]:
        return "question_id эталона пуст"
    if etalon.get("owner") not in {"база", "расширение"}:
        return "владелец эталона должен быть «база» или «расширение»"
    if not isinstance(etalon.get("path"), str) or not etalon["path"]:
        return "путь эталона пуст"
    start, end = etalon.get("line_start"), etalon.get("line_end")
    if not isinstance(start, int) or not isinstance(end, int) or isinstance(start, bool) or isinstance(end, bool):
        return "диапазон строк эталона должен быть целым"
    if start < 1 or end < start:
        return "диапазон строк эталона недопустим"
    quote = etalon.get("quote")
    if not isinstance(quote, str) or not quote.strip():
        return "цитата эталона пуста"
    if len(quote.splitlines()) != end - start + 1:
        return "число строк цитаты эталона не совпадает с диапазоном"
    if not isinstance(etalon.get("needed_tool"), str) or not etalon["needed_tool"]:
        return "в эталоне не указан нужный инструмент"
    if not isinstance(etalon.get("needed_arguments"), dict):
        return "needed_arguments эталона должны быть объектом"
    return None


def _control_not_run(control: object) -> bool:
    return control is None or (isinstance(control, dict) and control.get("status") == "NOT_RUN")


def _call_issue(call: dict[str, Any], step: str) -> tuple[str, str, list[str]] | None:
    error = call.get("error")
    if isinstance(error, dict):
        kind = error.get("kind")
        if kind == "timeout":
            return REASON_TIMEOUT, f"{step}: ответ не получен за отведённое время. Это не дефект индексатора.", []
        if kind == "transport":
            return REASON_TRANSPORT, f"{step}: ошибка транспорта. Это не дефект индексатора.", []
        return REASON_INCOMPLETE, f"{step}: вызов завершился ошибкой без полного ответа.", ["полный ответ инструмента"]
    if call.get("status") == "TIMEOUT":
        return REASON_TIMEOUT, f"{step}: зафиксирован таймаут. Это не дефект индексатора.", []
    response = call.get("response")
    if response is None:
        return REASON_INCOMPLETE, f"{step}: нет сохранённого ответа.", ["полный ответ инструмента"]
    if not isinstance(response, dict):
        return REASON_INCOMPLETE, f"{step}: ответ не является JSON-объектом.", ["полный ответ инструмента"]
    if "error" in response and "result" not in response:
        return REASON_TRANSPORT, f"{step}: JSON-RPC вернул error. Это не дефект индексатора.", []
    result = response.get("result")
    if isinstance(result, dict) and result.get("isError") is True:
        return REASON_TRANSPORT, f"{step}: инструмент вернул isError. Это не дефект индексатора.", []
    return None


def _parse_tool_payload(call: dict[str, Any]) -> dict[str, Any]:
    response = call.get("response")
    payload = _unwrap_payload(response)
    if payload is None:
        return {
            "status": "bad",
            "reason": REASON_INCOMPLETE,
            "explanation": "Не удалось разобрать сохранённый ответ инструмента.",
            "missing": ["полный ответ инструмента"],
            "findings": [],
        }
    if payload.get("truncated") is True:
        return {
            "status": "bad",
            "reason": REASON_TRUNCATED,
            "explanation": "Ответ инструмента обрезан. Обрезка не записывается в дефект индексатора.",
            "missing": [],
            "findings": [],
        }
    if "files" in payload and payload.get("truncated") is not False:
        return {
            "status": "bad",
            "reason": REASON_INCOMPLETE,
            "explanation": "Полнота ответа инструмента не подтверждена: нет явного truncated=false.",
            "missing": ["явный признак полноты truncated=false"],
            "findings": [],
        }
    findings = _extract_findings(payload, call.get("tool"))
    if findings is None:
        return {
            "status": "bad",
            "reason": REASON_INCOMPLETE,
            "explanation": "В ответе нет разбираемых находок с путём и строками.",
            "missing": ["находки с путём и диапазоном строк"],
            "findings": [],
        }
    return {"status": "ok", "findings": findings, "reason": None, "explanation": "", "missing": []}


def _unwrap_payload(response: object) -> dict[str, Any] | None:
    if not isinstance(response, dict):
        return None
    if "files" in response or ("path" in response and "content" in response):
        result = response.get("result", response)
        return result if isinstance(result, dict) else None
    result = response.get("result", response)
    if not isinstance(result, dict):
        return None
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        inner = structured.get("result", structured)
        return inner if isinstance(inner, dict) else None
    content = result.get("content")
    if isinstance(content, list) and content and isinstance(content[0], dict) and isinstance(content[0].get("text"), str):
        try:
            parsed = json.loads(content[0]["text"])
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, dict):
            inner = parsed.get("result", parsed)
            return inner if isinstance(inner, dict) else None
    inner = result.get("result", result)
    return inner if isinstance(inner, dict) else None


def _extract_findings(payload: dict[str, Any], tool: object) -> list[dict[str, Any]] | None:
    if isinstance(payload.get("files"), dict):
        findings: list[dict[str, Any]] = []
        for index, (path, rows) in enumerate(payload["files"].items()):
            if not isinstance(path, str) or not isinstance(rows, list):
                return None
            lines: dict[int, str] = {}
            for row in rows:
                parsed = _parse_compact_line(row)
                if parsed is None:
                    return None
                lines[parsed[0]] = parsed[1]
            findings.append({"index": index, "path": _slash(path), "lines": lines, "owner": None})
        return findings
    if tool == "read_file" or ("path" in payload and "content" in payload):
        path = payload.get("path")
        start = payload.get("line_start", 1)
        content = payload.get("content")
        if not isinstance(path, str) or not isinstance(content, str) or not isinstance(start, int):
            return None
        lines = {}
        for offset, text in enumerate(content.splitlines()):
            lines[start + offset] = text
        finding = {"index": 0, "path": _slash(path), "lines": lines}
        if "owner" in payload:
            finding["owner"] = payload["owner"]
        return [finding]
    return None


def _parse_compact_line(row: object) -> tuple[int, str] | None:
    if not isinstance(row, str):
        return None
    match = _COMPACT_LINE.match(row)
    if not match:
        return None
    return int(match.group(1)), match.group(2)


def _match_etalon(etalon: dict[str, Any], findings: list[dict[str, Any]], module_map: object) -> dict[str, Any]:
    gold_path = _slash(str(etalon["path"]))
    gold_owner = str(etalon["owner"])
    start = int(etalon["line_start"])
    end = int(etalon["line_end"])
    needed_lines = set(range(start, end + 1))
    quote_lines = etalon["quote"].splitlines()
    quote_by_line = dict(zip(range(start, end + 1), quote_lines, strict=True))
    owner_gap = False
    matched = False
    quote_hits: list[dict[str, Any]] = []
    path_hits: list[dict[str, Any]] = []
    line_hits: list[dict[str, Any]] = []
    other_owner_hits: list[dict[str, Any]] = []

    for finding in findings:
        finding_lines = set(finding["lines"])
        has_range = needed_lines <= finding_lines
        same_path = finding["path"] == gold_path
        owner, owner_source = _resolve_owner(finding, module_map)
        quote_ok = has_range and all(
            _line_text(finding["lines"].get(line_number)) == _line_text(text) for line_number, text in quote_by_line.items()
        )
        if same_path:
            path_hits.append(finding)
        if has_range:
            line_hits.append(finding)
        if same_path and has_range:
            if not quote_ok:
                quote_hits.append(finding)
            if owner is None:
                if quote_ok:
                    owner_gap = True
            elif owner == gold_owner:
                if quote_ok:
                    matched = True
            else:
                other_owner_hits.append(finding)
        elif has_range and ((owner is not None and owner != gold_owner) or finding["path"] != gold_path):
            other_owner_hits.append(finding)
        finding["resolved_owner"] = owner
        finding["owner_source"] = owner_source

    false_match = False
    explanation = ""
    quote_mismatch = not matched and not owner_gap and bool(quote_hits)
    if not matched and not owner_gap and not quote_mismatch:
        split = (
            bool(path_hits)
            and any(needed_lines <= set(item["lines"]) for item in line_hits)
            and not any(needed_lines <= set(item["lines"]) for item in path_hits)
        )
        if split:
            false_match = True
            explanation = "Путь эталона взят из одной записи, а диапазон строк — из другой. Это не одна находка."
        elif other_owner_hits:
            false_match = True
            explanation = (
                "Тот же диапазон или код найден у другого владельца либо на другом пути. Эталон этим не подтверждён."
            )
        elif (
            path_hits
            and line_hits
            and not any(item["path"] == gold_path and needed_lines <= set(item["lines"]) for item in findings)
        ):
            false_match = True
            explanation = "Путь и строки встречаются в разных записях ответа. Совпадение по всему JSON не принимается."

    return {
        "matched": matched,
        "owner_gap": owner_gap and not matched,
        "quote_mismatch": quote_mismatch,
        "false_match": false_match,
        "false_explanation": explanation,
    }


def _resolve_owner(finding: dict[str, Any], module_map: object) -> tuple[str | None, str]:
    explicit = finding.get("owner")
    explicit_ok = isinstance(explicit, str) and explicit in {"база", "расширение"}
    explicit_non_null = "owner" in finding and explicit is not None
    if explicit_non_null and not explicit_ok:
        return None, "conflict"
    mapped, map_source = _map_owner_result(finding["path"], module_map)
    if map_source == "ambiguous":
        return None, "conflict"
    if explicit_ok and mapped is not None and explicit != mapped:
        return None, "conflict"
    if explicit_ok:
        return explicit, "mcp"
    if mapped is not None:
        return mapped, map_source
    return None, "unknown"


def _map_owner_result(path: str, module_map: object) -> tuple[str | None, str]:
    rows = _module_rows(module_map)
    owners: list[str] = []
    conflict = False
    for row in rows:
        code_path = row.get("code_path") or row.get("path")
        if not isinstance(code_path, str) or _slash(code_path) != path:
            continue
        candidates: set[str] = set()
        if "owner" in row:
            owner = row.get("owner")
            if isinstance(owner, str) and owner in {"база", "расширение"}:
                candidates.add(owner)
            elif owner is not None:
                conflict = True
        if "extension_name" in row:
            extension = row.get("extension_name")
            if extension in {"", None}:
                candidates.add("база")
            elif isinstance(extension, str) and extension:
                candidates.add("расширение")
            else:
                conflict = True
        if len(candidates) > 1:
            conflict = True
        elif len(candidates) == 1:
            owners.append(next(iter(candidates)))
    unique = list(dict.fromkeys(owners))
    if conflict or len(unique) > 1:
        return None, "ambiguous"
    if len(unique) == 1:
        return unique[0], "map"
    return None, "missing"


def _map_owner(path: str, module_map: object) -> str | None:
    return _map_owner_result(path, module_map)[0]


def _module_rows(module_map: object) -> list[dict[str, Any]]:
    if isinstance(module_map, list):
        return [row for row in module_map if isinstance(row, dict)]
    if isinstance(module_map, dict):
        modules = module_map.get("modules")
        if isinstance(modules, list):
            return [row for row in modules if isinstance(row, dict)]
    return []


def _arguments_match(actual: object, expected: object) -> bool:
    if not isinstance(actual, dict) or not isinstance(expected, dict):
        return False
    return actual == expected


def _preserve_verdict(verdict: object) -> dict[str, Any] | None:
    if not isinstance(verdict, dict):
        return None
    preserved: dict[str, Any] = {}
    for key in (
        "question_id",
        "correct",
        "critical",
        "search_seconds",
        "review_seconds",
        "fix_seconds",
        "aggregator_verdict",
    ):
        if key in verdict:
            preserved[key] = verdict[key]
    return preserved


def _question_id(etalon: object, verdict: object) -> str | None:
    if isinstance(etalon, dict) and isinstance(etalon.get("question_id"), str):
        return etalon["question_id"]
    if isinstance(verdict, dict) and isinstance(verdict.get("question_id"), str):
        return verdict["question_id"]
    return None


def _step_ref(step: dict[str, Any]) -> str:
    step_id = step.get("id")
    if isinstance(step_id, str) and step_id:
        return step_id
    return "trace.steps"


def _slash(path: str) -> str:
    return path.replace("\\", "/")


def _line_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _undetermined(
    question_id: str | None, missing: list[str], step: str | None, preserved: dict[str, Any] | None
) -> dict[str, Any]:
    return _result(question_id, REASON_UNDETERMINED, step, "Причина не установлена.", missing, preserved, False)


def _result(
    question_id: str | None,
    reason: str,
    trace_step: str | None,
    explanation: str,
    missing: list[str],
    preserved: dict[str, Any] | None,
    indexer_defect: bool,
) -> dict[str, Any]:
    if reason not in _INDEXER_DEFECT_REASONS:
        indexer_defect = False
    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "question_id": question_id,
        "reason": reason,
        "trace_step": trace_step,
        "explanation": explanation,
        "next_action": NEXT_ACTION[reason],
        "missing": missing,
        "indexer_defect": indexer_defect,
        "preserved_verdict": preserved,
        "real_20_question_benchmark": "NOT_RUN",
    }


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise DiagnosisError(f"{path} должен быть JSON-объектом.")
    return payload


def _create_new_file(destination: Path, data: bytes) -> None:
    parent = destination.parent
    if parent.parts and not parent.exists():
        parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    descriptor = os.open(os.fspath(destination), flags, 0o600)
    try:
        view = memoryview(data)
        while view:
            written = os.write(descriptor, view)
            if written == 0:
                raise OSError(f"Запись в {destination} не продвинулась")
            view = view[written:]
    except Exception:
        os.close(descriptor)
        os.unlink(destination)
        raise
    else:
        os.close(descriptor)


def _same_path(left: Path, right: Path) -> bool:
    left_key = os.path.normcase(os.path.abspath(os.fspath(left)))
    right_key = os.path.normcase(os.path.abspath(os.fspath(right)))
    if left_key == right_key:
        return True
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="34_diagnose_benchmark_question.py",
        description="Диагностика одного вопроса по эталону, контролю, трассе, вердикту и fallback. Журнал не меняется.",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--bundle", type=Path, help="JSON эталона, контроля, трассы, вердикта и fallback")
    source.add_argument("--replay", action="store_true", help="Воспроизвести опубликованный replay из checkout")
    parser.add_argument("--output", type=Path, help="Новый JSON диагноза; существующий файл не перезаписывается")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        if args.replay:
            diagnosis, expected = replay_published()
            matched = diagnosis_matches_expected(diagnosis, expected)
        else:
            bundle_path = args.bundle
            assert bundle_path is not None
            if args.output is not None and _same_path(args.output, bundle_path):
                print("Отказ: --output совпадает с входным JSON. Вход не изменён.", file=sys.stderr)
                return 1
            diagnosis = diagnose(_read_json(bundle_path))
            matched = True
            expected = None
        text = json.dumps(diagnosis, ensure_ascii=False, indent=2) + "\n"
        if args.output is None:
            sys.stdout.reconfigure(newline="\n")
            sys.stdout.write(text)
        else:
            _create_new_file(args.output, text.encode("utf-8"))
        if args.replay:
            if not matched:
                print("Опубликованный replay не совпал с ожидаемым диагнозом.", file=sys.stderr)
                print(json.dumps({"actual": diagnosis, "expected": expected}, ensure_ascii=False, indent=2), file=sys.stderr)
                return 1
            print("REPLAY_PASS", file=sys.stderr)
        return 0
    except FileExistsError:
        print(f"Отказ: выходной файл уже существует. Ни один байт не изменён: {args.output}.", file=sys.stderr)
        return 1
    except (OSError, UnicodeError, json.JSONDecodeError, DiagnosisError) as exc:
        print(f"Диагноз не построен: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
