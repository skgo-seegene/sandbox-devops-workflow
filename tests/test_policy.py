import unittest

from tests.fakes import cfg
from devflow.policy import PrFacts, check_pr, has_errors, matches_db_path, normalize_ticket_id, parse_branch
from devflow.versioning import bump, highest_level, latest_reserved, level_between, parse_version, previous_tag


def codes(findings, level=None):
    return sorted(f.code for f in findings if level in (None, f.level))


def facts(head, base, title="AB#1 제목", labels=("minor",), **kw):
    return PrFacts(head=head, base=base, title=title, labels=list(labels), **kw)


class BranchTests(unittest.TestCase):
    def test_parse(self):
        c = cfg()
        self.assertEqual(parse_branch("feature/AB123", c).kind, "feature")
        self.assertEqual(parse_branch("feature/AB123", c).ticket, "123")
        self.assertEqual(parse_branch("release/v1.3.0", c).version, "1.3.0")
        self.assertEqual(parse_branch("main", c).kind, "main")
        self.assertEqual(parse_branch("feature/login", c).kind, "other")
        self.assertEqual(parse_branch("release/1.3.0", c).kind, "other")

    def test_ticket_id(self):
        self.assertEqual(normalize_ticket_id("AB#12"), "12")
        self.assertEqual(normalize_ticket_id("ab12"), "12")
        self.assertEqual(normalize_ticket_id("12"), "12")
        self.assertIsNone(normalize_ticket_id("x12"))


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.c = cfg()

    def test_allowed(self):
        ok = [
            facts("feature/AB1", "develop"),
            facts("bugfix/AB1", "develop", labels=("patch",)),
            facts("feature/AB1", "release/v1.3.0", head_in_develop=True),
            facts("release/v1.3.0", "main", title="Release v1.3.0"),
            facts("hotfix/AB1", "main", labels=("patch",)),
            facts("main", "develop", title="sync", labels=()),
            facts("main", "release/v1.3.0", title="sync", labels=()),
        ]
        for f in ok:
            self.assertEqual(check_pr(f, self.c), [], f.head + "->" + f.base)

    def test_denied(self):
        cases = [
            (facts("feature/AB1", "main"), "R03"),
            (facts("feature/AB1", "release/v1.3.0", head_in_develop=False), "G7"),
            (facts("develop", "main", labels=()), "R07"),
            (facts("develop", "release/v1.3.0", labels=()), "R07"),
            (facts("hotfix/AB1", "develop", labels=("patch",)), "R04"),
            (facts("hotfix/AB1", "release/v1.3.0", labels=("patch",)), "R04"),
            (facts("release/v1.3.0", "develop", title="v1.3.0"), "R05"),
            (facts("main", "main", labels=()), "R06"),
            (facts("topic/foo", "develop"), "R08"),
            (facts("feature/AB1", "develop", is_fork=True), "R01"),
        ]
        for f, code in cases:
            self.assertIn(code, codes(check_pr(f, self.c), "error"), f"{f.head}->{f.base}")

    def test_g7_unknown_is_warning(self):
        r = check_pr(facts("feature/AB1", "release/v1.3.0", head_in_develop=None), self.c)
        self.assertEqual(codes(r), ["G7"])
        self.assertFalse(has_errors(r))


class TitleLabelTests(unittest.TestCase):
    def setUp(self):
        self.c = cfg()

    def test_title(self):
        self.assertIn("T01", codes(check_pr(facts("feature/AB1", "develop", title="제목만"), self.c)))
        self.assertIn("T02", codes(check_pr(facts("feature/AB1", "develop", title="AB#2 다른 티켓"), self.c)))
        self.assertEqual(check_pr(facts("feature/AB1", "develop", title="AB#2 AB#1 여러개"), self.c), [])

    def test_release_title_warns(self):
        r = check_pr(facts("release/v1.3.0", "main", title="릴리즈"), self.c)
        self.assertEqual(codes(r), ["T03"])
        self.assertFalse(has_errors(r))

    def test_label(self):
        self.assertIn("L01", codes(check_pr(facts("feature/AB1", "develop", labels=()), self.c)))
        self.assertIn("L01", codes(check_pr(facts("feature/AB1", "develop", labels=("bug",)), self.c)))
        self.assertIn("L02", codes(check_pr(facts("feature/AB1", "develop", labels=("minor", "patch")), self.c)))
        self.assertEqual(check_pr(facts("feature/AB1", "develop", labels=("Major",)), self.c), [])

    def test_hotfix_label_must_be_patch(self):
        self.assertIn("L03", codes(check_pr(facts("hotfix/AB1", "main", labels=("minor",)), self.c)))

    def test_sync_needs_no_label_or_ticket(self):
        self.assertEqual(check_pr(facts("main", "develop", title="sync", labels=()), self.c), [])


class DbTests(unittest.TestCase):
    def test_hotfix_with_db_change(self):
        f = facts("hotfix/AB1", "main", labels=("patch",), files=["src/app.py", "db/001_add_col.sql"])
        self.assertIn("G8", codes(check_pr(f, cfg())))

    def test_hotfix_without_db_change(self):
        f = facts("hotfix/AB1", "main", labels=("patch",), files=["src/app.py", "README.md"])
        self.assertEqual(check_pr(f, cfg()), [])

    def test_patterns(self):
        p = ["db/", "migrations/", "*.sql"]
        self.assertTrue(matches_db_path("db/x.txt", p))
        self.assertTrue(matches_db_path("src/q/report.sql", p))
        self.assertFalse(matches_db_path("src/dbutil.py", p))


class VersionTests(unittest.TestCase):
    def test_bump(self):
        v = parse_version("v1.2.3")
        self.assertEqual(str(bump(v, "major")), "v2.0.0")
        self.assertEqual(str(bump(v, "minor")), "v1.3.0")
        self.assertEqual(str(bump(v, "patch")), "v1.2.4")

    def test_highest(self):
        self.assertEqual(highest_level(["patch", "minor", "patch"]), "minor")
        self.assertEqual(highest_level(["patch", "major", "minor"]), "major")
        self.assertIsNone(highest_level([]))

    def test_parse(self):
        self.assertIsNone(parse_version("1.2"))
        self.assertIsNone(parse_version("v1.2.3-rc1"))
        self.assertEqual(str(parse_version("1.2.3")), "v1.2.3")

    def test_reserved_includes_open_release(self):
        self.assertEqual(str(latest_reserved(["v1.2.3"], ["release/v1.3.0"])), "v1.3.0")
        self.assertEqual(str(latest_reserved([], [])), "v0.0.0")
        self.assertEqual(str(latest_reserved(["v1.2.3", "v1.10.0", "v1.9.9"], [])), "v1.10.0")

    def test_previous_and_level(self):
        tags = ["v1.2.3", "v1.3.0"]
        self.assertEqual(str(previous_tag(tags, parse_version("v1.3.0"))), "v1.2.3")
        self.assertIsNone(previous_tag(["v1.3.0"], parse_version("v1.3.0")))
        self.assertEqual(level_between(parse_version("v1.2.3"), parse_version("v1.3.0")), "minor")
        self.assertEqual(level_between(parse_version("v1.2.3"), parse_version("v2.0.0")), "major")
        self.assertEqual(level_between(parse_version("v1.2.3"), parse_version("v1.2.4")), "patch")


if __name__ == "__main__":
    unittest.main()
