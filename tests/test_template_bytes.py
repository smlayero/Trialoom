import json

import pytest
from test_cli import invoke
from test_environments import workflow_package
from test_remote import ALICE, api, server

from trialoom.environment_catalog import validate_environment_file
from trialoom.integrations.remote import MAX_REQUEST_BYTES


def test_multilingual_template_at_exact_wire_limit_validates_and_uploads(tmp_path, monkeypatch):
    template = workflow_package()
    scenario = template["test_points"][0]["definition"]["scenario"]
    scenario["task"] += "报销🧾" * 3000

    def compact():
        return json.dumps(template, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    scenario["task"] += "a" * (MAX_REQUEST_BYTES - len(compact()))
    source = tmp_path / "template.json"
    assert source.write_bytes(compact()) == MAX_REQUEST_BYTES
    assert len(json.dumps(template)) > MAX_REQUEST_BYTES
    checked = invoke("templates", "validate", source)
    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout)["status"] == "VALID"

    monkeypatch.setenv("TRIALOOM_USER_TOKEN", ALICE)
    with server(tmp_path) as url:
        uploaded = invoke("templates", "--url", url, "upload", source)
        assert uploaded.returncode == 0, uploaded.stderr
        ref = json.loads(uploaded.stdout)["environment"]
        saved = api(url, f"/v1/environments/{ref}", ALICE)
        assert saved["test_points"][0]["definition"]["scenario"]["task"] == scenario["task"]


@pytest.mark.parametrize(
    ("prefix", "size", "message"),
    [
        (b'{"x":1,"pad":"', MAX_REQUEST_BYTES + 1, "import file exceeds 64 KiB"),
        # Python writes 1e16 as 1e+16, adding a byte to the outgoing JSON.
        (b'{"x":1e16,"pad":"', MAX_REQUEST_BYTES, "encoded upload exceeds 64 KiB"),
    ],
)
def test_file_and_wire_limits_reject_before_connecting(tmp_path, prefix, size, message):
    source = tmp_path / "too-large.json"
    source.write_bytes(prefix + b"a" * (size - len(prefix) - 2) + b'"}')
    result = validate_environment_file(source)
    assert result["status"] == "INVALID" and message in result["issues"][0]["message"]
    uploaded = invoke("templates", "--url", "invalid", "upload", source)
    assert uploaded.returncode == 2 and message in json.loads(uploaded.stderr)["message"]
