import json
import os
import tempfile
import unittest

from tests.fakes import FakeGitHub, FakeSource, cfg, pull, ticket
from devflow import create_branch, release_notes, release_start, validate_pr
from devflow.cli import sync_labels
from datetime import datetime, timedelta, timezone

QUIET = lambda *_: None  # noqa: E731


class ValidatePrTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.c = cfg()

    def run_pr(self, mode="warn"):
        return validate_pr.run(self.gh, self.gh.pulls[0]["number"], self.c, mode=mode, out=QUIET)

    def test_pass_posts_nothing(self):
        self.gh.pulls.append(pull(1, "feature/AB1", "develop", "AB#1 제목", ["minor"]))
        self.assertEqual(self.run_pr("enforce"), 0)
        self.assertEqual(self.gh.comments, {})

    def test_warn_mode_never_fails_but_comments(self):
        self.gh.pulls.append(pull(1, "feature/AB1", "main", "제목", []))
        self.assertEqual(self.run_pr("warn"), 0)
        body = self.gh.comments[1][0]["body"]
        self.assertIn("R03", body)
        self.assertIn("경고 모드", body)

    def test_enforce_mode_fails(self):
        self.gh.pulls.append(pull(1, "feature/AB1", "main", "제목", []))
        self.assertEqual(self.run_pr("enforce"), 1)

    def test_comment_is_updated_not_duplicated(self):
        self.gh.pulls.append(pull(1, "feature/AB1", "develop", "제목", ["minor"]))
        self.run_pr()
        self.gh.pulls[0]["title"] = "AB#1 제목"
        self.run_pr()
        self.assertEqual(len(self.gh.comments[1]), 1)
        self.assertIn("✅", self.gh.comments[1][0]["body"])

    def test_release_pr_checks_develop_containment(self):
        self.gh.pulls.append(pull(1, "feature/AB1", "release/v1.3.0", "AB#1 제목", ["minor"], head_sha="s1"))
        self.assertEqual(self.run_pr("enforce"), 1)  # develop 에 없음
        self.gh.contained["develop"] = {"s1"}
        self.assertEqual(self.run_pr("enforce"), 0)

    def test_hotfix_db_gate(self):
        self.gh.pulls.append(pull(1, "hotfix/AB9", "main", "AB#9 긴급", ["patch"]))
        self.gh.files[1] = ["migrations/0002.sql"]
        self.assertEqual(self.run_pr("enforce"), 1)

    def test_auto_assign_label(self):
        self.c["labels"]["auto_assign"] = True
        self.gh.pulls.append(pull(1, "bugfix/AB2", "develop", "AB#2 수정", []))
        self.assertEqual(self.run_pr("enforce"), 0)
        self.assertEqual(self.gh.added_labels, [(1, ["patch"])])


class CreateBranchTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.c = cfg()
        self.src = FakeSource([
            ticket("10001", "OTP", "feature"),
            ticket("10009", "긴급", "hotfix"),
            ticket("10050", "다른 저장소", "feature", repo="other-repo"),
            ticket("10060", "릴리즈 티켓", "release"),
        ])

    def go(self, tickets, **kw):
        kw.setdefault("dry_run", False)
        return create_branch.run(self.gh, self.src, self.c, tickets, out=QUIET, **kw)

    def test_feature_from_develop(self):
        self.assertEqual(self.go("10001"), 0)
        self.assertEqual(self.gh.branches["feature/AB10001"], "sha-develop")
        self.assertEqual(self.src.reported, [("10001", "feature/AB10001", "created")])

    def test_hotfix_from_main(self):
        self.assertEqual(self.go("AB10009"), 0)
        self.assertEqual(self.gh.branches["hotfix/AB10009"], "sha-main")

    def test_dry_run_creates_nothing(self):
        self.assertEqual(self.go("10001", dry_run=True), 0)
        self.assertNotIn("feature/AB10001", self.gh.branches)
        self.assertEqual(self.src.reported, [])

    def test_idempotent(self):
        self.go("10001")
        self.assertEqual(self.go("10001"), 0)
        self.assertEqual(self.gh.branches["feature/AB10001"], "sha-develop")

    def test_errors(self):
        self.assertEqual(self.go("10050"), 1)  # 대상 저장소 불일치
        self.assertEqual(self.go("10060"), 1)  # 작업 유형이 release
        self.assertEqual(self.go("77777"), 1)  # 티켓 없음, 유형 입력 없음
        self.assertEqual(self.go("abc"), 1)
        self.assertEqual(self.go("10001", type_override="bugfix"), 1)  # 티켓과 불일치

    def test_unknown_ticket_with_explicit_type(self):
        self.assertEqual(self.go("77777", type_override="bugfix"), 0)
        self.assertIn("bugfix/AB77777", self.gh.branches)


def seed_release_repo():
    """develop 에 병합된 3개 브랜치 + 병합 안 된 1개."""
    gh = FakeGitHub()
    gh.tags = ["v1.2.3"]
    for tid, kind, label, n in (("10001", "feature", "minor", 1), ("10002", "bugfix", "patch", 2), ("10003", "feature", "major", 3)):
        ref = f"{kind}/AB{tid}"
        gh.branches[ref] = f"sha-{tid}"
        gh.pulls.append(pull(n, ref, "develop", f"AB#{tid} 제목{tid}", [label], state="closed", merged=True))
    gh.branches["feature/AB10004"] = "sha-10004"
    gh.contained["develop"] = {"sha-10001", "sha-10002", "sha-10003"}
    return gh


class ReleaseStartTests(unittest.TestCase):
    def setUp(self):
        self.gh = seed_release_repo()
        self.c = cfg()

    def go(self, tickets, **kw):
        kw.setdefault("dry_run", False)
        return release_start.run(self.gh, self.c, tickets, out=QUIET, **kw)

    def test_candidates_only(self):
        self.assertEqual(self.go("", dry_run=True), 0)
        cands = release_start.list_candidates(self.gh, self.c)
        self.assertEqual(sorted(p["head"]["ref"] for p in cands), ["bugfix/AB10002", "feature/AB10001", "feature/AB10003"])

    def test_candidates_exclude_already_in_main(self):
        self.gh.contained["main"] = {"sha-10001"}
        refs = [p["head"]["ref"] for p in release_start.list_candidates(self.gh, self.c)]
        self.assertNotIn("feature/AB10001", refs)

    def test_version_follows_highest_label(self):
        picked, errs = release_start.resolve_selection(self.gh, self.c, ["10002"])
        self.assertEqual(errs, [])
        self.assertEqual(str(release_start.plan_version(self.gh, self.c, picked)[2]), "v1.2.4")
        picked, _ = release_start.resolve_selection(self.gh, self.c, ["10002", "10001"])
        self.assertEqual(str(release_start.plan_version(self.gh, self.c, picked)[2]), "v1.3.0")
        picked, _ = release_start.resolve_selection(self.gh, self.c, ["10002", "10001", "10003"])
        self.assertEqual(str(release_start.plan_version(self.gh, self.c, picked)[2]), "v2.0.0")

    def test_dry_run_creates_nothing(self):
        self.assertEqual(self.go("10001,10002", dry_run=True), 0)
        self.assertEqual(self.gh.created_pulls, [])
        self.assertFalse([b for b in self.gh.branches if b.startswith("release/")])

    def test_creates_branch_and_prs(self):
        self.assertEqual(self.go("10001,10002"), 0)
        self.assertEqual(self.gh.branches["release/v1.3.0"], "sha-main")
        self.assertEqual([(p["head"], p["base"]) for p in self.gh.created_pulls],
                         [("feature/AB10001", "release/v1.3.0"), ("bugfix/AB10002", "release/v1.3.0")])
        self.assertEqual([l for _, l in self.gh.added_labels], [["minor"], ["patch"]])

    def test_parallel_release_reserves_next_version(self):
        self.go("10001")  # v1.3.0 예약
        self.assertEqual(self.go("10003"), 0)  # major -> v2.0.0
        self.assertIn("release/v2.0.0", self.gh.branches)
        gh2 = seed_release_repo()
        release_start.run(gh2, self.c, "10001", dry_run=False, out=QUIET)
        gh2.branches["feature/AB10005"] = "sha-10005"
        gh2.contained["develop"].add("sha-10005")
        gh2.pulls.append(pull(9, "bugfix/AB10005", "develop", "AB#10005 x", ["patch"], state="closed", merged=True))
        gh2.branches["bugfix/AB10005"] = "sha-10005"
        release_start.run(gh2, self.c, "10005", dry_run=False, out=QUIET)
        self.assertIn("release/v1.3.1", gh2.branches)  # 예약된 v1.3.0 위에서 patch

    def test_rejections(self):
        _, errs = release_start.resolve_selection(self.gh, self.c, ["10004"])  # 병합 안 됨
        self.assertIn("병합된", errs[0])
        self.gh.contained["develop"].discard("sha-10001")
        _, errs = release_start.resolve_selection(self.gh, self.c, ["10001"])  # G7
        self.assertIn("G7", errs[0])
        del self.gh.branches["bugfix/AB10002"]
        _, errs = release_start.resolve_selection(self.gh, self.c, ["10002"])
        self.assertIn("삭제", errs[0])

    def test_label_must_be_single(self):
        self.gh.pulls[0]["labels"] = []
        _, errs = release_start.resolve_selection(self.gh, self.c, ["10001"])
        self.assertIn("Label", errs[0])

    def test_branch_cannot_join_two_releases(self):
        self.go("10001")
        _, errs = release_start.resolve_selection(self.gh, self.c, ["10001"])
        self.assertIn("이미", errs[0])

    def test_plan_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.go("10001", dry_run=True, out_dir=d)
            with open(os.path.join(d, "release_plan.json"), encoding="utf-8") as f:
                plan = json.load(f)
        self.assertEqual(plan["version"], "v1.3.0")


class ReleaseNotesTests(unittest.TestCase):
    def setUp(self):
        self.gh = seed_release_repo()
        self.c = cfg()
        self.src = FakeSource([ticket("10001", "로그인 OTP 인증 추가", "feature"), ticket("10002", "세션 오류 수정", "bugfix")])
        release_start.run(self.gh, self.c, "10001,10002", dry_run=False, out=QUIET)
        self.gh.pulls.append(pull(20, "main", "release/v1.3.0", "sync main", state="open"))
        self.now = datetime(2026, 12, 28, 10, 0, 0, tzinfo=timezone(timedelta(hours=9)))

    def data(self, **kw):
        return release_notes.build_data(self.gh, self.c, self.src, "v1.3.0", "account-api", now=self.now, **kw)

    def test_collects_and_skips_sync(self):
        d = self.data()
        self.assertEqual([(t["id"], t["type"]) for t in d["tickets"]], [("10001", "feature"), ("10002", "bugfix")])
        self.assertEqual(d["skipped_prs"], 1)
        self.assertEqual(d["previous"], "v1.2.3")
        self.assertEqual(d["bump"], "minor")

    def test_notes_format(self):
        text = release_notes.render_notes(self.data(release_ticket="12400", uat_date="2026-12-28"))
        self.assertIn("# Release v1.3.0", text)
        self.assertIn("| Release Ticket | AB#12400 |", text)
        self.assertIn("- AB#10001 로그인 OTP 인증 추가 — account-api (#500)", text)
        self.assertIn("## Hotfix\n- (없음)", text)
        self.assertIn("롤백 대상: account-api v1.2.3", text)
        self.assertIn("변경 티켓 2건 / PR 2건", text)

    def test_manifest_v0_has_no_image_or_digest(self):
        m = release_notes.build_manifest(self.data(build_mode="build-per-env"))
        self.assertEqual(m["manifestVersion"], 0)
        s = m["services"][0]
        self.assertEqual((s["name"], s["version"], s["sourceSha"], s["buildMode"]), ("account-api", "v1.3.0", "sha-main", "build-per-env"))
        self.assertNotIn("digest", s)
        self.assertNotIn("image", s)

    def test_idempotent(self):
        a = release_notes.render_notes(self.data())
        b = release_notes.render_notes(self.data())
        self.assertEqual(a, b)

    def test_files_and_draft(self):
        with tempfile.TemporaryDirectory() as d:
            release_notes.run(self.gh, self.c, self.src, "v1.3.0", service="account-api", out_dir=d, draft=True,
                              out=QUIET, release_id="VP26.12.2")
            self.assertTrue(os.path.isfile(os.path.join(d, "release_VP26.12.2.md")))
            self.assertTrue(os.path.isfile(os.path.join(d, "manifest_VP26.12.2.json")))
            release_notes.run(self.gh, self.c, self.src, "v1.3.0", service="account-api", out_dir=d, draft=True,
                              out=QUIET, release_id="VP26.12.2")
        self.assertEqual(len(self.gh.releases), 1)  # 두 번째는 갱신

    def test_missing_release_branch(self):
        with self.assertRaises(ValueError):
            release_notes.build_data(self.gh, self.c, self.src, "v9.9.9", "x")


class SyncLabelsTests(unittest.TestCase):
    def test_create_update_keep(self):
        gh = FakeGitHub()
        gh.labels["major"] = {"color": "000000", "description": "old"}
        labels = [{"name": "major", "color": "b60205", "description": "m"},
                  {"name": "minor", "color": "0e8a16", "description": "n"}]
        sync_labels(gh, labels, out=QUIET)
        self.assertEqual(gh.labels["major"]["color"], "b60205")
        self.assertIn("minor", gh.labels)
        calls = []
        sync_labels(gh, labels, out=calls.append)
        self.assertEqual(calls, ["유지: major", "유지: minor"])


if __name__ == "__main__":
    unittest.main()
