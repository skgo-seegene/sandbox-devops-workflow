"""티켓 조회. mock(파일) 과 live(Azure DevOps REST) 를 같은 인터페이스로 교체해 쓴다."""
import base64
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional

from .policy import WORK_KINDS, normalize_ticket_id


@dataclass
class Ticket:
    id: str
    title: str
    type: Optional[str] = None  # feature | bugfix | hotfix | release | deploy
    repo: Optional[str] = None
    state: Optional[str] = None
    url: Optional[str] = None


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
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
                return Ticket(
                    id=tid,
                    title=d.get("title", ""),
                    type=(d.get("type") or None),
                    repo=d.get("repo"),
                    state=d.get("state"),
                    url=d.get("url"),
                )
        return None

    def report_branch(self, ticket_id, branch, status):
        print(f"[mock] AB{ticket_id} 에 기록: 생성된 브랜치={branch}, 상태={status}")


def _default_http(method, url, headers, body):
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return res.status, res.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


class AdoTicketSource:
    """Azure DevOps 작업 항목 조회(읽기). 기록은 ADO_WRITEBACK=1 일 때만 한다.

    필드 참조명(Custom.*)은 config/policy.json 의 ado.fields 에서 환경에 맞게 바꾼다.
    """

    mode = "live"

    def __init__(self, organization, project, pat, cfg, http=None, writeback=False):
        if not (organization and project and pat):
            raise TicketError("live 모드에는 ADO_ORG, ADO_PROJECT, ADO_PAT 가 필요합니다.")
        self.base = f"https://dev.azure.com/{organization}/{project}/_apis/wit/workitems"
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
        f = json.loads(text).get("fields", {})
        wtype = f.get(self.fields["work_type"])
        return Ticket(
            id=tid,
            title=f.get("System.Title", ""),
            type=(wtype.strip().lower() if isinstance(wtype, str) and wtype.strip() else None),
            repo=f.get(self.fields["repository"]),
            state=f.get("System.State"),
            url=json.loads(text).get("_links", {}).get("html", {}).get("href"),
        )

    def report_branch(self, ticket_id, branch, status):
        if not self.writeback:
            print(f"[live] 기록 생략(ADO_WRITEBACK 미설정): AB{ticket_id} {branch} {status}")
            return
        ops = [
            {"op": "add", "path": f"/fields/{self.fields['created_branch']}", "value": branch},
            {"op": "add", "path": f"/fields/{self.fields['branch_status']}", "value": status},
        ]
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


def work_type_of(ticket):
    return ticket.type if ticket and ticket.type in WORK_KINDS else None
