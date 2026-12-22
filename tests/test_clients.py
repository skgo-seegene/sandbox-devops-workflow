import json
import os
import tempfile
import unittest
from types import SimpleNamespace

from tests.fakes import cfg
from devflow.config import ROOT
from devflow.github import GitHub, GitHubError
from devflow.ticket import AdoTicketSource, MockTicketSource, TicketError, make_ticket_source, repo_from_text, split_repos, work_type_from_text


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

    def test_remove_label(self):
        gh, calls = self.make(lambda c, s: ok(None))
        gh.remove_label(7, "v1.3.0")
        self.assertEqual(calls[0][0], ["gh", "api", "-X", "DELETE", "repos/o/r/issues/7/labels/v1.3.0"])

    def test_compare_status(self):
        gh, _ = self.make(lambda c, s: ok({"status": "behind"}))
        self.assertEqual(gh.compare_status("develop", "abc"), "behind")


class TicketSourceTests(unittest.TestCase):
    def test_work_type_from_text(self):
        self.assertIsNone(work_type_from_text(None))
        self.assertIsNone(work_type_from_text("본문에 표식이 없습니다"))
        # 마크다운
        self.assertEqual(work_type_from_text("#### 작업 유형\n\n**Work Type : bugfix**\n"), "bugfix")
        self.assertEqual(work_type_from_text("Work Type: Feature"), "feature")
        # HTML (리치 텍스트)
        self.assertEqual(work_type_from_text("<div>작업 유형</div><div><b>Work&nbsp;Type : hotfix</b></div>"), "hotfix")
        # 안내 문장 속의 `Work Type` 은 표식이 아니다
        self.assertIsNone(work_type_from_text("> `Work Type` 필드가 **bugfix** 로 지정되어 있습니다."))

    def test_ado_falls_back_to_body_marker(self):
        def http(method, url, headers, body):
            return 200, json.dumps({"fields": {"System.Title": "t", "System.Description": "<div>**Work Type : bugfix**</div>"}})

        t = AdoTicketSource("org", "proj", "pat", cfg(), http=http).get("5")
        self.assertEqual((t.type, t.body_type), ("bugfix", "bugfix"))

    def test_ado_field_wins_over_body_marker(self):
        def http(method, url, headers, body):
            return 200, json.dumps({"fields": {"Custom.WorkType": "feature", "System.Description": "Work Type : bugfix"}})

        t = AdoTicketSource("org", "proj", "pat", cfg(), http=http).get("5")
        self.assertEqual((t.type, t.body_type), ("feature", "bugfix"))

    def test_repo_from_text(self):
        self.assertIsNone(repo_from_text(None))
        self.assertIsNone(repo_from_text("Repository : (repo 이름 입력)"))
        self.assertIsNone(repo_from_text("> 아래 Repository 를 입력하세요"))
        self.assertEqual(repo_from_text("**Repository : account-api**"), "account-api")
        self.assertEqual(repo_from_text("<div>Repository&nbsp;:&nbsp;SG-STAgora/account-api</div>"), "SG-STAgora/account-api")

    def test_repo_line_reads_every_name_on_the_line_only(self):
        self.assertEqual(split_repos(repo_from_text("Repository : a-api, b-web")), ["a-api", "b-web"])
        self.assertEqual(split_repos(repo_from_text("**Repository : a-api** b-web")), ["a-api", "b-web"])
        self.assertEqual(repo_from_text("Repository : a-api (시험)"), "a-api")
        self.assertEqual(repo_from_text("Repository : a-api입니다"), "a-api")
        self.assertIsNone(repo_from_text("Repository : \n\nWork Type : feature"))  # 비워 두면 없음

    def test_ado_repo_from_body_when_field_missing(self):
        def http(method, url, headers, body):
            return 200, json.dumps({"fields": {"System.Description": "<div>Repository : account-api</div>"}})

        t = AdoTicketSource("org", "proj", "pat", cfg(), http=http).get("5")
        self.assertEqual((t.repo, t.body_repo), ("account-api", "account-api"))

    def test_mock_list_pending_reads_sandbox_tickets(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        found = {t.id: t for t in MockTicketSource(os.path.join(root, "mock", "tickets")).list_pending(["Active"])}
        self.assertNotIn("10004", found)  # State=New
        self.assertEqual((found["10011"].repo, found["10011"].type), ("sandbox-devops-workflow", "feature"))
        self.assertEqual((found["10012"].repo, found["10012"].type), ("sandbox-devops-workflow", "bugfix"))

    def test_ado_list_pending_queries_then_fetches(self):
        calls = []

        def http(method, url, headers, body):
            calls.append((method, url, body))
            if "/wiql" in url:
                return 200, json.dumps({"workItems": [{"id": 7}, {"id": 8}]})
            return 200, json.dumps({"value": [
                {"id": 7, "fields": {"System.Description": "Repository : a\nWork Type : feature", "System.State": "Active"}},
                {"id": 8, "fields": {"Custom.WorkType": "bugfix", "Custom.CreatedBranch": "bugfix/AB8"}},
            ]})

        found = AdoTicketSource("org", "proj", "pat", cfg(), http=http).list_pending(["Active"], 14)
        self.assertEqual([(t.id, t.type, t.repo, t.created_branch) for t in found],
                         [("7", "feature", "a", None), ("8", "bugfix", None, "bugfix/AB8")])
        method, url, body = calls[0]
        self.assertEqual(method, "POST")
        self.assertIn("/_apis/wit/wiql?$top=200", url)
        query = json.loads(body)["query"]
        self.assertIn("[System.State] IN ('Active')", query)
        self.assertIn("[System.WorkItemType] = 'ADOWork'", query)
        self.assertIn("@Today - 14", query)
        self.assertNotIn("Custom.", query)  # 없는 필드를 쿼리에 넣지 않는다
        self.assertIn("workitems?ids=7,8", calls[1][1])
        self.assertEqual({c[0] for c in calls}, {"POST", "GET"})  # 읽기만 한다

    def test_ado_list_pending_empty(self):
        src = AdoTicketSource("org", "proj", "pat", cfg(), http=lambda *a: (200, json.dumps({"workItems": []})))
        self.assertEqual(src.list_pending(["Active"], 14), [])

    def test_split_repos(self):
        self.assertEqual(split_repos(None), [])
        self.assertEqual(split_repos(""), [])
        self.assertEqual(split_repos("account-api"), ["account-api"])
        self.assertEqual(split_repos("A-api, org/B-web;C\nA-API"), ["a-api", "b-web", "c"])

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

    def test_ado_comment_goes_to_discussion_once(self):
        calls, existing = [], []

        def http(method, url, headers, body):
            calls.append((method, url, body))
            if method == "GET":
                return 200, json.dumps({"comments": [{"text": t} for t in existing]})
            return 200, "{}"

        src = AdoTicketSource("o", "p", "t", cfg(), http=http, writeback=True)
        self.assertTrue(src.comment("1", "첫 줄 <a>\n둘째 줄"))
        self.assertIn("/_apis/wit/workItems/1/comments", calls[0][1])
        method, url, body = calls[1]
        self.assertEqual(method, "PATCH")
        op = json.loads(body)[0]
        self.assertEqual(op["path"], "/fields/System.History")
        self.assertEqual(op["value"], "첫 줄 &lt;a&gt;<br>둘째 줄")

        existing.append("<div>첫 줄 &lt;a&gt;<br>둘째 줄</div>")  # ADO 가 감싸 돌려줘도 같은 글로 본다
        calls.clear()
        self.assertFalse(src.comment("1", "첫 줄 <a>\n둘째 줄"))
        self.assertEqual([c[0] for c in calls], ["GET"])

    def test_ado_comment_is_opt_in(self):
        calls = []
        src = AdoTicketSource("o", "p", "t", cfg(), http=lambda *a: calls.append(a) or (200, "{}"))
        self.assertFalse(src.comment("1", "x"))
        self.assertEqual(calls, [])

    def test_ado_writeback_is_opt_in(self):
        calls = []
        http = lambda m, u, h, b: (calls.append((m, h, b)) or (200, "{}"))  # noqa: E731
        AdoTicketSource("o", "p", "t", cfg(), http=http).report_branch("1", "feature/AB1", "created")
        self.assertEqual(calls, [])
        # 필드가 없는 프로세스(기본값): writeback 을 켜도 필드는 쓰지 않는다
        AdoTicketSource("o", "p", "t", cfg(), http=http, writeback=True).report_branch("1", "feature/AB1", "created")
        self.assertEqual(calls, [])
        with_fields = cfg()
        with_fields["ado"]["write_fields"] = True
        AdoTicketSource("o", "p", "t", with_fields, http=http, writeback=True).report_branch("1", "feature/AB1", "created")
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
