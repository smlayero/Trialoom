import sqlite3
from contextlib import closing

from test_remote import ALICE, BOB, api, server, start

HISTORY = "/v1/suites/history"
STANDALONE = "/v1/spaces?standalone=1&limit=1"


def new_suite(url, token):
    return api(url, "/v1/suites", token, {"environment": "support"}, 201)


def test_history_cursor_scopes_order_and_legacy_response(tmp_path):
    with server(tmp_path) as url:
        older = new_suite(url, ALICE)["suite_id"]
        api(url, f"/v1/suites/{older}/cancel", ALICE, {})
        foreign = new_suite(url, BOB)["suite_id"]
        current = new_suite(url, ALICE)
        newer = current["suite_id"]
        first = api(url, HISTORY + "?limit=1", ALICE)
        assert first["next_cursor"] == newer
        assert [s["suite_id"] for s in first["suites"]] == [newer]
        assert first["suites"][0]["status"] == "RUNNING"
        api(url, f"/v1/suites/{newer}/cancel", ALICE, {})
        latest = new_suite(url, ALICE)["suite_id"]
        second = api(url, HISTORY + "?limit=1&after=" + newer, ALICE)
        assert second["next_cursor"] is None
        assert [s["suite_id"] for s in second["suites"]] == [older]
        rows = api(url, HISTORY + "?limit=3", ALICE)
        assert [s["suite_id"] for s in rows["suites"]] == [latest, newer, older]
        assert all("test_points" not in row for row in rows["suites"])
        assert api(url, HISTORY, ALICE) == {
            "suites": sorted(rows["suites"], key=lambda row: row["suite_id"])
        }
        for query in ("limit=101", "limit=1&limit=2", "after=", "after=" + foreign, "standalone=1"):
            api(url, HISTORY + "?" + query, ALICE, expected=400)
        api(url, HISTORY + "?limit=1", current["agent_token"], expected=403)


def test_standalone_listing_excludes_unloaded_suites_and_migrates_old_data(tmp_path):
    with server(tmp_path) as url:
        suite = new_suite(url, ALICE)
        route = "/v1/suites/" + suite["suite_id"]
        child = api(url, route + "/next", suite["agent_token"], {})["space_id"]
        assert api(url, STANDALONE, ALICE) == {"spaces": [], "next_cursor": None}
        api(url, route + "/cancel", ALICE, {})
        independent = []
        for _ in range(2):
            path, _ = start(url, ALICE)
            independent.append(path.rsplit("/", 1)[-1])
            api(url, path + "/cancel", ALICE, {})
        new_suite(url, ALICE)
        assert api(url, HISTORY + "?limit=1", ALICE)["suites"][0]["space_ids"] == []
        assert {s["space_id"] for s in api(url, "/v1/spaces", ALICE)["spaces"]} == {
            child,
            *independent,
        }
        api(url, "/v1/spaces?standalone=0", ALICE, expected=400)
        api(url, "/v1/spaces?standalone=1&standalone=1", ALICE, expected=400)
        assert api(url, STANDALONE, BOB)["spaces"] == []
        check_pages(url, independent)

    # Simulate an installation from before the suite membership index.
    with closing(sqlite3.connect(tmp_path / "data" / "suites.sqlite3")) as db, db:
        db.execute("DROP TABLE suite_spaces")
    with server(tmp_path) as url:
        check_pages(url, independent)


def check_pages(url, independent):
    first = api(url, STANDALONE, ALICE)
    assert first["next_cursor"] == min(independent)
    second = api(url, STANDALONE + "&after=" + first["next_cursor"], ALICE)
    assert second["next_cursor"] is None
    assert [s["space_id"] for s in first["spaces"] + second["spaces"]] == sorted(independent)
