import json
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from test_cli import invoke
from test_remote import ALICE, BOB, ROOT, api, server


class Browser:
    def __init__(self, url):
        self.url = url
        self.cookies = CookieJar()
        self.client = build_opener(ProxyHandler({}), HTTPCookieProcessor(self.cookies))
        self.account = None
        self.set_cookie = None

    def call(self, route, body=None, *, expected=200, origin=True, extra=None):
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = self.url if origin is True else origin
        if self.account is not None:
            headers["X-Trialoom-Account"] = self.account["id"]
        headers.update(extra or {})
        request = Request(
            self.url + route,
            headers=headers,
            data=None if body is None else json.dumps(body).encode(),
        )
        try:
            reply = self.client.open(request, timeout=10)
        except HTTPError as error:
            reply = error
        with reply:
            data = json.load(reply)
            self.set_cookie = reply.headers.get("Set-Cookie")
            assert reply.status == expected, data
            return data

    def login(self, name, key):
        self.account = self.call("/v1/session/login", {"name": name, "access_key": key})["account"]
        return self.account


def cli(*args, status=0):
    completed = invoke(*args)
    assert completed.returncode == status, completed.stderr
    return json.loads(completed.stdout if not status else completed.stderr)


def test_local_mode_keeps_the_local_workspace_and_checks_the_browser_origin(tmp_path, monkeypatch):
    monkeypatch.delenv("TRIALOOM_USER_TOKEN", raising=False)
    with server(tmp_path, accounts={"local": ALICE}) as url:
        browser = Browser(url)
        ref = api(url, "/v1/environments", ALICE, ticket(), 201)["environment"]
        saved = api(url, f"/v1/environments/{ref}", ALICE)
        assert browser.call("/v1/session") == {"account": None, "local_login": False}
        browser.call("/v1/session/local", {}, expected=403)
        missing = cli("account", "--url", url, "whoami", status=2)
        assert "TRIALOOM_USER_TOKEN" in missing["message"]
    with server(tmp_path, "--local", accounts={"local": ALICE}) as url:
        browser = Browser(url)
        assert browser.call("/v1/session") == {"account": None, "local_login": True}
        browser.call("/v1/session/local", {}, origin="https://example.test", expected=403)
        browser.call("/v1/session/local", {}, origin=False, expected=403)
        browser.call(
            "/v1/session/local",
            {},
            origin="http://example.test",
            extra={"Host": "example.test"},
            expected=403,
        )
        result = browser.call("/v1/session/local", {})
        browser.account = result["account"]
        assert browser.account["name"] == "local" and not browser.account["administrator"]
        assert all(
            flag in browser.set_cookie for flag in ("HttpOnly", "SameSite=Strict", "Path=/v1/")
        )
        cookie = next(iter(browser.cookies)).value
        assert ALICE not in json.dumps(result) and cookie not in json.dumps(result)
        assert browser.call(f"/v1/environments/{ref}") == saved
        assert cli("account", "--url", url, "whoami")["account"] == browser.account
        assert cli("templates", "--url", url, "show", ref) == saved
        connection = tmp_path / "suite.json"
        suite = cli("suite-connect", "--url", url, "--environment", ref, "--output", connection)
        assert json.loads(connection.read_text())["suite_id"] == suite["suite_id"]
        assert (
            browser.call(f"/v1/suites/{suite['suite_id']}/result")["suite_id"] == suite["suite_id"]
        )
        assert browser.call("/v1/session")["account"] == browser.account
        manager = cli("account", "--url", url, "list", status=2)
        assert "403" in manager["message"]
        with monkeypatch.context() as patch:
            patch.setenv("TRIALOOM_USER_TOKEN", "invalid-access-key")
            invalid = cli("account", "--url", url, "whoami", status=2)
            assert "401" in invalid["message"]
        api(url, "/v1/environments", cookie, expected=403)
        browser.call("/v1/accounts", expected=403)
        browser.call("/v1/session/logout", {})
        assert "Max-Age=0" in browser.set_cookie
        assert browser.call("/v1/session")["account"] is None
        browser.call("/v1/environments", expected=401)


def ticket():
    return json.loads(
        (ROOT / "examples/environments/ticket-triage.json").read_text(encoding="utf-8")
    )


def test_team_sign_in_keeps_account_switches_and_writes_scoped(tmp_path):
    with server(tmp_path, "--admin", "alice") as url:
        browser = Browser(url)
        browser.call("/v1/accounts", expected=401)
        browser.call("/v1/session/login", {"name": "bob", "access_key": ALICE}, expected=401)
        alice = browser.login("alice", ALICE)
        assert alice["administrator"]
        assert browser.call("/v1/session")["account"] == alice
        browser.call(
            "/v1/accounts", {"action": "create", "name": "charlie"}, expected=403, origin=False
        )
        browser.call("/v1/accounts", {"action": "disable", "name": "alice"}, expected=409)
        first_cookie = next(iter(browser.cookies))
        bob = browser.login("bob", BOB)
        assert not bob["administrator"] and bob["id"] != alice["id"]
        stale = {"X-Trialoom-Account": alice["id"]}
        browser.call("/v1/environments", ticket(), extra=stale, expected=401)
        browser.call("/v1/session/logout", {}, extra=stale, expected=401)
        browser.call("/v1/accounts", expected=403)
        old_browser = Browser(url)
        old_browser.call(
            "/v1/environments",
            extra={
                "Cookie": f"{first_cookie.name}={first_cookie.value}",
                "X-Trialoom-Account": alice["id"],
            },
            expected=401,
        )
        assert browser.call("/v1/session")["account"] == bob


def test_admin_changes_revoke_credentials_and_keep_owned_results(tmp_path, monkeypatch):
    with server(tmp_path, "--admin", "alice") as url:
        admin, member = Browser(url), Browser(url)
        alice = admin.login("alice", ALICE)
        monkeypatch.setenv("TRIALOOM_USER_TOKEN", ALICE)
        assert cli("account", "--url", url, "whoami")["account"] == alice
        assert cli("account", "--url", url, "list") == admin.call("/v1/accounts")
        created = cli("account", "--url", url, "create", "客服同事")
        key = created["access_key"]
        name = created["account"]["name"]
        assert key not in json.dumps(admin.call("/v1/accounts"))
        assert member.login(name, key) == created["account"]
        with monkeypatch.context() as patch:
            patch.setenv("TRIALOOM_USER_TOKEN", key)
            assert cli("account", "--url", url, "whoami")["account"] == created["account"]
            denied = cli("account", "--url", url, "list", status=2)
            assert "403" in denied["message"]
        ref = member.call("/v1/environments", ticket(), expected=201)["environment"]
        saved = member.call(f"/v1/environments/{ref}")
        admin.call(f"/v1/environments/{ref}", expected=404)

        suite = api(url, "/v1/suites", key, {"environment": ref}, 201)
        route = f"/v1/suites/{suite['suite_id']}"
        point = api(url, route + "/next", suite["agent_token"], {})
        space = "/v1/spaces/" + point["space_id"]
        api(
            url,
            space + "/call",
            point["agent_token"],
            {"tool": "assign_queue", "arguments": {"value": "billing"}},
        )
        api(
            url,
            space + "/finish",
            point["agent_token"],
            {"status": "completed", "explanation": "Routed"},
        )
        assert api(url, route + "/next", suite["agent_token"], {})["status"] == "FINISHED"
        report = member.call(route + "/result")
        assert report["summary"]["decision"] == "MET"

        pending = api(url, "/v1/suites", key, {"environment": ref}, 201)
        pending_route = f"/v1/suites/{pending['suite_id']}/next"
        disabled = cli("account", "--url", url, "disable", name)
        assert not disabled["account"]["enabled"]
        member.call(route + "/result", expected=401)
        api(url, route + "/result", key, expected=403)
        api(url, pending_route, pending["agent_token"], {}, 403)
        rotated = cli("account", "--url", url, "reset-key", name)
        assert rotated["access_key"] != key and not rotated["account"]["enabled"]
        admin.call("/v1/accounts", {"action": "rotate", "name": "bob"})
        assert key.encode() not in (tmp_path / "data" / "accounts.sqlite3").read_bytes()

    with server(tmp_path, "--admin", "alice") as url:
        admin, member = Browser(url), Browser(url)
        admin.login("alice", ALICE)
        assert any(
            account["name"] == name and not account["enabled"]
            for account in admin.call("/v1/accounts")["accounts"]
        )
        api(url, "/v1/environments", BOB, expected=403)
        member.call(
            "/v1/session/login", {"name": name, "access_key": rotated["access_key"]}, expected=401
        )
        cli("account", "--url", url, "enable", name)
        member.call("/v1/session/login", {"name": name, "access_key": key}, expected=401)
        assert member.login(name, rotated["access_key"])["id"] == created["account"]["id"]
        assert member.call(route + "/result") == report
        assert member.call(f"/v1/environments/{ref}") == saved
