import json
import subprocess

import pytest
from test_cli import invoke
from test_remote import ALICE, api, server, start

from trialoom import __version__, cli, provenance


def test_checkout_reports_revision_and_local_changes(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    module = tmp_path / "src/trialoom/provenance.py"
    monkeypatch.setattr(provenance, "__file__", str(module))
    monkeypatch.setenv("TRIALOOM_BUILD_REVISION", "b" * 40)
    revision = "a" * 40
    output = f"# branch.oid {revision}\n# branch.head main\n"

    def status(command, **kwargs):
        assert kwargs["cwd"] == tmp_path.resolve()
        return subprocess.CompletedProcess(command, 0, stdout=output)

    monkeypatch.setattr(subprocess, "run", status)
    assert cli.source_identity() == revision
    output += "? example.json\n"
    assert cli.source_identity() == revision + "-dirty"
    output = "# branch.oid (initial)\n"
    assert cli.source_identity() == f"version-only:{__version__}"


@pytest.mark.parametrize("length", [40, 64])
def test_installed_package_records_only_full_declared_revision(tmp_path, monkeypatch, length):
    module = tmp_path / "site-packages/trialoom/provenance.py"
    monkeypatch.setattr(provenance, "__file__", str(module))
    monkeypatch.setenv("TRIALOOM_BUILD_REVISION", "A" * length)
    assert cli.source_identity() == "build:" + "a" * length
    monkeypatch.setenv("TRIALOOM_BUILD_REVISION", "do not copy arbitrary environment text")
    assert cli.source_identity() == f"version-only:{__version__}"
    monkeypatch.delenv("TRIALOOM_BUILD_REVISION")
    assert cli.source_identity() == f"version-only:{__version__}"


def test_cli_and_server_reports_and_checkpoints_share_host_identity(tmp_path):
    demo = tmp_path / "demo"
    assert invoke("demo", "reschedule", "--output", demo).returncode == 0
    expected = json.loads((demo / "report.json").read_text(encoding="utf-8"))["implementation"]
    assert expected != "development-unidentified"
    with server(tmp_path) as url:
        path, token = start(url, ALICE)
        api(url, path + "/finish", token, {"status": "failed", "explanation": "No change"})
        report = api(url, path + "/result", ALICE)["report"]
        assert report["implementation"] == expected
        checkpoint = next((tmp_path / "data").glob("*/*/checkpoint.json"))
        assert (
            json.loads(checkpoint.read_text(encoding="utf-8"))["snapshot"]["implementation"]
            == expected
        )
