"""Audit checks on seeded config surfaces."""

from __future__ import annotations

import json

from guardfault.audit import scan
from guardfault.cli import main


def _write(tmp_path, name, obj):
    p = tmp_path / name
    p.write_text(json.dumps(obj), encoding="utf-8")
    return p


def test_zero_and_negative_timeouts_flagged(tmp_path):
    _write(tmp_path, "prod.json", {
        "chat-agent": {"plan_s": 15, "memory_timeout_s": 0, "trace_timeout_s": -1},
    })
    paths = {f.path for f in scan([tmp_path])}
    assert "chat-agent.memory_timeout_s" in paths
    assert "chat-agent.trace_timeout_s" in paths
    assert "chat-agent.plan_s" not in paths


def test_boolean_timeout_is_high_severity(tmp_path):
    _write(tmp_path, "prod.json", {"answer_timeout_s": True})
    findings = scan([tmp_path])
    assert any(f.severity == "high" and f.path == "answer_timeout_s" for f in findings)


def test_multi_parent_key_reported(tmp_path):
    # the position-is-a-contract trap: same key name at two nesting levels
    _write(tmp_path, "prod.json", {
        "fault_injection": {"timeout_s": 1},
        "host": {"fault_injection": {"timeout_s": 1}},
    })
    findings = scan([tmp_path])
    assert any("multiple positions" in f.message for f in findings)


def test_cross_file_drift_reported(tmp_path):
    _write(tmp_path, "dev.json", {"plan_timeout_s": 15})
    _write(tmp_path, "prod.json", {"plan_timeout_s": 20})
    findings = scan([tmp_path])
    drift = [f for f in findings if f.path == "plan_timeout_s"]
    assert drift and drift[0].severity == "medium"
    assert "dev.json" in drift[0].message and "prod.json" in drift[0].message


def test_same_value_across_files_is_not_drift(tmp_path):
    _write(tmp_path, "dev.json", {"plan_timeout_s": 15})
    _write(tmp_path, "prod.json", {"plan_timeout_s": 15})
    assert not [f for f in scan([tmp_path]) if f.path == "plan_timeout_s"]


def test_yaml_files_scanned(tmp_path):
    p = tmp_path / "cfg.yaml"
    p.write_text("chat-agent:\n  answer_timeout_s: 0\n", encoding="utf-8")
    findings = scan([p])
    assert any(f.path == "chat-agent.answer_timeout_s" for f in findings)


def test_string_timeout_key_is_info(tmp_path):
    _write(tmp_path, "prod.json", {"ttft_timeout_s": "3s"})
    findings = scan([tmp_path])
    match = [f for f in findings if f.path == "ttft_timeout_s"]
    assert match and match[0].severity == "info"


def test_cli_audit_exits_1_on_high_severity(tmp_path):
    _write(tmp_path, "prod.json", {"answer_timeout_s": True})
    assert main(["audit", str(tmp_path)]) == 1


def test_cli_audit_exits_0_when_clean(tmp_path):
    _write(tmp_path, "prod.json", {"plan_s": 15})
    assert main(["audit", str(tmp_path)]) == 0
