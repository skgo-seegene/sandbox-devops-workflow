import json
import os
import tempfile
import unittest
from types import SimpleNamespace

from tests.fakes import cfg
from devflow.config import ROOT
from devflow.github import GitHub, GitHubError
from devflow.ticket import AdoTicketSource, MockTicketSource, TicketError, make_ticket_source


def ok(data):
    return SimpleNamespace(returncode=0, stdout=json.dumps(data), stderr="")


def fail(msg):
    return SimpleNamespace(returncode=1, stdout="", stderr=msg)


class GitHubClientTests(unittest.TestCase):
    def make(self, responder):
        calls = []

        def runner(cmd, stdin):
            calls.append((cmd, stdin))
            return responder(cmd, stdin)

        return GitHub("o/r", runner=runner), calls

    def test_requires_owner_slash_name(self):
        with self.assertRaises(ValueError):
            GitHub("justname")

    def test_get_branch_sha_and_missing(self):
        gh, calls = self.make(lambda c, s: ok({"object": {"sha": "abc"}}))
        self.assertEqual(gh.get_branch_sha("feature/AB1"), "abc")
        self.assertEqual(calls[0][0], ["gh", "api", "-X", "GET", "repos/o/r/git/ref/heads/feature/AB1"])
        gh, _ = self.make(lambda c, s: fail("gh: Not Found (HTTP 404)"))
        self.assertIsNone(gh.get_branch_sha("nope"))

    def test_other_errors_raise(self):
        gh, _ = self.make(lambda c, s: fail("gh: Forbidden (HTTP 403)"))
        with self.assertRaises(GitHubError) as cm:
            gh.get_branch_sha("x")
        self.assertEqual(cm.exception.status, 403)

    def test_paginate_flattens_slurped_pages(self):
        gh, calls = self.make(lambda c, s: ok([[{"ref": "refs/heads/release/v1.0.0"}], [{"ref": "refs/heads/release/v1.1.0"}]]))
        self.assertEqual(gh.list_branches("release/"), ["release/v1.0.0", "release/v1.1.0"])
        self.assertIn("--slurp", calls[0][0])

    def test_tags(self):
        gh, _ = self.make(lambda c, s: ok([[{"ref": "refs/tags/v1.2.3"}]]))
        self.assertEqual(gh.list_tags(), ["v1.2.3"])

    def test_body_goes_through_stdin(self):
        gh, calls = self.make(lambda c, s: ok({"number": 7}))
        gh.create_pull("feature/AB1", "develop", "AB#1 \"따옴표\" 제목", "본문\n줄바꿈")
        cmd, stdin = calls[0]
        self.assertEqual(cmd[-2:], ["--input", "-"])
        self.assertEqual(json.loads(stdin)["title"], 'AB#1 "따옴표" 제목')

    def test_compare_status(self):
        gh, _ = self.make(lambda c, s: ok({"status": "behind"}))
        self.assertEqual(gh.compare_status("develop", "abc"), "behind")


class TicketSourceTests(unittest.TestCase):
    def test_mock_reads_sample_files(self):
        src = MockTicketSource(os.path.join(ROOT, "mock", "tickets"))
        t = src.get("AB10001")
        self.assertEqual((t.id, t.type), ("10001", "feature"))
        self.assertEqual(src.get("10009").type, "hotfix")
        self.assertIsNone(src.get("99999"))
        with self.assertRaises(TicketError):
            src.get("abc")

    def test_ado_get_maps_fields(self):
        seen = {}

        def http(method, url, headers, body):
            seen.update(method=method, url=url, headers=headers)
            return 200, json.dumps({"fields": {"System.Title": "제목", "System.State": "Active",
                                               "Custom.WorkType": "Feature", "Custom.TargetRepository": "account-api"}})

        src = AdoTicketSource("org", "proj", "pat", cfg(), http=http)
        t = src.get("AB#123")
        self.assertEqual((t.title, t.type, t.repo, t.state), ("제목", "feature", "account-api", "Active"))
        self.assertTrue(seen["url"].startswith("https://dev.azure.com/org/proj/_apis/wit/workitems/123?api-version="))
        self.assertTrue(seen["headers"]["Authorization"].startswith("Basic "))

    def test_ado_not_found_and_error(self):
        src = AdoTicketSource("o", "p", "t", cfg(), http=lambda *a: (404, ""))
        self.assertIsNone(src.get("1"))
        src = AdoTicketSource("o", "p", "t", cfg(), http=lambda *a: (401, ""))
        with self.assertRaises(TicketError):
            src.get("1")

    def test_ado_writeback_is_opt_in(self):
        calls = []
        http = lambda m, u, h, b: (calls.append((m, h, b)) or (200, "{}"))  # noqa: E731
        AdoTicketSource("o", "p", "t", cfg(), http=http).report_branch("1", "feature/AB1", "created")
        self.assertEqual(calls, [])
        AdoTicketSource("o", "p", "t", cfg(), http=http, writeback=True).report_branch("1", "feature/AB1", "created")
        method, headers, body = calls[0]
        self.assertEqual(method, "PATCH")
        self.assertEqual(headers["Content-Type"], "application/json-patch+json")
        self.assertIn("Custom.CreatedBranch", body.decode())

    def test_ado_requires_credentials(self):
        with self.assertRaises(TicketError):
            AdoTicketSource("", "p", "t", cfg())

    def test_factory(self):
        self.assertEqual(make_ticket_source(cfg(), ROOT, env={}).mode, "mock")
        self.assertEqual(make_ticket_source(cfg(), ROOT, env={"TICKET_MODE": "live", "ADO_ORG": "o", "ADO_PROJECT": "p", "ADO_PAT": "t"}).mode, "live")
        with self.assertRaises(TicketError):
            make_ticket_source(cfg(), ROOT, env={"TICKET_MODE": "x"})
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(make_ticket_source(cfg(), ROOT, env={"MOCK_TICKET_DIR": d}).directory, d)


if __name__ == "__main__":
    unittest.main()
