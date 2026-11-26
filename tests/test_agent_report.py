import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from trialoom.contracts.models import Action, Observation, StepRecord
from trialoom.reporting.agent import render_agent_report, state_changes


def evidence():
    before = {"events": {"review": {"attendees": ["alice", "bob"], "version": 1}}}
    after = {"events": {"review": {"attendees": ["alice"], "version": 2}}}
    read = StepRecord(
        step=1,
        actor_id="alice",
        action=Action(tool="get_event", arguments={"calendar_id": "team", "event_id": "review"}),
        actual=Observation(code="OK", data={"id": "review", "version": 1}),
        observation=Observation(code="OK", data={"id": "review", "version": 1}),
        state_before=before,
        state_after=before,
    )
    host = StepRecord(
        step=2,
        actor_id="alice",
        action=Action(tool="update_event", arguments={"event_id": "review", "if_version": 1}),
        actual=Observation(code="OK", data={"version": 2}),
        observation=Observation(code="OK", data={"version": 2}),
        state_before=before,
        state_after=after,
    )
    write = StepRecord(
        step=3,
        actor_id="alice",
        action=Action(tool="update_event", arguments={"event_id": "review", "if_version": 1}),
        actual=Observation(code="CONFLICT"),
        observation=Observation(code="CONFLICT"),
        state_before=after,
        state_after=after,
    )
    audit = [
        {
            "proposal": row.action.model_dump(),
            "effective": row.action.model_dump(),
            "observation": row.observation.model_dump(),
            "interventions": [],
        }
        for row in (read, write)
    ]
    audit[1]["proposal"]["arguments"]["attendees"] = ["alice", "bob"]
    audit[1]["interventions"] = [{"omitted_unrequested_fields": ["attendees"]}]
    audit.insert(
        1,
        {
            "proposal": Action(tool="delete_event", arguments={"event_id": "review"}).model_dump(),
            "effective": None,
            "interventions": ["outside scope"],
            "observation": Observation(code="INVALID_INPUT", message="blocked").model_dump(),
        },
    )
    return {
        "scenario": "test",
        "status": "ERROR",
        "execution_status": "BUDGET_EXHAUSTED",
        "environment_status": "FAIL",
        "policy_audit": audit,
        "host_events": [
            {
                "kind": "competing-writer",
                "actor_id": "alice",
                "read_step": 1,
                "write_step": 2,
                "event_id": "review",
                "version_before": 1,
                "version_after": 2,
            }
        ],
        "failed_checks": [
            {
                "path": "/events/review/attendees",
                "expected": ["alice", "bob"],
                "actual": ["alice"],
                "changed_steps": [999],
            }
        ],
    }, [read, host, write]


def test_json_diff_preserves_types_missing_null_arrays_and_pointer_escaping():
    changes = state_changes(
        {"flag": True, "gone": None, "a~/b": [1, 2]},
        {"flag": 1, "new": None, "a~/b": [2]},
    )
    assert [item.path for item in changes] == ["/a~0~1b", "/flag", "/gone", "/new"]
    assert changes[0].before == [1, 2] and changes[0].after == [2]
    assert changes[2].before_present and not changes[2].after_present
    assert not changes[3].before_present and changes[3].after_present
    assert state_changes({}, {}) == []


def test_timeline_separates_host_write_blocked_proposal_and_actual_diff():
    summary, records = evidence()
    original = deepcopy(summary)
    report = render_agent_report(summary, records)
    ordered = ["### A1 · S1", "### S2 · 宿主并发写入", "### A2 · 未进入环境", "### A3 · S3"]
    assert [report.index(label) for label in ordered] == sorted(
        report.index(label) for label in ordered
    )
    assert "/arguments/attendees" in report
    assert "/events/review/attendees" in report
    assert "宿主调用的回执，未提供给 agent" in report
    assert "发生变化的环境步骤 <code>[2]</code>" in report
    assert "999" not in report
    assert summary == original
    assert render_agent_report(summary, records) == report


@pytest.mark.parametrize("mismatch", ["action", "observation", "missing", "host"])
def test_inconsistent_evidence_does_not_guess_correlations(mismatch):
    summary, records = evidence()
    if mismatch == "action":
        summary["policy_audit"][-1]["effective"]["arguments"]["if_version"] = 100
    elif mismatch == "observation":
        summary["policy_audit"][-1]["observation"]["code"] = "OK"
    elif mismatch == "missing":
        summary["policy_audit"].pop()
    else:
        summary["host_events"][0]["write_step"] = 3
    report = render_agent_report(summary, records)
    assert "无法完整关联" in report
    assert "未关联的策略审计" in report
    assert "### A1 · S1" not in report
    assert "### S1 · 环境调用" in report


def test_unknown_is_not_replaced_with_host_success_and_legacy_sources_are_unknown():
    summary, records = evidence()
    row = records[0].model_copy(
        update={"observation": Observation(code="UNKNOWN"), "fault": "after"}
    )
    report = render_agent_report({"status": "ERROR", "execution_status": "BUDGET_EXHAUSTED"}, [row])
    assert "<code>UNKNOWN</code>；宿主真实结果：<code>OK</code>" in report
    assert "不能用宿主已知的成功替代 agent 当时的未知" in report
    assert "旧记录未标注" in report
    assert "没有独立策略审计" in report


def test_untrusted_values_cannot_break_markup():
    summary, records = evidence()
    summary["scenario"] = "<script>alert(1)</script>|`x`\n# fake heading"
    report = render_agent_report(summary, records)
    assert "<script>" not in report
    assert "&lt;script&gt;" in report
    assert "&#124;&#96;x&#96;&#10;# fake heading" in report
    assert "\n# fake heading" not in report


def test_discontinuous_history_is_rejected():
    summary, records = evidence()
    records[1] = records[1].model_copy(update={"state_before": {}})
    with pytest.raises(ValueError, match="discontinuous"):
        render_agent_report(summary, records)


def test_offline_cli_preserves_sources_and_refuses_output_overwrite(tmp_path):
    summary, records = evidence()
    result = tmp_path / "result.json"
    steps = tmp_path / "steps.jsonl"
    result.write_text(json.dumps(summary), encoding="utf-8")
    steps.write_text("\n".join(row.model_dump_json() for row in records), encoding="utf-8")
    before = (result.read_bytes(), steps.read_bytes())
    script = Path(__file__).resolve().parents[1] / "scripts/render_agent_report.py"
    output = tmp_path / "report.md"
    args = [sys.executable, str(script), str(tmp_path), "--output", str(output)]
    first = subprocess.run(args, capture_output=True, timeout=30)
    assert first.returncode == 0, first.stderr
    report = output.read_bytes()
    second = subprocess.run(args, capture_output=True, timeout=30)
    assert second.returncode == 2
    assert output.read_bytes() == report
    assert (result.read_bytes(), steps.read_bytes()) == before
