"""티켓 조회. mock(파일) 과 live(Azure DevOps REST) 를 같은 인터페이스로 교체해 쓴다."""
import base64
import html
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional

from .policy import WORK_KINDS, normalize_ticket_id

PENDING_LIMIT = 200  # 한 번에 조회하는 대기 티켓 수(ADO 일괄 조회 최대치)


@dataclass
class Ticket:
    id: str
    title: str
    type: Optional[str] = None  # feature | bugfix | hotfix | release | deploy
    repo: Optional[str] = None
    state: Optional[str] = None
    url: Optional[str] = None
    body_type: Optional[str] = None  # 본문의 `Work Type : …` 표식 값(필드와 비교용)
    body_repo: Optional[str] = None  # 본문의 `Repository : …` 직접 입력 값(필드와 비교용)
    created_branch: Optional[str] = None  # 티켓에 기록된 생성 브랜치


class TicketError(Exception):
    pass


class MockTicketSource:
    """mock/tickets/AB{id}.json 을 읽는다. 기록(report_branch)은 화면 출력만 한다."""

    mode = "mock"

    def __init__(self, directory):
        self.directory = directory

    def get(self, ticket_id):
        tid = normalize_ticket_id(ticket_id)
        if not tid:
            raise TicketError(f"티켓 번호 형식이 아닙니다: {ticket_id}")
        for name in (f"AB{tid}.json", f"{tid}.json"):
            path = os.path.join(self.directory, name)
            if os.path.isfile(path):
                return self._load(path, tid)
        return None

    def list_pending(self, states, days=None):
        """시작 상태인 티켓 목록. mock 은 수정 시각이 없으므로 days 를 무시한다."""
        wanted = {x.lower() for x in states}
        found = []
        for name in sorted(os.listdir(self.directory)):
            m = re.match(r"^(?:AB)?([0-9]+)\.json$", name)
            if not m:
                continue
            t = self._load(os.path.join(self.directory, name), m.group(1))
            if (t.state or "").lower() in wanted:
                found.append(t)
        return found

    def _load(self, path, tid):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        body_type = work_type_from_text(d.get("description"))
        body_repo = repo_from_text(d.get("description"))
        return Ticket(
            id=tid,
            title=d.get("title", ""),
            type=(d.get("type") or None) or body_type,
            repo=d.get("repo") or body_repo,
            state=d.get("state"),
            url=d.get("url"),
            body_type=body_type,
            body_repo=body_repo,
            created_branch=d.get("created_branch"),
        )

    def report_branch(self, ticket_id, branch, status):
        print(f"[mock] AB{ticket_id} 에 기록: 생성된 브랜치={branch}, 상태={status}")

    def comment(self, ticket_id, text):
        print(f"[mock] AB{ticket_id} Discussion: " + text.replace("\n", " / "))
        return True


def _default_http(method, url, headers, body):
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return res.status, res.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


class AdoTicketSource:
    """Azure DevOps 작업 항목 조회(읽기). 기록은 ADO_WRITEBACK=1 일 때만 한다.

    결과는 티켓 Discussion 에 남긴다. 필드 기록은 ado.write_fields 가 true 일 때만 한다(필드가 있어야 함).

    필드 참조명(Custom.*)은 config/policy.json 의 ado.fields 에서 환경에 맞게 바꾼다.
    """

    mode = "live"

    def __init__(self, organization, project, pat, cfg, http=None, writeback=False):
        if not (organization and project and pat):
            raise TicketError("live 모드에는 ADO_ORG, ADO_PROJECT, ADO_PAT 가 필요합니다.")
        self.wit = f"https://dev.azure.com/{organization}/{project}/_apis/wit"
        self.base = f"{self.wit}/workitems"
        self.pending = cfg["pending"]
        self.comments_api_version = cfg["ado"]["comments_api_version"]
        self.write_fields = cfg["ado"].get("write_fields", False)
        self.api_version = cfg["ado"]["api_version"]
        self.fields = cfg["ado"]["fields"]
        token = base64.b64encode(f":{pat}".encode()).decode()
        self._auth = {"Authorization": f"Basic {token}"}
        self._http = http or _default_http
        self.writeback = writeback

    def get(self, ticket_id):
        tid = normalize_ticket_id(ticket_id)
        if not tid:
            raise TicketError(f"티켓 번호 형식이 아닙니다: {ticket_id}")
        status, text = self._http("GET", f"{self.base}/{tid}?api-version={self.api_version}", dict(self._auth), None)
        if status == 404:
            return None
        if status != 200:
            raise TicketError(f"ADO 조회 실패(AB{tid}): HTTP {status}")
        return self._to_ticket(tid, json.loads(text))

    def list_pending(self, states, days=None):
        """WIQL 로 시작 상태인 작업 항목을 최근 변경 순으로 최대 200건 조회한다(읽기 전용).

        작업 유형·repo 는 필드가 없을 수도 있어(본문 입력) 여기서 거르지 않고 호출자가 거른다.
        """
        quote = lambda v: "'" + str(v).replace("'", "''") + "'"  # noqa: E731
        where = [
            "[System.TeamProject] = @project",
            f"[System.WorkItemType] = {quote(self.pending['work_item_type'])}",
            f"[System.State] IN ({', '.join(quote(x) for x in states)})",
        ]
        if days:
            where.append(f"[System.ChangedDate] >= @Today - {int(days)}")
        query = f"SELECT [System.Id] FROM WorkItems WHERE {' AND '.join(where)} ORDER BY [System.ChangedDate] DESC"
        headers = dict(self._auth)
        headers["Content-Type"] = "application/json"
        status, text = self._http(
            "POST",
            f"{self.wit}/wiql?$top={PENDING_LIMIT}&api-version={self.api_version}",
            headers,
            json.dumps({"query": query}).encode("utf-8"),
        )
        if status != 200:
            raise TicketError(f"ADO 쿼리 실패: HTTP {status}")
        ids = [str(w["id"]) for w in json.loads(text).get("workItems", [])]
        if not ids:
            return []
        status, text = self._http(
            "GET",
            f"{self.base}?ids={','.join(ids)}&$expand=links&api-version={self.api_version}",
            dict(self._auth),
            None,
        )
        if status != 200:
            raise TicketError(f"ADO 일괄 조회 실패: HTTP {status}")
        return [self._to_ticket(str(item["id"]), item) for item in json.loads(text).get("value", [])]

    def _to_ticket(self, tid, data):
        f = data.get("fields", {})
        wtype = f.get(self.fields["work_type"])
        field_type = wtype.strip().lower() if isinstance(wtype, str) and wtype.strip() else None
        body_type = work_type_from_text(f.get("System.Description"))
        body_repo = repo_from_text(f.get("System.Description"))
        return Ticket(
            id=tid,
            title=f.get("System.Title", ""),
            type=field_type or body_type,  # 필드가 우선, 없으면 본문 표식
            body_type=body_type,
            repo=f.get(self.fields["repository"]) or body_repo,  # 필드가 우선, 없으면 본문에 직접 입력한 값
            body_repo=body_repo,
            state=f.get("System.State"),
            url=data.get("_links", {}).get("html", {}).get("href"),
            created_branch=f.get(self.fields["created_branch"]),
        )

    def report_branch(self, ticket_id, branch, status):
        if not self.writeback:
            print(f"[live] 기록 생략(ADO_WRITEBACK 미설정): AB{ticket_id} {branch} {status}")
            return
        if not self.write_fields:
            return
        ops = [
            {"op": "add", "path": f"/fields/{self.fields['created_branch']}", "value": branch},
            {"op": "add", "path": f"/fields/{self.fields['branch_status']}", "value": status},
        ]
        self._patch(ticket_id, ops)

    def comment(self, ticket_id, text):
        """티켓 Discussion 에 글을 남긴다. 같은 내용이 이미 있으면 남기지 않는다. 남겼으면 True."""
        if not self.writeback:
            print(f"[live] Discussion 기록 생략(ADO_WRITEBACK 미설정): AB{ticket_id}")
            return False
        tid = normalize_ticket_id(ticket_id)
        status, body = self._http(
            "GET",
            f"{self.wit}/workItems/{tid}/comments?$top=200&api-version={self.comments_api_version}",
            dict(self._auth),
            None,
        )
        if status != 200:
            raise TicketError(f"ADO Discussion 조회 실패(AB{tid}): HTTP {status}")
        wanted = " ".join(text.split())  # 보낼 글은 일반 텍스트라 태그 제거를 하지 않는다
        if any(_plain_line(c.get("text")) == wanted for c in json.loads(body).get("comments", [])):
            return False
        value = "<br>".join(html.escape(line, quote=False) for line in text.split("\n"))
        self._patch(tid, [{"op": "add", "path": "/fields/System.History", "value": value}])
        return True

    def _patch(self, ticket_id, ops):
        headers = dict(self._auth)
        headers["Content-Type"] = "application/json-patch+json"
        code, text = self._http(
            "PATCH",
            f"{self.base}/{normalize_ticket_id(ticket_id)}?api-version={self.api_version}",
            headers,
            json.dumps(ops).encode("utf-8"),
        )
        if code != 200:
            raise TicketError(f"ADO 기록 실패(AB{ticket_id}): HTTP {code}")


def make_ticket_source(cfg, root, env=None):
    """TICKET_MODE=mock(기본) | live 에 따라 조회 대상을 고른다."""
    env = os.environ if env is None else env
    mode = (env.get("TICKET_MODE") or "mock").lower()
    if mode == "mock":
        return MockTicketSource(env.get("MOCK_TICKET_DIR") or os.path.join(root, "mock", "tickets"))
    if mode == "live":
        return AdoTicketSource(
            env.get("ADO_ORG"),
            env.get("ADO_PROJECT"),
            env.get("ADO_PAT"),
            cfg,
            writeback=env.get("ADO_WRITEBACK") == "1",
        )
    raise TicketError(f"TICKET_MODE 는 mock 또는 live 여야 합니다: {mode}")


def _plain_line(text):
    """비교용: HTML 태그를 없애고 공백을 하나로 줄인다."""
    plain = re.sub(r"(?i)<br\s*/?>|</(p|div|li)>", "\n", str(text or ""))
    plain = html.unescape(re.sub(r"<[^>]+>", "", plain))
    return " ".join(plain.split())


_WORK_TYPE_LINE = re.compile(r"^[\s>*`_\-]*work\s*type[\s*`_]*[:：=][\s*`_]*([A-Za-z]+)", re.IGNORECASE | re.MULTILINE)


def work_type_from_text(text):
    """티켓 본문(HTML 또는 마크다운)에서 `Work Type : bugfix` 형태의 표식을 찾아 소문자 값으로 돌려준다.

    필드가 없을 때를 위한 보조 수단이다. 본문은 사람이 고칠 수 있으므로 필드가 있으면 필드가 우선한다.
    """
    if not text or not isinstance(text, str):
        return None
    plain = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", text)
    plain = html.unescape(re.sub(r"<[^>]+>", "", plain)).replace("\xa0", " ")
    m = _WORK_TYPE_LINE.search(plain)
    return m.group(1).lower() if m else None


_REPO_NAME = r"[A-Za-z0-9][A-Za-z0-9_.\-]*(?:/[A-Za-z0-9_.\-]+)?"
# 값은 같은 줄에서만 읽는다. 이름을 여러 개 적으면 모두 읽어 호출자가 "1개만" 오류를 내게 한다.
_REPO_LINE = re.compile(
    r"^[\s>*`_\-]*repository[ \t*`_]*[:：=][ \t*`_]*(" + _REPO_NAME + r"(?:[ \t*`]*[,; \t][ \t*`]*" + _REPO_NAME + r")*)",
    re.IGNORECASE | re.MULTILINE,
)


def repo_from_text(text):
    """티켓 본문에서 `Repository : account-api` 형태로 직접 입력한 repo 이름을 찾는다. 없으면 None.

    `Repository : (repo 이름 입력)` 처럼 안내 문구가 남아 있으면 이름으로 보지 않는다.
    """
    if not text or not isinstance(text, str):
        return None
    plain = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", text)
    plain = html.unescape(re.sub(r"<[^>]+>", "", plain)).replace("\xa0", " ")
    m = _REPO_LINE.search(plain)
    return re.sub(r"[*`]+", "", m.group(1)) if m else None  # 굵게 표시 등 마크다운 기호 제거


def split_repos(value):
    """대상 Repository 값(쉼표·세미콜론·공백·줄바꿈 구분)을 repo 이름 목록으로 바꾼다.

    'org/repo' 는 repo 이름만 쓰고, 소문자로 맞추며 중복은 제거한다.
    """
    if not value:
        return []
    names = []
    for part in re.split(r"[,;\s]+", str(value)):
        name = part.strip().split("/")[-1].strip().lower()
        if name and name not in names:
            names.append(name)
    return names


def work_type_of(ticket):
    return ticket.type if ticket and ticket.type in WORK_KINDS else None
