import json
import os
import tempfile
import unittest

from tests.fakes import FakeGitHub, FakeSource, cfg, pull, ticket
from devflow import create_branch, release_notes, release_start, validate_pr
from devflow.cli import sync_labels
from devflow.github import GitHubError
from devflow.ticket import Ticket, TicketError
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
        self.gh.pulls.append(pull(1, "feature/AB1", "release", "AB#1 제목", ["minor"], head_sha="s1"))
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
            ticket("10051", "여러 저장소", "feature", repo="sandbox-account-api, other-repo"),
            ticket("10054", "org 표기", "feature", repo="SG-Org/Sandbox-Account-Api"),
            ticket("10055", "다른 저장소", "feature", repo="other-repo"),
            Ticket(id="10056", title="repo 본문 입력", type="feature", repo="sandbox-account-api", body_repo="sandbox-account-api"),
            Ticket(id="10057", title="repo 필드와 본문 충돌", type="feature", repo="sandbox-account-api", body_repo="other-repo"),
            Ticket(id="10052", title="필드와 본문 충돌", type="feature", repo="sandbox-account-api", body_type="bugfix"),
            Ticket(id="10053", title="본문 표식만", type="bugfix", repo="sandbox-account-api", body_type="bugfix"),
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

    def test_field_and_body_type_conflict(self):
        self.assertEqual(self.go("10052"), 1)
        self.assertNotIn("feature/AB10052", self.gh.branches)

    def test_type_from_body_marker(self):
        self.assertEqual(self.go("10053"), 0)
        self.assertIn("bugfix/AB10053", self.gh.branches)

    def test_ticket_with_several_repositories_is_rejected(self):
        # 한 티켓에는 repo 1개만. 여러 개를 적으면 만들지 않는다
        self.assertEqual(self.go("10051"), 1)
        self.assertNotIn("feature/AB10051", self.gh.branches)

    def test_repo_name_is_case_and_org_insensitive(self):
        self.assertEqual(self.go("10054"), 0)
        self.assertIn("feature/AB10054", self.gh.branches)

    def test_other_repository_is_rejected(self):
        self.assertEqual(self.go("10055"), 1)
        self.assertNotIn("feature/AB10055", self.gh.branches)

    def test_repo_body_and_field_agree(self):
        self.assertEqual(self.go("10056"), 0)

    def test_repo_body_and_field_conflict(self):
        self.assertEqual(self.go("10057"), 1)
        self.assertNotIn("feature/AB10057", self.gh.branches)

    def test_unknown_ticket_with_explicit_type(self):
        self.assertEqual(self.go("77777", type_override="bugfix"), 0)
        self.assertIn("bugfix/AB77777", self.gh.branches)


def seed_release_repo():
    """develop 에 병합된 3개 브랜치 + 병합 안 된 1개. release 는 아직 없음."""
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

    def expected(self, ids, mode="start"):
        batch = release_start.current_batch(self.gh, self.c) if mode == "add" else []
        picked, errs = release_start.resolve_selection(self.gh, self.c, ids, batch)
        self.assertEqual(errs, [])
        labels = [p["label"] for p in picked] + (release_start.batch_labels(batch, self.c) if mode == "add" else [])
        return str(release_start.expected_version(self.gh, self.c, labels)[2])

    def test_candidates_only(self):
        self.assertEqual(self.go("", dry_run=True), 0)
        refs = [p["head"]["ref"] for p in release_start.list_candidates(self.gh, self.c)]
        self.assertEqual(sorted(refs), ["bugfix/AB10002", "feature/AB10001", "feature/AB10003"])

    def test_candidates_exclude_already_in_main(self):
        self.gh.contained["main"] = {"sha-10001"}
        refs = [p["head"]["ref"] for p in release_start.list_candidates(self.gh, self.c)]
        self.assertNotIn("feature/AB10001", refs)

    def test_expected_version_follows_highest_label(self):
        self.assertEqual(self.expected(["10002"]), "v1.2.4")
        self.assertEqual(self.expected(["10002", "10001"]), "v1.3.0")
        self.assertEqual(self.expected(["10002", "10001", "10003"]), "v2.0.0")

    def test_dry_run_creates_nothing(self):
        self.assertEqual(self.go("10001,10002", dry_run=True), 0)
        self.assertEqual(self.gh.created_pulls, [])
        self.assertNotIn("release", self.gh.branches)

    def test_start_creates_release_from_main_and_prs(self):
        self.assertEqual(self.go("10001,10002"), 0)
        self.assertEqual(self.gh.branches["release"], "sha-main")
        self.assertEqual([(p["head"], p["base"]) for p in self.gh.created_pulls],
                         [("feature/AB10001", "release"), ("bugfix/AB10002", "release")])
        copied = [l for _, l in self.gh.added_labels if l[0] in ("major", "minor", "patch")]
        self.assertEqual(copied, [["minor"], ["patch"]])  # 원본 PR 의 Label 복사
        self.assertFalse([b for b in self.gh.branches if b.startswith("release/")])  # 버전별 브랜치는 만들지 않음

    def pr_labels(self, number):
        return sorted(l["name"] for l in self.gh.get_pull(number)["labels"])

    def test_expected_version_is_marked_with_label_and_comment(self):
        self.go("10001,10002")
        for n in (500, 501):
            self.assertIn("v1.3.0", self.pr_labels(n))
            self.assertIn("예상 버전: v1.3.0", self.gh.comments[n][0]["body"])
        self.assertEqual(self.pr_labels(500), ["minor", "v1.3.0"])  # 증가 유형 Label 은 그대로

    def test_marks_follow_the_batch_when_adding(self):
        self.go("10002")  # 예상 v1.2.4
        self.assertEqual(self.pr_labels(500), ["patch", "v1.2.4"])
        self.go("10001", mode="add")  # minor 추가 -> v1.3.0
        for n in (500, 501):
            labels = self.pr_labels(n)
            self.assertIn("v1.3.0", labels)
            self.assertNotIn("v1.2.4", labels)
            self.assertEqual(len(self.gh.comments[n]), 1)  # 코멘트는 갱신, 중복 없음
            self.assertIn("예상 버전: v1.3.0", self.gh.comments[n][0]["body"])

    def test_dry_run_marks_nothing(self):
        self.go("10001", dry_run=True)
        self.assertEqual(self.gh.comments, {})

    def test_start_is_refused_while_release_is_busy(self):
        self.go("10001")
        self.assertFalse(release_start.release_state(self.gh, self.c)["idle"])
        self.assertEqual(self.go("10002"), 1)
        self.assertEqual(len(self.gh.created_pulls), 1)

    def test_add_requires_a_batch_in_progress(self):
        self.assertEqual(self.go("10001", mode="add"), 1)

    def test_add_extends_batch_and_raises_expected_version(self):
        self.go("10002")  # patch 묶음 -> 예상 v1.2.4
        self.assertEqual(self.expected(["10001"], mode="add"), "v1.3.0")  # 묶음에 minor 추가
        self.assertEqual(self.go("10001", mode="add"), 0)
        self.assertEqual(self.expected(["10003"], mode="add"), "v2.0.0")
        self.assertEqual(len(self.gh.created_pulls), 2)

    def test_release_becomes_idle_after_merge_to_main_and_resets(self):
        self.go("10001")
        # 묶음이 main 에 병합됨: main 이 앞서가고 release·작업 브랜치가 main 에 포함
        self.gh.branches["main"] = "sha-main2"
        self.gh.contained["main"] = {"sha-main", "sha-10001"}
        for p in self.gh.pulls:
            if p["base"]["ref"] == "release":
                p["state"], p["merged_at"] = "closed", "2026-12-20T00:00:00Z"
        self.assertTrue(release_start.release_state(self.gh, self.c)["idle"])
        self.assertEqual(release_start.current_batch(self.gh, self.c), [])
        self.gh.contained["develop"].add("sha-10002")
        self.assertEqual(self.go("10002"), 0)
        self.assertEqual(self.gh.branches["release"], "sha-main2")  # main 으로 빨리감기

    def test_rejections(self):
        batch = []
        _, errs = release_start.resolve_selection(self.gh, self.c, ["10004"], batch)  # 병합 안 됨
        self.assertIn("병합된", errs[0])
        self.gh.contained["develop"].discard("sha-10001")
        _, errs = release_start.resolve_selection(self.gh, self.c, ["10001"], batch)  # G7
        self.assertIn("G7", errs[0])
        del self.gh.branches["bugfix/AB10002"]
        _, errs = release_start.resolve_selection(self.gh, self.c, ["10002"], batch)
        self.assertIn("삭제", errs[0])
        self.gh.contained["main"] = {"sha-10003"}
        _, errs = release_start.resolve_selection(self.gh, self.c, ["10003"], batch)
        self.assertIn("main", errs[0])

    def test_label_must_be_single(self):
        self.gh.pulls[0]["labels"] = []
        _, errs = release_start.resolve_selection(self.gh, self.c, ["10001"], [])
        self.assertIn("Label", errs[0])

    def test_branch_cannot_be_added_twice(self):
        self.go("10001")
        _, errs = release_start.resolve_selection(self.gh, self.c, ["10001"], release_start.current_batch(self.gh, self.c))
        self.assertIn("이미", errs[0])

    def test_plan_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.go("10001", dry_run=True, out_dir=d)
            with open(os.path.join(d, "release_plan.json"), encoding="utf-8") as f:
                plan = json.load(f)
        self.assertEqual(plan["expected_version"], "v1.3.0")
        self.assertEqual(plan["release_branch"], "release")


class ReleaseNotesTests(unittest.TestCase):
    def setUp(self):
        self.gh = seed_release_repo()
        self.c = cfg()
        self.src = FakeSource([ticket("10001", "로그인 OTP 인증 추가", "feature"), ticket("10002", "세션 오류 수정", "bugfix")])
        release_start.run(self.gh, self.c, "10001,10002", dry_run=False, out=QUIET)
        self.gh.pulls.append(pull(20, "main", "release", "sync main", state="open"))  # 동기화 PR 은 제외돼야 함
        self.now = datetime(2026, 12, 28, 10, 0, 0, tzinfo=timezone(timedelta(hours=9)))

    def data(self, **kw):
        return release_notes.build_data(self.gh, self.c, self.src, now=self.now, service="account-api", **kw)

    def test_collects_current_batch_only(self):
        d = self.data()
        self.assertEqual([(t["id"], t["type"]) for t in d["tickets"]], [("10001", "feature"), ("10002", "bugfix")])
        self.assertEqual((d["version"], d["previous"], d["bump"], d["version_confirmed"]), ("v1.3.0", "v1.2.3", "minor", False))

    def test_explicit_version(self):
        self.assertEqual(self.data(version="v2.0.0")["bump"], "major")

    def test_notes_format(self):
        text = release_notes.render_notes(self.data(release_ticket="12400", uat_date="2026-12-28"))
        self.assertIn("# Release v1.3.0", text)
        self.assertIn("| Release Ticket | AB#12400 |", text)
        self.assertIn("v1.3.0 (예정)", text)
        self.assertIn("- AB#10001 로그인 OTP 인증 추가 — account-api (#500)", text)
        self.assertIn("## Hotfix\n- (없음)", text)
        self.assertIn("롤백 대상: account-api v1.2.3", text)
        self.assertIn("변경 티켓 2건 / PR 2건", text)

    def test_confirmed_version_has_no_pending_mark(self):
        self.gh.tags.append("v1.3.0")
        text = release_notes.render_notes(self.data(version="v1.3.0"))
        self.assertNotIn("(예정)", text)

    def test_manifest_v0_has_no_image_or_digest(self):
        m = release_notes.build_manifest(self.data(build_mode="build-per-env"))
        self.assertEqual(m["manifestVersion"], 0)
        s = m["services"][0]
        self.assertEqual((s["name"], s["version"], s["sourceSha"], s["buildMode"]), ("account-api", "v1.3.0", "sha-main", "build-per-env"))
        self.assertFalse(s["versionConfirmed"])
        self.assertNotIn("digest", s)
        self.assertNotIn("image", s)

    def test_idempotent(self):
        self.assertEqual(release_notes.render_notes(self.data()), release_notes.render_notes(self.data()))

    def test_files_and_draft(self):
        with tempfile.TemporaryDirectory() as d:
            for _ in range(2):
                release_notes.run(self.gh, self.c, self.src, service="account-api", out_dir=d, draft=True,
                                  out=QUIET, release_id="VP26.12.2")
            self.assertTrue(os.path.isfile(os.path.join(d, "release_VP26.12.2.md")))
            self.assertTrue(os.path.isfile(os.path.join(d, "manifest_VP26.12.2.json")))
        self.assertEqual(len(self.gh.releases), 1)  # 두 번째는 갱신

    def test_errors(self):
        with self.assertRaises(ValueError):
            release_notes.build_data(self.gh, self.c, self.src, version="1.3")
        empty = seed_release_repo()
        empty.branches["release"] = "sha-main"
        with self.assertRaises(ValueError):
            release_notes.build_data(empty, self.c, self.src)  # 담긴 PR 없음
        with self.assertRaises(ValueError):
            release_notes.build_data(seed_release_repo(), self.c, self.src)  # release 없음


class BranchCommentTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.c = cfg()
        self.src = FakeSource([
            ticket("1", "t", "feature"),
            ticket("2", "t", "feature", repo="other-repo"),
            ticket("3", "t", "release", repo=None),
        ])

    def go(self, tickets, **kw):
        kw.setdefault("dry_run", False)
        return create_branch.run(self.gh, self.src, self.c, tickets, out=QUIET, **kw)

    def test_created_and_rerun_write_the_same_text(self):
        self.go("1")
        self.go("1")
        self.assertEqual([c[0] for c in self.src.comments], ["1", "1"])
        self.assertEqual(self.src.comments[0], self.src.comments[1])  # 중복은 comment() 가 걸러낸다
        self.assertIn("git switch feature/AB1", self.src.comments[0][1])

    def test_failure_reason_is_written(self):
        self.go("2")
        self.assertIn("만들지 못했습니다", self.src.comments[0][1])
        self.assertIn("other-repo", self.src.comments[0][1])

    def test_no_comment_on_dry_run_or_unrelated_ticket(self):
        self.go("1", dry_run=True)
        self.go("3")  # Repository 를 적지 않은 티켓
        self.go("99999")  # 없는 티켓
        self.assertEqual(self.src.comments, [])

    def test_comment_failure_keeps_branch(self):
        def boom(ticket_id, text):
            raise TicketError("HTTP 403")

        self.src.comment = boom
        self.assertEqual(self.go("1"), 0)
        self.assertIn("feature/AB1", self.gh.branches)


class CreatePendingBranchTests(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.c = cfg()

        def t(tid, wtype="feature", repo="sandbox-account-api", title="t", **kw):
            kw.setdefault("state", "Active")
            return Ticket(id=tid, title=title, type=wtype, repo=repo, **kw)

        self.src = FakeSource([
            t("1"),
            t("2", wtype="bugfix"),
            t("3", wtype="hotfix"),
            t("4", repo="other-repo"),
            t("5", repo=None),
            t("6", title="[TEMPLATE] feature 작업"),
            t("7", created_branch="feature/AB7"),
            t("8"),  # 같은 브랜치의 PR 이 이미 있음
            t("9", state="New"),
        ])
        self.gh.pulls.append(pull(1, "feature/AB8", "develop", "AB#8", state="closed", merged=True))
        self.lines = []

    def go(self, **kw):
        kw.setdefault("dry_run", False)
        return create_branch.run_pending(self.gh, self.src, self.c, out=self.lines.append, **kw)

    def work_branches(self):
        return sorted(b for b in self.gh.branches if "/AB" in b)

    def test_creates_only_matching_tickets(self):
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.work_branches(), ["bugfix/AB2", "feature/AB1"])
        self.assertEqual(sorted(r[0] for r in self.src.reported), ["1", "2"])
        self.assertIn("대기 티켓 8건 조회: 처리 2건, 제외 6건", self.lines)

    def test_query_uses_policy_defaults_and_override(self):
        self.go()
        self.assertEqual(self.src.pending_query, (["Active"], 14))
        self.go(days=3)
        self.assertEqual(self.src.pending_query, (["Active"], 3))

    def test_dry_run_creates_nothing(self):
        self.assertEqual(self.go(dry_run=True), 0)
        self.assertEqual(self.work_branches(), [])
        self.assertEqual(self.src.reported, [])

    def test_second_run_does_not_overwrite_status(self):
        self.go()
        self.src.reported.clear()
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.src.reported, [])

    def test_one_failure_does_not_stop_others(self):
        original = self.gh.create_branch

        def flaky(name, sha):
            if name == "feature/AB1":
                raise GitHubError("boom", 403)
            original(name, sha)

        self.gh.create_branch = flaky
        self.assertEqual(self.go(), 1)
        self.assertEqual(self.work_branches(), ["bugfix/AB2"])

    def test_no_tickets(self):
        self.src = FakeSource()
        self.assertEqual(self.go(), 0)
        self.assertIn("대기 티켓 0건 조회: 처리 0건, 제외 0건", self.lines)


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
