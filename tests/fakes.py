"""테스트용 메모리 GitHub. devflow.github.GitHub 와 같은 메서드를 흉내 낸다."""
import copy
import itertools
import os
import sys

# CI 에서 테스트가 실행 요약(Step Summary)·출력 파일에 가짜 결과를 쓰지 않게 한다.
os.environ.pop("GITHUB_STEP_SUMMARY", None)
os.environ.pop("GITHUB_OUTPUT", None)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from devflow.config import load_config  # noqa: E402
from devflow.github import GitHubError  # noqa: E402
from devflow.ticket import Ticket  # noqa: E402


def cfg():
    return load_config()


def pull(number, head, base, title, labels=(), state="open", merged=False, head_sha=None, fork=False):
    return {
        "number": number,
        "title": title,
        "state": state,
        "merged_at": "2026-12-%02dT00:00:00Z" % (number % 28 + 1) if merged else None,
        "labels": [{"name": n} for n in labels],
        "head": {
            "ref": head,
            "sha": head_sha or ("sha-" + head),
            "repo": {"full_name": "other/x" if fork else "o/r"},
        },
        "base": {"ref": base, "repo": {"full_name": "o/r"}},
    }


class FakeGitHub:
    def __init__(self, name="sandbox-account-api"):
        self.repo = f"o/{name}"
        self.name = name
        self.branches = {"main": "sha-main", "develop": "sha-develop"}
        self.tags = []
        self.pulls = []
        self.contained = {}  # base 이름 -> 그 base 에 이미 포함된 sha 집합
        self.files = {}  # PR 번호 -> 파일 목록
        self.comments = {}  # PR 번호 -> [{id, body}]
        self.added_labels = []
        self.created_pulls = []
        self.labels = {}
        self.releases = []
        self._ids = itertools.count(100)

    def get_branch_sha(self, name):
        return self.branches.get(name)

    def list_branches(self, prefix):
        return [b for b in self.branches if b.startswith(prefix)]

    def create_branch(self, name, sha):
        if name in self.branches:
            raise GitHubError("exists", 422)
        self.branches[name] = sha

    def list_tags(self):
        return list(self.tags)

    def update_branch(self, name, sha, force=False):
        self.branches[name] = sha

    def compare_status(self, base, head):
        """head 가 base 에 포함이면 behind/identical, 아니면 diverged. head 는 sha 또는 브랜치 이름."""
        sha = self.branches.get(head, head)
        if sha == self.branches.get(base):
            return "identical"
        return "behind" if sha in self.contained.get(base, set()) else "diverged"

    def get_pull(self, number):
        return copy.deepcopy(next(p for p in self.pulls if p["number"] == number))

    def list_pulls(self, state="all", base=None):
        out = []
        for p in self.pulls:
            if base and p["base"]["ref"] != base:
                continue
            if state != "all" and p["state"] != state:
                continue
            out.append(p)
        return out

    def list_pull_files(self, number):
        return self.files.get(number, [])

    def create_pull(self, head, base, title, body):
        n = 500 + len(self.created_pulls)
        p = pull(n, head, base, title, head_sha=self.branches.get(head))
        self.pulls.append(p)
        self.created_pulls.append({"number": n, "head": head, "base": base, "title": title, "body": body})
        return {"number": n}

    def add_labels(self, number, labels):
        self.added_labels.append((number, list(labels)))
        for p in self.pulls:
            if p["number"] == number:
                p["labels"] = list(p["labels"]) + [{"name": n} for n in labels]

    def remove_label(self, number, name):
        for p in self.pulls:
            if p["number"] == number:
                p["labels"] = [l for l in p["labels"] if l["name"] != name]

    def list_comments(self, number):
        return self.comments.get(number, [])

    def create_comment(self, number, body):
        self.comments.setdefault(number, []).append({"id": next(self._ids), "body": body})

    def update_comment(self, comment_id, body):
        for items in self.comments.values():
            for c in items:
                if c["id"] == comment_id:
                    c["body"] = body

    def list_labels(self):
        return [{"name": n, **v} for n, v in self.labels.items()]

    def create_label(self, name, color, description):
        self.labels[name] = {"color": color, "description": description}

    def update_label(self, name, color, description):
        self.labels[name] = {"color": color, "description": description}

    def list_releases(self):
        return self.releases

    def create_release(self, tag, target, name, body, draft=True):
        self.releases.append({"id": next(self._ids), "tag_name": tag, "draft": draft, "name": name, "body": body})

    def update_release(self, release_id, name, body):
        for r in self.releases:
            if r["id"] == release_id:
                r["name"], r["body"] = name, body


class FakeSource:
    mode = "mock"

    def __init__(self, tickets=()):
        self.tickets = {t.id: t for t in tickets}
        self.reported = []
        self.comments = []

    def get(self, ticket_id):
        return self.tickets.get(ticket_id.replace("AB", "").replace("#", ""))

    def comment(self, ticket_id, text):
        self.comments.append((ticket_id, text))
        return True

    def list_pending(self, states, days=None):
        self.pending_query = (list(states), days)
        wanted = {x.lower() for x in states}
        return [t for t in self.tickets.values() if (t.state or "").lower() in wanted]

    def report_branch(self, ticket_id, branch, status):
        self.reported.append((ticket_id, branch, status))


def ticket(tid, title, wtype, repo="sandbox-account-api"):
    return Ticket(id=tid, title=title, type=wtype, repo=repo)
