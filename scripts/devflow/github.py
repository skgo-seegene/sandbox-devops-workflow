"""GitHub REST API 얇은 래퍼. `gh api` 를 호출하므로 GH_TOKEN 환경변수만 있으면 된다."""
import json
import subprocess


class GitHubError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status

    @property
    def not_found(self):
        return self.status == 404


def _default_runner(cmd, stdin):
    return subprocess.run(
        cmd, input=stdin, capture_output=True, text=True, encoding="utf-8", check=False
    )


class GitHub:
    def __init__(self, repo, runner=None):
        if "/" not in repo:
            raise ValueError(f"저장소는 owner/name 형식이어야 합니다: {repo}")
        self.repo = repo
        self.name = repo.split("/", 1)[1]
        self._runner = runner or _default_runner

    # ---- 저수준 ----
    def _api(self, method, path, body=None, paginate=False):
        cmd = ["gh", "api", "-X", method, path]
        if paginate:
            cmd += ["--paginate", "--slurp"]
        stdin = None
        if body is not None:
            cmd += ["--input", "-"]
            stdin = json.dumps(body)
        res = self._runner(cmd, stdin)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            status = None
            if "HTTP 404" in err:
                status = 404
            elif "HTTP 422" in err:
                status = 422
            elif "HTTP 403" in err:
                status = 403
            raise GitHubError(f"gh api {method} {path} 실패: {err}", status)
        out = (res.stdout or "").strip()
        data = json.loads(out) if out else None
        if paginate and isinstance(data, list):
            flat = []
            for page in data:
                flat.extend(page if isinstance(page, list) else [page])
            return flat
        return data

    def _repo(self, tail):
        return f"repos/{self.repo}/{tail}"

    # ---- ref / 브랜치 / Tag ----
    def get_branch_sha(self, name):
        try:
            data = self._api("GET", self._repo(f"git/ref/heads/{name}"))
        except GitHubError as e:
            if e.not_found:
                return None
            raise
        return data["object"]["sha"]

    def list_branches(self, prefix):
        """prefix 로 시작하는 브랜치 이름 목록 (예: 'release/')."""
        data = self._api("GET", self._repo(f"git/matching-refs/heads/{prefix}"), paginate=True)
        return [r["ref"][len("refs/heads/"):] for r in data or []]

    def create_branch(self, name, sha):
        self._api("POST", self._repo("git/refs"), {"ref": f"refs/heads/{name}", "sha": sha})

    def update_branch(self, name, sha, force=False):
        """브랜치를 sha 로 옮긴다. force=False 면 빨리감기(fast-forward)만 허용된다."""
        self._api("PATCH", self._repo(f"git/refs/heads/{name}"), {"sha": sha, "force": force})

    def list_tags(self):
        data = self._api("GET", self._repo("git/matching-refs/tags/v"), paginate=True)
        return [r["ref"][len("refs/tags/"):] for r in data or []]

    def compare_status(self, base, head):
        """base...head 비교 상태: ahead | behind | identical | diverged. head 가 base 에 포함이면 behind/identical."""
        data = self._api("GET", self._repo(f"compare/{base}...{head}?per_page=1"))
        return data["status"]

    # ---- PR ----
    def get_pull(self, number):
        return self._api("GET", self._repo(f"pulls/{number}"))

    def list_pulls(self, state="all", base=None):
        q = f"state={state}&per_page=100"
        if base:
            q += f"&base={base}"
        return self._api("GET", self._repo(f"pulls?{q}"), paginate=True) or []

    def list_pull_files(self, number):
        data = self._api("GET", self._repo(f"pulls/{number}/files?per_page=100"), paginate=True)
        return [f["filename"] for f in data or []]

    def create_pull(self, head, base, title, body):
        return self._api(
            "POST", self._repo("pulls"), {"head": head, "base": base, "title": title, "body": body}
        )

    # ---- Label / 코멘트 ----
    def add_labels(self, number, labels):
        self._api("POST", self._repo(f"issues/{number}/labels"), {"labels": list(labels)})

    def remove_label(self, number, name):
        self._api("DELETE", self._repo(f"issues/{number}/labels/{name}"))

    def list_comments(self, number):
        return self._api("GET", self._repo(f"issues/{number}/comments?per_page=100"), paginate=True) or []

    def create_comment(self, number, body):
        self._api("POST", self._repo(f"issues/{number}/comments"), {"body": body})

    def update_comment(self, comment_id, body):
        self._api("PATCH", self._repo(f"issues/comments/{comment_id}"), {"body": body})

    def list_labels(self):
        return self._api("GET", self._repo("labels?per_page=100"), paginate=True) or []

    def create_label(self, name, color, description):
        self._api("POST", self._repo("labels"), {"name": name, "color": color, "description": description})

    def update_label(self, name, color, description):
        self._api("PATCH", self._repo(f"labels/{name}"), {"color": color, "description": description})

    # ---- Release 초안 ----
    def list_releases(self):
        return self._api("GET", self._repo("releases?per_page=100"), paginate=True) or []

    def create_release(self, tag, target, name, body, draft=True):
        return self._api(
            "POST",
            self._repo("releases"),
            {"tag_name": tag, "target_commitish": target, "name": name, "body": body, "draft": draft},
        )

    def update_release(self, release_id, name, body):
        return self._api("PATCH", self._repo(f"releases/{release_id}"), {"name": name, "body": body})
