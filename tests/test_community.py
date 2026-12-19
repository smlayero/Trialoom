"""Exercise the service/CLI boundary without contacting a public community."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.request import HTTPCookieProcessor, ProxyHandler

import pytest
from test_cli import invoke
from test_remote import ALICE, BOB, ROOT, api, server

from trialoom.community import OFFICIAL_COMMUNITY, community_origin, community_release
from trialoom.contracts.http import ApiError
from trialoom.integrations.remote import public_opener


def test_personal_community_defaults_are_explicitly_overridable(monkeypatch):
    monkeypatch.delenv("TRIALOOM_COMMUNITY_URL", raising=False)
    assert community_origin() == ""
    assert community_origin(local=True) == OFFICIAL_COMMUNITY
    monkeypatch.setenv("TRIALOOM_COMMUNITY_URL", "")
    assert community_origin(local=True) == ""
    monkeypatch.setenv("TRIALOOM_COMMUNITY_URL", "https://example.org:8443/")
    assert community_origin(local=True) == "https://example.org:8443"
    assert community_origin() == "https://example.org:8443"


@pytest.mark.parametrize(
    "origin",
    [
        "http://community.example.org",
        "https://user:secret@example.org",
        "https://@example.org",
        "https://example.org?name=release",
        "https://example.org#fragment",
        "https://example.org:99999",
        "https://example.org:not-a-port",
        "https://example.org/root",
        "https://example.org\\other",
        "https://examp le.org",
    ],
)
def test_invalid_origin_fails_before_a_request(monkeypatch, origin):
    monkeypatch.setenv("TRIALOOM_COMMUNITY_URL", origin)
    with pytest.raises(ApiError) as error:
        community_release("support", "1")
    assert error.value.status == 503


def test_cli_imports_only_the_requested_release_privately(tmp_path, monkeypatch):
    paths = []
    raw = (ROOT / "examples/environments/support-workflows.json").read_bytes()

    class Community(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append((self.path, self.headers.get("Authorization"), self.headers.get("Cookie")))
            if self.path == "/community/support/v/7/download":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(raw)
            elif self.path == "/community/support/v/8/download":
                self.send_response(302)
                self.send_header("Location", "/community/support/v/7/download")
                self.end_headers()
            else:
                self.send_error(404)

    with ThreadingHTTPServer(("127.0.0.1", 0), Community) as remote:
        worker = Thread(target=remote.serve_forever, daemon=True)
        worker.start()
        origin = f"http://127.0.0.1:{remote.server_port}"
        monkeypatch.setenv("TRIALOOM_COMMUNITY_URL", origin)
        monkeypatch.setenv("TRIALOOM_USER_TOKEN", ALICE)
        try:
            with server(tmp_path) as url:
                command = ("templates", "--url", url, "import-community", "support", "--revision")
                result = invoke(*command, "7")
                assert result.returncode == 0, result.stderr
                data = json.loads(result.stdout)
                assert data["community"] == {"origin": origin, "slug": "support", "revision": 7}
                ref = data["environment"]
                assert ref.startswith("private:")
                saved = api(url, f"/v1/environments/{ref}", ALICE)
                assert saved["name"] == json.loads(raw)["name"]
                assert len(saved["test_points"]) == len(json.loads(raw)["test_points"])
                api(url, f"/v1/environments/{ref}", BOB, expected=404)
                personal = api(url, "/v1/environment-suites", ALICE)["environments"]
                assert (
                    next(e for e in personal if e["environment"] == ref)["community"]
                    == data["community"]
                )
                others = api(url, "/v1/environment-suites", BOB)["environments"]
                assert not any("community" in e for e in others)
                route = "/v1/community/support/v/7/import"
                api(url, route, ALICE, {"name": "edited"}, 409)
                assert api(url, route, ALICE, json.loads(raw))["environment"] == ref
                api(url, "/v1/community/support/v/8", ALICE, expected=502)
                api(url, "/v1/community/support/v/9", ALICE, expected=404)
                assert api(url, "/v1/spaces", ALICE)["spaces"] == []
        finally:
            remote.shutdown()
            worker.join(timeout=5)
    assert paths == [
        (f"/community/support/v/{rev}/download", None, None) for rev in (7, 7, 7, 8, 9)
    ]


@pytest.mark.parametrize("slug,revision", [("bad/path", "1"), ("foo", "01"), ("xyz", "0")])
def test_bad_release_selection_is_rejected_before_connecting(slug, revision):
    result = invoke(
        "templates", "--url", "invalid", "import-community", slug, "--revision", revision
    )
    assert result.returncode == 2
    assert "positive revision" in result.stderr


def test_public_downloads_respect_the_system_proxy_and_exclude_local_traffic(monkeypatch):
    proxy = "http://proxy.example:8128"
    monkeypatch.setattr("urllib.request.getproxies", lambda: {"https": proxy, "http": proxy})
    remote = public_opener("https://community.example")
    assert any(
        isinstance(handler, ProxyHandler) and handler.proxies.get("https") == proxy
        for handler in remote.handlers
    )
    assert not any(isinstance(handler, HTTPCookieProcessor) for handler in remote.handlers)
    for origin in ("http://localhost:8787", "http://127.0.0.1", "https://[::1]"):
        assert not any(isinstance(h, ProxyHandler) for h in public_opener(origin).handlers)
