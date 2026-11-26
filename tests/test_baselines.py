import json
import shutil
import sys
from pathlib import Path

import pytest

from trialoom.api import Run
from trialoom.baselines import Baseline, BaselineCase, create_baseline, run_baseline
from trialoom.scenarios import builtin_actions, builtin_scenario


async def source(tmp_path, environment, name="version-conflict", count=None):
    async with await Run.create(
        tmp_path / f"{name}.db", builtin_scenario(name), environment
    ) as run:
        for action in builtin_actions(name)[:count]:
            await run.execute(action)
        return await run.checkpoint()


async def bundle(tmp_path, environment):
    sources = [
        await source(tmp_path, environment, name) for name in ("version-conflict", "response-lost")
    ]
    root = tmp_path / "bundle"
    create_baseline(sources, root, name="calendar", revision="v1")
    return root / "baseline.json"


async def test_portable_bundle_pins_sources_and_full_gate(tmp_path, environment):
    manifest = await bundle(tmp_path, environment)
    relocated = tmp_path / "relocated"
    shutil.copytree(manifest.parent, relocated)
    before = {p.name: p.read_bytes() for p in (relocated / "checkpoints").iterdir()}
    report = await run_baseline(relocated / "baseline.json", tmp_path / "out", environment)
    assert report.status == "MATCH" and report.complete
    assert report.selected_cases == report.available_cases == ["case-001", "case-002"]
    assert all(row.report.source_checkpoint_digest == row.expected_digest for row in report.results)
    assert before == {p.name: p.read_bytes() for p in (relocated / "checkpoints").iterdir()}
    assert json.loads((tmp_path / "out/summary.json").read_text())["complete"]
    assert "[报告](cases/0001/replay.md)" in (tmp_path / "out/summary.md").read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize("problem", ["missing", "digest", "malformed", "replaced"])
async def test_bad_case_is_error_and_other_cases_continue(tmp_path, environment, problem):
    manifest = await bundle(tmp_path, environment)
    target = manifest.parent / "checkpoints/001.json"
    if problem == "missing":
        target.unlink()
    elif problem == "malformed":
        target.write_text("{broken")
    elif problem == "replaced":
        target.write_bytes((manifest.parent / "checkpoints/002.json").read_bytes())
    else:
        data = json.loads(target.read_text())
        data["content_digest"] = "0" * 64
        target.write_text(json.dumps(data))
    result = await run_baseline(manifest, tmp_path / "out", environment)
    assert result.status == "ERROR" and result.complete
    assert [row.status for row in result.results] == ["ERROR", "MATCH"]
    assert result.results[0].error


@pytest.mark.parametrize("also_error", [False, True])
async def test_drift_continues_and_error_takes_priority(tmp_path, environment, also_error):
    manifest = await bundle(tmp_path, environment)

    class Changed(type(environment)):
        def transition(self, state, action, context):
            if also_error and action.tool == "create_event":
                raise RuntimeError("injected failure")
            result = super().transition(state, action, context)
            if action.tool == "get_event":
                result.result.message = "changed"
            return result

    result = await run_baseline(manifest, tmp_path / "out", Changed())
    assert result.status == ("ERROR" if also_error else "DIVERGED")
    assert [row.status for row in result.results] == [
        "DIVERGED",
        "ERROR" if also_error else "MATCH",
    ]


async def test_subset_is_explicit_and_runs_in_manifest_order(tmp_path, environment):
    manifest = await bundle(tmp_path, environment)
    subset = await run_baseline(manifest, tmp_path / "subset", environment, case_ids=["case-002"])
    assert subset.status == "MATCH" and not subset.complete
    assert subset.selected_cases == ["case-002"] and len(subset.available_cases) == 2
    full = await run_baseline(
        manifest, tmp_path / "full", environment, case_ids=["case-002", "case-001"]
    )
    assert full.selected_cases == ["case-001", "case-002"] and full.complete


@pytest.mark.parametrize("ids", [[], ["missing"], ["case-001", "case-001"]])
async def test_invalid_selection_rejected_before_output(tmp_path, environment, ids):
    manifest = await bundle(tmp_path, environment)
    with pytest.raises(ValueError):
        await run_baseline(manifest, tmp_path / "out", environment, case_ids=ids)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "path",
    [
        "../other.json",
        "/tmp/other.json",
        "C:/other.json",
        "a\\b.json",
        "a//b.json",
        "./a.json",
        "a.txt",
    ],
)
def test_manifest_rejects_nonportable_or_escaping_paths(path):
    with pytest.raises(ValueError):
        BaselineCase(id="case-one", checkpoint=path, content_digest="0" * 64)


@pytest.mark.parametrize("field", ["id", "checkpoint", "content_digest"])
def test_manifest_rejects_duplicate_entries(field):
    a = dict(id="case-a", checkpoint="a.json", content_digest="0" * 64)
    b = dict(id="case-b", checkpoint="b.json", content_digest="1" * 64)
    b[field] = a[field]
    with pytest.raises(ValueError):
        Baseline(name="test", revision="v1", cases=[BaselineCase(**a), BaselineCase(**b)])


@pytest.mark.parametrize("problem", ["empty", "duplicate", "no-actions", "corrupt"])
async def test_create_validates_every_source_before_writing(tmp_path, environment, problem):
    saved = await source(tmp_path, environment, count=0 if problem == "no-actions" else None)
    sources = [saved]
    if problem == "empty":
        sources = []
    elif problem == "duplicate":
        sources.append(saved)
    elif problem == "corrupt":
        saved.snapshot.state.clear()
    with pytest.raises(ValueError):
        create_baseline(sources, tmp_path / "out", name="test", revision="v1")
    assert not (tmp_path / "out").exists()


async def test_create_and_gate_never_reuse_existing_directory(tmp_path, environment):
    manifest = await bundle(tmp_path, environment)
    before = manifest.read_bytes()
    with pytest.raises(FileExistsError):
        await run_baseline(manifest, manifest.parent, environment)
    saved = await source(tmp_path, environment, "reschedule")
    with pytest.raises(FileExistsError):
        create_baseline([saved], manifest.parent, name="new", revision="v2")
    assert manifest.read_bytes() == before


async def test_fixture_baseline_preserves_legacy_and_native_event_evidence(tmp_path, environment):
    manifest = Path(__file__).parent / "fixtures/replay-baseline-v1/baseline.json"
    result = await run_baseline(manifest, tmp_path / "gate", environment)
    assert result.status == "MATCH" and len(result.results) == 6
    assert {r.report.source_verification_status for r in result.results} == {"PASS", "FAIL"}
    for number, version in ((3, 1), (5, 2)):
        data = json.loads((manifest.parent / f"checkpoints/{number:03d}.json").read_text())
        assert data["format_version"] == version


async def test_partial_export_has_no_manifest(tmp_path, environment, monkeypatch):
    from trialoom import baselines

    saved = await source(tmp_path, environment)

    def fail(*args):
        raise OSError("disk failure")

    monkeypatch.setattr(baselines, "write_checkpoint", fail)
    with pytest.raises(OSError):
        create_baseline([saved], tmp_path / "out", name="test", revision="v1")
    assert not (tmp_path / "out/baseline.json").exists()


async def test_case_io_failure_does_not_hide_later_results(tmp_path, environment, monkeypatch):
    from trialoom import baselines

    manifest = await bundle(tmp_path, environment)
    original = baselines.replay_checkpoint

    async def fail_one(checkpoint, output, environment, **kwargs):
        if checkpoint.snapshot.scenario.scenario_id == "version-conflict":
            raise OSError("injected write failure")
        return await original(checkpoint, output, environment, **kwargs)

    monkeypatch.setattr(baselines, "replay_checkpoint", fail_one)
    report = await run_baseline(manifest, tmp_path / "out", environment)
    assert report.status == "ERROR"
    assert [r.status for r in report.results] == ["ERROR", "MATCH"]
    assert "write failure" in report.results[0].error


async def test_internal_error_source_cannot_be_blessed_as_baseline(tmp_path, environment):
    class Broken(type(environment)):
        def transition(self, *args):
            raise RuntimeError("internal error")

    saved = await source(tmp_path, Broken())
    with pytest.raises(ValueError, match="environment errors"):
        create_baseline([saved], tmp_path / "out", name="test", revision="v1")
    assert not (tmp_path / "out").exists()


async def test_invalid_manifest_fails_before_creating_output(tmp_path, environment):
    manifest = tmp_path / "invalid.json"
    manifest.write_text('{"format_version":99,"name":"test","revision":"v1","cases":[]}')
    with pytest.raises(ValueError):
        await run_baseline(manifest, tmp_path / "out", environment)
    assert not (tmp_path / "out").exists()


def test_baseline_cli_create_run_and_exit_codes(tmp_path, monkeypatch, capsys, environment):
    from trialoom import cli

    checkpoint = Path(__file__).parent / "fixtures/checkpoint-v1.json"

    def invoke(*arguments):
        monkeypatch.setattr(sys, "argv", ["trialoom", "baseline", *map(str, arguments)])
        status = cli.main()
        captured = capsys.readouterr()
        return status, json.loads(captured.out or captured.err)

    root = tmp_path / "baseline"
    assert (
        invoke("create", checkpoint, "--name", "test", "--revision", "v1", "--output", root)[0] == 0
    )
    manifest = root / "baseline.json"
    status, report = invoke("run", manifest, "--output", tmp_path / "match")
    assert status == 0 and report["status"] == "MATCH" and report["complete"]

    class Changed(type(environment)):
        def transition(self, state, action, context):
            result = super().transition(state, action, context)
            result.result.message = "changed"
            return result

    monkeypatch.setattr(cli, "CalendarEnvironment", Changed)
    assert invoke("run", manifest, "--output", tmp_path / "drift")[0] == 1
    (root / "checkpoints/001.json").unlink()
    assert invoke("run", manifest, "--output", tmp_path / "error")[0] == 2
