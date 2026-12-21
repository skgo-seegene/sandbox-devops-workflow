"""PR 허용 경로·제목·Label·DB 변경 규칙. 입출력이 없는 순수 함수만 둔다."""
import fnmatch
import re
from dataclasses import dataclass, field
from typing import List, Optional

from .versioning import bump_labels

WORK_KINDS = ("feature", "bugfix", "hotfix")
_TICKET_IN_TEXT = re.compile(r"AB#(\d+)")


@dataclass(frozen=True)
class Branch:
    kind: str  # feature | bugfix | hotfix | release | main | develop | other
    ticket: Optional[str] = None
    version: Optional[str] = None
    raw: str = ""


@dataclass(frozen=True)
class Finding:
    code: str
    level: str  # error | warn
    message: str


@dataclass
class PrFacts:
    head: str
    base: str
    title: str
    labels: List[str] = field(default_factory=list)
    files: List[str] = field(default_factory=list)
    is_fork: bool = False
    head_in_develop: Optional[bool] = None  # None: 확인하지 못함


def normalize_ticket_id(text):
    """'AB10001' / 'AB#10001' / '10001' -> '10001'. 형식이 아니면 None."""
    m = re.match(r"^\s*(?:AB#?)?(\d+)\s*$", text or "", re.IGNORECASE)
    return m.group(1) if m else None


def tickets_in_text(text):
    """제목·본문에서 AB#숫자 를 순서대로(중복 제거) 뽑는다."""
    seen = []
    for t in _TICKET_IN_TEXT.findall(text or ""):
        if t not in seen:
            seen.append(t)
    return seen


def parse_branch(name, cfg):
    b = cfg["branches"]
    if name == b["main"]:
        return Branch("main", raw=name)
    if name == b["develop"]:
        return Branch("develop", raw=name)
    if re.match(b["work"], name):
        kind, rest = name.split("/", 1)
        return Branch(kind, ticket=rest[2:], raw=name)
    if re.match(b["release"], name):
        return Branch("release", version=name.split("/v", 1)[1], raw=name)
    return Branch("other", raw=name)


def _err(code, msg):
    return Finding(code, "error", msg)


def _warn(code, msg):
    return Finding(code, "warn", msg)


def _check_route(head, base, pr, cfg):
    k, bk = head.kind, base.kind
    if k in ("feature", "bugfix"):
        if bk == "develop":
            return []
        if bk == "release":
            if pr.head_in_develop is True:
                return []
            if pr.head_in_develop is False:
                return [_err("G7", "브랜치 끝 커밋이 develop 에 없습니다. develop 에서 검증된 브랜치만 release 에 담을 수 있습니다.")]
            return [_warn("G7", "브랜치 끝 커밋이 develop 에 포함됐는지 확인하지 못했습니다.")]
        if bk == "main":
            return [_err("R03", "feature·bugfix 는 main 으로 바로 갈 수 없습니다. develop 병합 후 release 를 거쳐야 합니다.")]
        return [_err("R02", f"'{pr.base}' 는 허용되지 않는 대상 브랜치입니다.")]
    if k == "hotfix":
        if bk == "main":
            return []
        if bk in ("develop", "release"):
            return [_err("R04", "hotfix 는 main 으로만 보냅니다. develop·release 는 main 병합 후 동기화 PR 로 맞춥니다.")]
        return [_err("R02", f"'{pr.base}' 는 허용되지 않는 대상 브랜치입니다.")]
    if k == "release":
        if bk == "main":
            return []
        return [_err("R05", "release 브랜치는 main 으로만 병합할 수 있습니다.")]
    if k == "main":
        if bk in ("develop", "release"):
            return []  # 동기화 PR
        return [_err("R06", "main 에서 나가는 PR 은 develop 또는 열린 release 로의 동기화만 허용됩니다.")]
    if k == "develop":
        return [_err("R07", "develop 전체를 main·release 로 보낼 수 없습니다. 검증된 브랜치를 골라 release 에 담으세요.")]
    return [_err("R08", "허용되지 않는 브랜치 이름입니다. feature|bugfix|hotfix/AB{티켓번호} 형식을 사용하세요.")]


def _check_title(head, base, pr, cfg):
    out = []
    if head.kind in WORK_KINDS:
        found = tickets_in_text(pr.title)
        if not found:
            out.append(_err("T01", "PR 제목에 AB#{티켓번호} 가 없습니다. 예: 'AB#%s 제목'" % head.ticket))
        elif head.ticket not in found:
            out.append(_err("T02", f"브랜치 티켓(AB{head.ticket})과 제목의 티켓(AB#{', AB#'.join(found)})이 다릅니다."))
    elif head.kind == "release" and base.kind == "main":
        if ("v" + (head.version or "")) not in pr.title:
            out.append(_warn("T03", f"PR 제목에 release 버전(v{head.version})을 적어 주세요."))
    return out


def _check_label(head, base, pr, cfg):
    needs = head.kind in WORK_KINDS or (head.kind == "release" and base.kind == "main")
    if not needs:
        return []
    allowed = cfg["labels"]["bump"]
    found = bump_labels(pr.labels, allowed)
    if len(found) == 0:
        default = cfg["labels"]["default_by_type"].get(head.kind)
        hint = f" (기본 추천: {default})" if default else ""
        return [_err("L01", f"증가 유형 Label 이 없습니다. {'/'.join(allowed)} 중 1개를 지정하세요{hint}.")]
    if len(found) > 1:
        return [_err("L02", f"증가 유형 Label 은 1개만 지정해야 합니다. 현재: {', '.join(found)}")]
    if head.kind == "hotfix" and found[0] != "patch":
        return [_err("L03", "hotfix 는 patch Label 만 사용합니다.")]
    return []


def matches_db_path(path, patterns):
    for p in patterns:
        if p.endswith("/"):
            if path.startswith(p):
                return True
        elif fnmatch.fnmatch(path, p) or fnmatch.fnmatch(path.rsplit("/", 1)[-1], p):
            return True
    return False


def _check_db(head, pr, cfg):
    if head.kind != "hotfix":
        return []
    hits = [f for f in pr.files if matches_db_path(f, cfg["db_paths"])]
    if not hits:
        return []
    sample = ", ".join(hits[:5]) + (" 외" if len(hits) > 5 else "")
    return [_err("G8", f"DB 변경이 포함된 hotfix 는 허용되지 않습니다(일반 release 로 처리). 대상: {sample}")]


def check_pr(pr, cfg):
    """PR 정보를 규칙에 대조해 위반·경고 목록을 돌려준다."""
    if pr.is_fork:
        return [_err("R01", "외부 Fork 에서 온 PR 은 허용되지 않습니다.")]
    head = parse_branch(pr.head, cfg)
    base = parse_branch(pr.base, cfg)
    findings = _check_route(head, base, pr, cfg)
    if head.kind != "other":
        findings += _check_title(head, base, pr, cfg)
        findings += _check_label(head, base, pr, cfg)
        findings += _check_db(head, pr, cfg)
    return findings


def has_errors(findings):
    return any(f.level == "error" for f in findings)
