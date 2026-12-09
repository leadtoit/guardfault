"""Static surface audit for timeout configuration.

What a static audit *can* find (and what it cannot — runtime verification
needs armed injection against a running guard):

- special-state values: ``0`` / ``-1`` on timeout-ish keys (OFF / UNLIMITED
  semantics — a typo or an intent, but worth confirming);
- type confusion: booleans or non-numeric strings on timeout keys;
- multi-parent keys: the same key name at different nesting positions —
  many config pipelines project only top-level blocks, so a key one level
  too deep is silently dropped (the "position is a contract" trap);
- cross-file drift: the same full key with different values across files.

Run ``guardfault audit <paths>`` or call :func:`scan` directly.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

TIMEOUT_KEY_RE = re.compile(r"(?i)(timeout|budget|deadline|watchdog|idle|ttft)")

_SEVERITY_ORDER = {"high": 0, "medium": 1, "info": 2}


@dataclass
class Finding:
    severity: str  # "high" | "medium" | "info"
    file: str
    path: str
    message: str
    value: object = field(default=None, compare=False)

    def line(self) -> str:
        return f"[{self.severity.upper():6}] {self.file} :: {self.path} = {self.value!r} — {self.message}"


def scan(paths) -> list:
    """Scan config files under ``paths``; return findings sorted by severity."""
    files = _collect_files(paths)
    flat: list = []  # (file, full_path, value)
    for f in files:
        data = _load_file(f)
        if data is None:
            flat.append((str(f), "<unreadable>", None))
            continue
        if not isinstance(data, dict):
            continue
        _flatten(data, "", str(f), flat)

    findings: list = []
    findings.extend(_check_special_states(flat))
    findings.extend(_check_type_confusion(flat))
    findings.extend(_check_multi_parent_keys(flat))
    findings.extend(_check_cross_file_drift(flat))
    findings.sort(key=lambda x: (_SEVERITY_ORDER.get(x.severity, 9), x.file, x.path))
    return findings


def format_findings(findings) -> str:
    if not findings:
        return "no findings"
    return "\n".join(f.line() for f in findings)


# --- loading ---------------------------------------------------------------


def _collect_files(paths):
    out = []
    for p in map(Path, paths):
        if p.is_file() and p.suffix in (".json", ".yaml", ".yml"):
            out.append(p)
        elif p.is_dir():
            out.extend(
                q for q in sorted(p.rglob("*")) if q.suffix in (".json", ".yaml", ".yml") and q.is_file()
            )
    return out


def _load_file(f: Path) -> Optional[dict]:
    text = f.read_text(encoding="utf-8")
    if f.suffix == ".json":
        return json.loads(text)
    try:
        import yaml
    except ImportError:
        return None
    return yaml.safe_load(text)


def _flatten(node, prefix: str, fname: str, out: list) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            _flatten(v, f"{prefix}.{k}" if prefix else str(k), fname, out)
    else:
        out.append((fname, prefix, node))


# --- checks ----------------------------------------------------------------


def _check_special_states(flat) -> list:
    findings = []
    for fname, path, value in flat:
        key = path.rsplit(".", 1)[-1]
        if not TIMEOUT_KEY_RE.search(key):
            continue
        if value == 0:
            findings.append(
                Finding(
                    "medium", fname, path,
                    "timeout key holds 0 — usually 'gate closed' (OFF). Confirm intent, "
                    "and that your guard treats 0 as closed rather than 'no limit'",
                    value,
                )
            )
        elif value == -1:
            findings.append(
                Finding(
                    "medium", fname, path,
                    "timeout key holds -1 — usually 'no limit' (UNLIMITED). Confirm your "
                    "guard shares this convention",
                    value,
                )
            )
    return findings


def _check_type_confusion(flat) -> list:
    findings = []
    for fname, path, value in flat:
        key = path.rsplit(".", 1)[-1]
        if not TIMEOUT_KEY_RE.search(key):
            continue
        if isinstance(value, bool):
            findings.append(
                Finding(
                    "high", fname, path,
                    "boolean in a timeout key — type confusion; the guard may read it "
                    "as truthy or fall back to its default silently",
                    value,
                )
            )
        elif isinstance(value, str):
            findings.append(
                Finding(
                    "info", fname, path,
                    "string value in a timeout key — ensure your parser accepts it and "
                    "records the resolved number",
                    value,
                )
            )
    return findings


def _check_multi_parent_keys(flat) -> list:
    by_name: dict = {}
    for fname, path, value in flat:
        key = path.rsplit(".", 1)[-1]
        if TIMEOUT_KEY_RE.search(key):
            by_name.setdefault(key, []).append(path)
    findings = []
    for key, paths in sorted(by_name.items()):
        if len({p.rsplit(".", 1)[-2] if "." in p else "<root>" for p in paths}) > 1:
            findings.append(
                Finding(
                    "info", "<multiple>", key,
                    f"same key name '{key}' lives at multiple positions ({', '.join(sorted(set(paths)))}) "
                    "— in pipelines that project only top-level blocks, a misplaced copy is "
                    "silently dropped; verify the position contract",
                )
            )
    return findings


def _check_cross_file_drift(flat) -> list:
    by_path: dict = {}
    for fname, path, value in flat:
        if path == "<unreadable>":
            continue
        by_path.setdefault(path, []).append((fname, value))
    findings = []
    for path, occurrences in sorted(by_path.items()):
        if len(occurrences) < 2:
            continue
        distinct = {json.dumps(v, sort_keys=True) for _, v in occurrences}
        if len(distinct) > 1:
            findings.append(
                Finding(
                    "medium", "<cross-file>", path,
                    "same key, different values across files: "
                    + "; ".join(f"{f}={v!r}" for f, v in occurrences)
                    + " — verify the drift is intended",
                )
            )
    return findings
