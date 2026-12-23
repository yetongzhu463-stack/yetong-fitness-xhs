#!/usr/bin/env python3
"""Bounded, read-only checks for explicitly selected knowledge navigation files."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit


EXCLUDED_PARTS = {
    ".git", ".trash", "node_modules", "__pycache__", ".cache", "cache",
    "dist", "build", "backups", "knowledge-backups", ".venv", "venv",
}
SENSITIVE_NAMES = {"credentials", "credentials.json", "passwords", "secrets", "id_rsa", "id_ed25519"}
MAX_BYTES = 4 * 1024 * 1024
HASH_RE = re.compile(r"[0-9a-f]{64}\Z")
DEFINITION_RE = re.compile(r"^\s{0,3}\[([^\]]+)\]:\s*(.*)$")
INLINE_RE = re.compile(r"!?\[([^\]\n]*)\]\(\s*(<[^>\n]+>|[^\s()]+)(?:\s+[\"'][^\n]*?[\"'])?\s*\)")
REFERENCE_RE = re.compile(r"!?\[([^\]\n]+)\]\[([^\]\n]*)\]")
CODE_RE = re.compile(r"(`+)(.+?)\1")
PATH_RE = re.compile(r"(?:[/\\]|\.(?:md|txt|pdf|docx?|xlsx?|pptx?|csv|json|ya?ml|html?|png|jpe?g|mp[34]|py|sh)\Z)", re.I)


class CheckError(Exception):
    pass


def normalized_id(value: str) -> str:
    return " ".join(value.split()).casefold()


def excluded(path: Path, root: Path) -> bool:
    for part in path.relative_to(root).parts:
        name = part.casefold()
        if name in EXCLUDED_PARTS or name in SENSITIVE_NAMES or name == ".env" or name.startswith(".env."):
            return True
    return False


def bounded_path(root: Path, value: str) -> Path:
    raw = Path(value)
    path = (raw if raw.is_absolute() else root / raw).resolve()
    if not path.is_relative_to(root):
        raise CheckError(f"Selected document is outside root: {value}")
    if excluded(path, root):
        raise CheckError(f"Selected document is excluded: {value}")
    return path


def read_document(path: Path) -> tuple[bytes, str]:
    if not path.is_file():
        raise CheckError(f"Document is not a regular file: {path.name}")
    if path.stat().st_size > MAX_BYTES:
        raise CheckError(f"Document exceeds {MAX_BYTES} bytes: {path.name}")
    try:
        # A single bounded read supplies both the hash and parsed text.
        with path.open("rb") as handle:
            data = handle.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise CheckError(f"Document grew beyond limit: {path.name}")
        return data, data.decode("utf-8")
    except (OSError, UnicodeError) as error:
        raise CheckError(f"Cannot read UTF-8 document {path.name}: {error}") from error


def visible_lines(text: str):
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        match = re.match(r"^\s{0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= fence[1] and not match.group(2).strip():
                fence = None
            continue
        if match:
            fence = (match.group(1)[0], len(match.group(1)))
            continue
        if line.startswith("    ") or line.startswith("\t"):
            continue
        yield number, line


def parse_document(text: str):
    lines = list(visible_lines(text))
    definitions = {}
    for number, line in lines:
        match = DEFINITION_RE.match(line)
        if match:
            value = match.group(2).strip()
            target = re.match(r"<([^>]+)>|([^\s]+)", value)
            if target:
                definitions[normalized_id(match.group(1))] = (target.group(1) or target.group(2), number)
    candidates, skipped = [], []
    heading, table_rows, headings = "(root)", 0, {}
    for number, line in lines:
        if re.match(r"^\s{0,3}#{1,6}\s+", line):
            heading = re.sub(r"^\s*#+\s+", "", line).strip()
            headings.setdefault(heading, 0)
        if line.lstrip().startswith("|") and not re.fullmatch(r"[\s|:\-]+", line):
            table_rows += 1
        definition = DEFINITION_RE.match(line)
        if definition:
            key = normalized_id(definition.group(1))
            if key in definitions:
                candidates.append((number, definitions[key][0], "reference_definition", heading))
            else:
                skipped.append({"line": number, "reason": "unsupported_definition"})
            continue
        # Markdown-looking text inside inline code is not also a Markdown link.
        code_matches = list(CODE_RE.finditer(line))
        masked = list(line)
        for match in code_matches:
            value = match.group(2).strip()
            if PATH_RE.search(value):
                candidates.append((number, value, "inline_code", heading))
            masked[match.start():match.end()] = " " * (match.end() - match.start())
        link_line = "".join(masked)
        for match in INLINE_RE.finditer(link_line):
            candidates.append((number, match.group(2), "markdown", heading))
        for match in REFERENCE_RE.finditer(link_line):
            key = normalized_id(match.group(2) or match.group(1))
            if key in definitions:
                # The definition target is checked once, not counted twice per use.
                continue
            skipped.append({"line": number, "reason": "undefined_reference", "reference": key})
        remainder = REFERENCE_RE.sub("", INLINE_RE.sub("", link_line))
        if re.search(r"!?\[[^\]]*\]\(", remainder):
            skipped.append({"line": number, "reason": "unsupported_markdown"})
    return candidates, skipped, table_rows, headings


def classify_reference(root: Path, document: Path, value: str):
    target = value.strip().strip("<>")
    if not target:
        return "skip", "empty", None
    if target.startswith("#"):
        return "skip", "anchor_only", None
    if re.search(r"[{}*?]", target) or ("<" in target or ">" in target):
        return "skip", "template_or_pattern", None
    # Windows paths are not interpreted as URI schemes or opened on another OS.
    if re.match(r"^[A-Za-z]:[\\/]", target):
        return "skip", "foreign_absolute_path", None
    if target.startswith("//") or urlsplit(target).scheme:
        return "skip", "remote_or_scheme", None
    parsed = urlsplit(target)
    decoded = unquote(parsed.path)
    raw = Path(decoded)
    if decoded.startswith("~"):
        return "skip", "home_expansion_not_allowed", None
    path = (raw if raw.is_absolute() else document.parent / raw).resolve()
    if not path.is_relative_to(root):
        return "finding", "outside_root", path
    if excluded(path, root):
        return "skip", "excluded", path
    if not path.exists():
        return "finding", "missing_path", path
    return "exists", "exists", path


def audit(root: Path, selected: list[str]):
    result = {
        "schema_version": 1, "mode": "navigation_audit", "document_hashes": {},
        "documents": [], "findings": [], "skipped": [],
        "coverage": {
            "selected_documents": 0, "recognized_references": 0, "checked_local_paths": 0,
            "original_bodies_read": 0, "anchor_validation": False,
            "limitations": ["Only selected UTF-8 navigation/index documents are read", "No recursive scan, business authority check, or full Markdown parsing", "Indented code and fenced code are excluded; inline code path recognition is heuristic"],
        },
    }
    documents = []
    for value in selected:
        path = bounded_path(root, value)
        if path not in documents:
            documents.append(path)
    for path in documents:
        relative = path.relative_to(root).as_posix()
        data, content = read_document(path)
        result["document_hashes"][relative] = hashlib.sha256(data).hexdigest()
        candidates, skips, rows, headings = parse_document(content)
        result["skipped"].extend({"document": relative, **item} for item in skips)
        found = Counter()
        for line, target, syntax, heading in candidates:
            result["coverage"]["recognized_references"] += 1
            status, reason, resolved = classify_reference(root, path, target)
            record = {"document": relative, "line": line, "target": target, "syntax": syntax}
            if status == "skip":
                result["skipped"].append({**record, "reason": reason})
                continue
            if reason != "outside_root":
                result["coverage"]["checked_local_paths"] += 1
                found[resolved.relative_to(root).as_posix()] += 1
            headings[heading] = headings.get(heading, 0) + 1
            if status == "finding":
                result["findings"].append({**record, "kind": reason})
        for target, count in found.items():
            if count > 1:
                result["findings"].append({"document": relative, "kind": "repeated_path_mention", "target": target, "count": count})
        result["documents"].append({
            "path": relative, "bytes": len(data), "lines": len(content.splitlines()),
            "recognized_table_rows_including_headers": rows,
            "unique_checked_local_paths": len(found), "references_by_section": headings,
        })
    result["coverage"]["selected_documents"] = len(documents)
    return result


def check_snapshot(root: Path, snapshot: Path):
    _, text = read_document(snapshot)
    try:
        record = json.loads(text)
    except json.JSONDecodeError as error:
        raise CheckError(f"Invalid snapshot JSON: {error}") from error
    hashes = record.get("document_hashes") if isinstance(record, dict) else None
    if not isinstance(record, dict) or record.get("schema_version") != 1 or not isinstance(hashes, dict) or not hashes:
        raise CheckError("Snapshot needs schema_version=1 and nonempty document_hashes")
    for name, digest in hashes.items():
        if not isinstance(name, str) or not isinstance(digest, str) or not HASH_RE.fullmatch(digest):
            raise CheckError("Invalid snapshot path or SHA-256")
        bounded_path(root, name)
    actual, drift = {}, []
    for name, digest in hashes.items():
        path = bounded_path(root, name)
        if not path.exists():
            drift.append({"document": name, "kind": "snapshot_missing"})
            continue
        data, _ = read_document(path)
        actual[name] = hashlib.sha256(data).hexdigest()
        if actual[name] != digest:
            drift.append({"document": name, "kind": "snapshot_drift"})
    return {"schema_version": 1, "mode": "snapshot_check", "document_hashes": actual, "findings": drift, "coverage": {"selected_documents": len(hashes), "original_bodies_read": 0}, "skipped": []}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--navigation", default="SOURCE_OF_TRUTH.md")
    parser.add_argument("--index", action="append", default=[])
    parser.add_argument("--check-snapshot", type=Path)
    parser.add_argument("--fail-on-missing", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        root = Path(args.root).expanduser().resolve()
        if not root.is_dir():
            raise CheckError("Root must be an existing directory")
        if root == Path(root.anchor) or root == Path.home().resolve():
            raise CheckError("Root is too broad; select a knowledge folder")
        result = check_snapshot(root, args.check_snapshot.resolve()) if args.check_snapshot else audit(root, [args.navigation, *args.index])
        failures = {"snapshot_drift", "snapshot_missing"}
        if args.fail_on_missing:
            failures.update({"missing_path", "outside_root"})
        code = 1 if any(item["kind"] in failures for item in result["findings"]) else 0
    except (CheckError, OSError, ValueError, RuntimeError) as error:
        result = {"schema_version": 1, "error": str(error)}
        code = 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif "error" in result:
        print(result["error"], file=sys.stderr)
    else:
        print(f"Checked {result['coverage']['selected_documents']} document(s); findings={len(result['findings'])}; skipped={len(result['skipped'])}")
        for item in result["findings"]:
            print(json.dumps(item, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
