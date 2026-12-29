"""Tests for skills/session-board/collect.py: classification, states, paging and output."""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "skills" / "session-board" / "collect.py"
spec = importlib.util.spec_from_file_location("session_board_collect", SCRIPT)
collect = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collect)


def result(number=1, title="feat: x", state="closed", login="me", pull=True, **extra):
    raw = {"repository_url": "https://api.github.com/repos/me/app", "number": number,
           "title": title, "state": state, "html_url": "https://github.com/me/app/pull/1",
           "user": {"login": login}, "labels": [], "created_at": "2026-01-01T00:00:00Z",
           "closed_at": None if state == "open" else "2026-01-02T00:00:00Z"}
    if pull:
        raw["pull_request"] = {"merged_at": None}
    return {**raw, **extra}


class ClassifyTests(unittest.TestCase):
    def test_types(self):
        cases = {
            "feat(ui)!: add": "feature", "fix: crash": "bug", "docs: readme": "docs",
            "chore(deps): bump a": "deps", "ci: cache": "chore", "[Feature]: offline": "feature",
            "[some-app] [idea] footer": "request", "[bug] broken": "bug",
            "Fix the crash": "bug", "Add a page": "feature", "Locality page": "other",
            "Budget card: plus or minus": "other",
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(collect.classify(title, [], False), expected)

    def test_label_used_without_prefix_and_bot_is_deps(self):
        self.assertEqual(collect.classify("Offline", ["ready", "enhancement"], False), "feature")
        self.assertEqual(collect.classify("feat: x", [], True), "deps")


class GithubItemTests(unittest.TestCase):
    def test_merged_differs_from_closed_unmerged(self):
        merged = result(pull_request={"merged_at": "2026-01-03T00:00:00Z"})
        self.assertEqual(collect.github_item(merged)["state"], "done")
        self.assertEqual(collect.github_item(merged)["ended"], "2026-01-03T00:00:00Z")
        self.assertEqual(collect.github_item(result())["state"], "dropped")

    def test_open_draft_and_issue_states(self):
        self.assertEqual(collect.github_item(result(state="open"))["state"], "open")
        self.assertEqual(collect.github_item(result(state="open", draft=True))["state"], "draft")
        done = result(pull=False, state_reason="completed")
        declined = result(pull=False, state_reason="not_planned")
        self.assertEqual(collect.github_item(done)["state"], "done")
        self.assertEqual(collect.github_item(declined)["state"], "dropped")


class SearchTests(unittest.TestCase):
    def test_splits_past_the_cap_and_loses_nothing(self):
        start = date(2026, 1, 1)
        days = [start + timedelta(days=n % 10) for n in range(1500)]

        def search(query, page):
            low, high = query.rsplit("created:", 1)[1].split("..")
            hits = [n for n, day in enumerate(days) if low <= day.isoformat() <= high]
            return {"total_count": len(hits), "items": hits[(page - 1) * 100:page * 100]}

        found = collect.search_all("q", start, date(2026, 1, 10), search)
        self.assertEqual(sorted(found), list(range(1500)))

    def test_incomplete_results_are_an_error(self):
        def search(query, page):
            return {"total_count": 1, "items": [1], "incomplete_results": True}

        with self.assertRaises(collect.CollectError):
            collect.search_all("q", date(2026, 1, 1), date(2026, 1, 2), search)


class DeployTests(unittest.TestCase):
    def test_vercel_answer(self):
        payload = {"result": {"deployments": {"pagination": {}, "deployments": [{
            "id": "d1", "name": "web", "url": "web-1.example.app", "created": 1767225600000,
            "state": "ERROR", "target": "production", "inspectorUrl": "https://example.com/d1",
            "meta": {"githubRepo": "app",
                     "githubCommitMessage": "Merge pull request #1 from me/x\n\nfeat: y"}}]}}}
        item = collect.vercel_items(payload)[0]
        self.assertEqual((item["app"], item["state"], item["title"]), ("app", "failed", "feat: y"))
        self.assertEqual(item["created"], "2026-01-01T00:00:00Z")
        self.assertTrue(item["production"])

    def test_render_superseded_deploy_counts_as_done(self):
        payload = [{"service": "api", "repo": "https://github.com/me/app", "deploys": [
            {"id": "a", "status": "deactivated", "createdAt": "2026-01-01T00:00:00Z"},
            {"id": "b", "status": "build_failed", "createdAt": "2026-01-02T00:00:00Z"},
            {"id": "c", "status": "build_in_progress", "createdAt": "2026-01-03T00:00:00Z"}]}]
        states = [item["state"] for item in collect.render_items(payload)]
        self.assertEqual(states, ["done", "failed", "open"])


class SessionTests(unittest.TestCase):
    def test_link_in_the_pull_request_wins_over_its_branch(self):
        body = "Work\n\nhttps://claude.ai/code/session_01Body"
        items = [collect.github_item(result(1, body=body, html_url="https://x/1")),
                 collect.github_item(result(2, body=None, html_url="https://x/2"))]
        queries = []

        def search(query, page):
            queries.append(query)
            return {"items": [result(1, html_url="https://x/1"), result(2, html_url="https://x/2"),
                              result(3, html_url="https://x/3")]}

        sessions = [{"id": "session_01Branch", "title": "T", "updated": "2026-01-01T00:00:00Z",
                     "state": "waiting", "note": "Merge?", "apps": ["APP"], "branches": ["claude/x", "main"]}]
        shown = collect.link_sessions(items, sessions, ["me"], search)
        self.assertEqual([item["session"] for item in items], ["session_01Body", "session_01Branch"])
        self.assertEqual(queries, ["user:me is:pr head:claude/x"])
        self.assertEqual(shown[0]["apps"], ["app"])
        self.assertEqual((shown[0]["state"], shown[0]["note"]), ("waiting", "Merge?"))

    def test_an_unknown_state_is_refused(self):
        bad = [{"id": "session_1", "title": "T", "updated": "2026-01-01T00:00:00Z", "state": "idle"}]
        with self.assertRaises(collect.CollectError):
            collect.link_sessions([], bad, [], lambda query, page: {"items": []})

    def test_a_malformed_session_id_is_refused(self):
        bad = [{"id": "x/../y", "title": "T", "updated": "2026-01-01T00:00:00Z"}]
        with self.assertRaises(collect.CollectError):
            collect.link_sessions([], bad, [], lambda query, page: {"items": []})


class OutputTests(unittest.TestCase):
    def test_deduplicates_and_sorts_newest_first(self):
        def search(query, page):
            items = [result(1), result(2, closed_at="2026-02-01T00:00:00Z")]
            return {"total_count": 2, "items": items}

        args = argparse.Namespace(owner=["me", "me"], since=date(2026, 1, 1), vercel=[],
                                  render=[], errors=[])
        self.assertEqual([item["number"] for item in collect.collect(args, search)], [2, 1])

    def test_header_names_the_sources_and_bad_input_writes_nothing(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            errors, output = Path(folder, "errors.json"), Path(folder, "data.json")
            errors.write_text("not json", encoding="utf-8")
            command = ["--errors", str(errors), "--output", str(output)]
            self.assertEqual(collect.main(command), 1)
            self.assertFalse(output.exists())
            errors.write_text('[{"app": "a", "title": "Boom", "last": "2026-01-01T00:00:00Z"}]',
                              encoding="utf-8")
            self.assertEqual(collect.main(command), 0)
            header, item = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(header["sources"], ["errors"])
            self.assertEqual(item["kind"], "error")


if __name__ == "__main__":
    unittest.main()
