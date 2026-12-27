"""Offline license bytes reviewed against exact crate releases."""

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INDEX_SHA256 = "926a7656cdd0df423c3dd13ca7dfcab1835a296f97acc5c01c97bea3e6b828ea"
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"


BlobReader = Callable[[str], bytes]


def load_evidence(frozen: BlobReader | None = None):
    def read(path: str) -> bytes:
        if frozen is not None:
            return frozen("scripts/" + path)
        return (ROOT / path).read_bytes()

    expected = INDEX_SHA256
    if frozen is not None:
        # Read the historical pin as inert data. Never import candidate code.
        pins = re.findall(rb'^INDEX_SHA256 = "([0-9a-f]{64})"\r?$', read("rust_license_evidence.py"), re.MULTILINE)
        if len(pins) != 1:
            raise ValueError("missing or ambiguous frozen Rust license index pin")
        expected = pins[0].decode("ascii")
    raw = read("license-evidence/index.json")
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Rust license evidence index SHA-256 mismatch")
    by_name = {}
    rows = json.loads(raw)
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty or invalid Rust license evidence index")
    for row in rows:
        path = row["local_file"]
        if not re.fullmatch(r"license-evidence/[A-Za-z0-9_./-]+", path) or ".." in path.split("/"):
            raise ValueError("invalid Rust evidence path")
        data = read(path)
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        if blob != row["git_blob_sha1"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise ValueError(f"Rust license evidence mismatch: {row['local_file']}")
        files = by_name.setdefault(row["name"], {})
        if row["path"] in files:
            raise ValueError("duplicate Rust license evidence")
        files[row["path"]] = (row, data)
    return by_name


def pinned(evidence, name, version, source, checksum):
    files = []
    provenance = []
    for path, (row, data) in evidence.get(name, {}).items():
        if (version, source, checksum) != (row["version"], REGISTRY, row["checksum"]):
            raise ValueError(f"Rust license evidence identity mismatch: {name} {version}")
        files.append((path, data))
        provenance.append({key: row[key] for key in ("path", "commit", "url", "git_blob_sha1", "sha256")})
    if provenance and name in {"rmcp", "rmcp-macros"}:
        provenance[0]["scope"] = "MIT to Apache-2.0 transition, CC-BY-4.0 documentation except specifications"
    return files, provenance


def notice(filename, data):
    return f"--- {filename} (SHA-256 {hashlib.sha256(data).hexdigest()}) ---\n" + data.decode("utf-8")


def validate(packages, text, frozen: BlobReader | None = None):
    evidence = load_evidence(frozen)
    for package in packages:
        files, provenance = pinned(evidence, package["name"], package["version"], package["source"], package["checksum"])
        if package.get("license_evidence", []) != provenance:
            raise ValueError("Rust license provenance mismatch")
        if not files:
            continue
        expected = [{"name": item["path"], "sha256": item["sha256"]} for item in provenance]
        if package["license_files"] != expected or package["license_text_status"] != "included":
            raise ValueError("Rust license files mismatch")
        header = "=" * 80 + f"\n{package['name']} {package['version']}\n" + "=" * 80 + "\n"
        if text.count(header.encode()) != 1:
            raise ValueError("missing or duplicate Rust notice section")
        section = text.split(header.encode())[1].split(b"\n" + b"=" * 80 + b"\n", 1)[0]
        body = "\n\n".join(notice(path, data) for path, data in files).encode()
        if section.split(b"\n\n", 1)[-1] != body + b"\n":
            raise ValueError("Rust license notice bytes mismatch")
