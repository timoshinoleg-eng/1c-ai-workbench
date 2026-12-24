"""Collect a 20-question pilot journal from a CSV the operator fills in.

This does not score the journal and does not run 1C. Scoring stays in
``scripts/29_score_pilot_journal.py``. The manifest path is required: this
tool never substitutes the committed synthetic manifest for a real one.

``scripts/29_score_pilot_journal.py`` still defaults to that synthetic
manifest when ``--manifest`` is omitted. Pass the same real manifest to both
commands. EDT is a separate CSV and is not part of the 60 configurator rows.
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import math
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

COLUMNS = (
    "question_id",
    "mode",
    "correct",
    "critical",
    "search_seconds",
    "review_seconds",
    "fix_seconds",
    "attempt",
)
EDT_COLUMNS = (
    "id",
    "correct",
    "critical",
    "search_seconds",
    "review_seconds",
    "fix_seconds",
    "attempt",
)
TIME_FIELDS = ("search_seconds", "review_seconds", "fix_seconds")
VERDICT_FIELDS = ("correct", "critical")
JOURNAL_SCHEMA_VERSION = 2


class JournalNotReadyError(Exception):
    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("\n".join(errors))


def _utf8_stdio() -> None:
    """Windows CI pipes use cp1252 unless the process asks for UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")


def _scorer() -> Any:
    path = Path(__file__).resolve().parent / "29_score_pilot_journal.py"
    spec = importlib.util.spec_from_file_location("pilot_journal_score", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"не найден агрегатор: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def template_rows(question_ids: list[str], modes: tuple[str, ...]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for question_id in question_ids:
        for mode in modes:
            row = dict.fromkeys(COLUMNS, "")
            row["question_id"] = question_id
            row["mode"] = mode
            row["attempt"] = "1"
            rows.append(row)
    return rows


def edt_template_rows(edt_ids: list[str]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for edt_id in edt_ids:
        row = dict.fromkeys(EDT_COLUMNS, "")
        row["id"] = edt_id
        row["attempt"] = "1"
        rows.append(row)
    return rows


def write_csv(path: Path, columns: tuple[str, ...], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\r\n")
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path: Path, columns: tuple[str, ...]) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != columns:
            expected = ",".join(columns)
            raise JournalNotReadyError([f"колонки должны быть ровно: {expected}"])
        rows: list[dict[str, str]] = []
        for raw in reader:
            rows.append({column: (raw.get(column) or "").strip() for column in columns})
        return rows


def parse_bool(value: str) -> bool | None:
    if value == "":
        return None
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise ValueError(value)


def parse_time(value: str) -> int | float | None:
    """Blank stays missing. Zero is accepted only when the operator wrote it."""
    if value == "":
        return None
    if value.lower() in {"true", "false", "nan", "inf", "+inf", "-inf", "infinity"}:
        raise ValueError(value)
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError(value)
    if number == int(number):
        return int(number)
    return number


def _cell_errors(line_number: int, row: dict[str, str]) -> list[str]:
    errors: list[str] = []
    parsed: dict[str, Any] = {}
    for field in VERDICT_FIELDS:
        try:
            parsed[field] = parse_bool(row[field])
        except ValueError:
            errors.append(f"строка {line_number}: неверное поле {field}")
            continue
        if parsed[field] is None:
            errors.append(f"строка {line_number}: пустой исходный вердикт {field}")
    for field in TIME_FIELDS:
        try:
            parsed[field] = parse_time(row[field])
        except ValueError:
            errors.append(f"строка {line_number}: нечисловое время {field}")
            continue
        if parsed[field] is None:
            errors.append(f"строка {line_number}: пустое время {field} не заменяется нулём")
    if parsed.get("correct") is True and parsed.get("critical") is True:
        errors.append(f"строка {line_number}: верный ответ не может быть критическим")
    if parsed.get("correct") is True and parsed.get("fix_seconds") not in (None, 0):
        errors.append(f"строка {line_number}: у верного ответа fix_seconds должен быть 0")
    if all(parsed.get(field) == 0 for field in TIME_FIELDS):
        errors.append(f"строка {line_number}: полное время отдельной попытки должно быть больше нуля")
    if row.get("attempt") != "1":
        errors.append(f"строка {line_number}: засчитывается только первая попытка (attempt=1)")
    return errors


def validate_configurator(rows: list[dict[str, str]], question_ids: list[str], modes: tuple[str, ...]) -> list[str]:
    errors: list[str] = []
    allowed = set(question_ids)
    seen: dict[tuple[str, str], int] = {}
    for index, row in enumerate(rows, start=2):
        question_id = row["question_id"]
        mode = row["mode"]
        if question_id not in allowed:
            errors.append(f"строка {index}: неизвестный ID {question_id or '<пусто>'}")
            continue
        if mode not in modes:
            errors.append(f"строка {index}: неизвестный режим {mode or '<пусто>'}")
            continue
        seen[(question_id, mode)] = seen.get((question_id, mode), 0) + 1
        errors.extend(_cell_errors(index, row))
    for question_id, mode in seen:
        if seen[(question_id, mode)] > 1:
            errors.append(f"дубликат {question_id} {mode}")
    for question_id in question_ids:
        for mode in modes:
            if (question_id, mode) not in seen:
                errors.append(f"пропуск {question_id} {mode}")
    return errors


def validate_edt(rows: list[dict[str, str]], edt_ids: list[str]) -> list[str]:
    errors: list[str] = []
    allowed = set(edt_ids)
    seen: dict[str, int] = {}
    for index, row in enumerate(rows, start=2):
        edt_id = row["id"]
        if edt_id not in allowed:
            errors.append(f"EDT строка {index}: неизвестный ID {edt_id or '<пусто>'}")
            continue
        seen[edt_id] = seen.get(edt_id, 0) + 1
        errors.extend(_cell_errors(index, row))
    for edt_id, count in seen.items():
        if count > 1:
            errors.append(f"EDT дубликат {edt_id}")
    for edt_id in edt_ids:
        if edt_id not in seen:
            errors.append(f"EDT пропуск {edt_id}")
    return errors


def configurator_journal(
    rows: list[dict[str, str]],
    question_ids: list[str],
    modes: tuple[str, ...],
    *,
    synthetic: bool,
    run_id: str,
    manifest_sha256: str,
) -> dict[str, Any]:
    by_key = {(row["question_id"], row["mode"]): row for row in rows}
    answers: list[dict[str, Any]] = []
    for question_id in question_ids:
        for mode in modes:
            row = by_key[(question_id, mode)]
            answers.append(
                {
                    "question_id": question_id,
                    "mode": mode,
                    "attempt": 1,
                    "run_id": run_id,
                    "correct": parse_bool(row["correct"]),
                    "critical": parse_bool(row["critical"]),
                    "search_seconds": parse_time(row["search_seconds"]),
                    "review_seconds": parse_time(row["review_seconds"]),
                    "fix_seconds": parse_time(row["fix_seconds"]),
                }
            )
    return {
        "schema_version": JOURNAL_SCHEMA_VERSION,
        "synthetic": synthetic,
        "run_id": run_id,
        "manifest_sha256": manifest_sha256,
        "source_format": "configurator",
        "question_ids": list(question_ids),
        "answers": answers,
    }


def edt_cases(rows: list[dict[str, str]], edt_ids: list[str]) -> list[dict[str, Any]]:
    by_id = {row["id"]: row for row in rows}
    cases: list[dict[str, Any]] = []
    for edt_id in edt_ids:
        row = by_id[edt_id]
        cases.append(
            {
                "id": edt_id,
                "attempt": 1,
                "correct": parse_bool(row["correct"]),
                "critical": parse_bool(row["critical"]),
                "search_seconds": parse_time(row["search_seconds"]),
                "review_seconds": parse_time(row["review_seconds"]),
                "fix_seconds": parse_time(row["fix_seconds"]),
            }
        )
    return cases


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left.resolve())) == os.path.normcase(str(right.resolve()))


def _refuse_existing(path: Path, label: str) -> int | None:
    if not path.exists():
        return None
    sys.stderr.write(f"{label} уже существует и не изменён: {path}\n")
    return 2


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Stage privately on the same filesystem; publish without replacing a destination.
    with tempfile.TemporaryDirectory(prefix=".pilot-journal-", dir=path.parent) as directory:
        temporary = Path(directory) / "journal.json"
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if os.name == "nt":
            # Windows rename fails if the destination exists.
            temporary.rename(path)
        else:
            # POSIX rename would overwrite an existing destination.
            os.link(temporary, path)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fill a pilot journal CSV. Does not run 1C or score it.")
    parser.add_argument("--manifest", type=Path, required=True, help="Protocol manifest for this run.")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--template", type=Path, help="Write the 60-row configurator CSV.")
    action.add_argument("--edt-template", type=Path, help="Write the separate 3-row EDT CSV.")
    action.add_argument("--status", action="store_true", help="Show what is still blank. Does not export.")
    action.add_argument("--export", type=Path, help="Write a complete journal JSON, or nothing if it is not ready.")
    parser.add_argument("--csv", type=Path, help="Configurator CSV to read.")
    parser.add_argument("--edt-csv", type=Path, help="Separate EDT CSV. Not mixed into the 60 rows.")
    parser.add_argument("--run-id", help="One non-empty run identifier shared by all 60 rows.")
    parser.add_argument("--synthetic", action="store_true", help="Mark the exported journal as synthetic.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    _utf8_stdio()
    args = parse_args(argv)
    try:
        manifest = _scorer().load_protocol_manifest(args.manifest)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        sys.stderr.write(f"Не прочитан манифест: {exc}\n")
        return 2
    modes = tuple(_scorer().MODES)
    try:
        if args.template:
            if (blocked := _refuse_existing(args.template, "Шаблон")) is not None:
                return blocked
            write_csv(args.template, COLUMNS, template_rows(manifest["question_ids"], modes))
            return 0
        if args.edt_template:
            if (blocked := _refuse_existing(args.edt_template, "Шаблон EDT")) is not None:
                return blocked
            write_csv(args.edt_template, EDT_COLUMNS, edt_template_rows(manifest["edt_ids"]))
            return 0
        if args.csv is None:
            sys.stderr.write("Нужен --csv.\n")
            return 2
        if args.export is not None:
            if not isinstance(args.run_id, str) or not args.run_id.strip():
                sys.stderr.write("Для --export нужен непустой --run-id; без него журнал не записан.\n")
                return 2
            for other, label in ((args.csv, "CSV"), (args.edt_csv, "CSV"), (args.manifest, "манифестом")):
                if other is not None and _same_path(args.export, other):
                    sys.stderr.write(f"Путь --export совпадает с {label} и не записан: {args.export}\n")
                    return 2
        rows = read_csv(args.csv, COLUMNS)
        errors = validate_configurator(rows, manifest["question_ids"], modes)
        edt_rows = None
        if args.edt_csv is not None:
            edt_rows = read_csv(args.edt_csv, EDT_COLUMNS)
            errors.extend(validate_edt(edt_rows, manifest["edt_ids"]))
        if args.status:
            if errors:
                sys.stderr.write("\n".join(errors) + "\n")
                return 1
            sys.stdout.write("Готово к экспорту. Это не прогон на 1С.\n")
            return 0
        if errors:
            sys.stderr.write("Журнал не готов, файл не записан.\n")
            sys.stderr.write("\n".join(errors) + "\n")
            return 1
        payload = configurator_journal(
            rows,
            manifest["question_ids"],
            modes,
            synthetic=args.synthetic,
            run_id=args.run_id,
            manifest_sha256=manifest["sha256"],
        )
        if edt_rows is not None:
            payload["edt_cases"] = edt_cases(edt_rows, manifest["edt_ids"])
        if (blocked := _refuse_existing(args.export, "JSON")) is not None:
            return blocked
        _write_json(args.export, payload)
    except JournalNotReadyError as exc:
        sys.stderr.write("Журнал не готов, файл не записан.\n")
        sys.stderr.write("\n".join(exc.errors) + "\n")
        return 1
    except FileExistsError as exc:
        sys.stderr.write(f"Файл уже существует и не изменён: {exc.filename or exc}\n")
        return 2
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"Ошибка чтения или записи: {exc}\n")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
