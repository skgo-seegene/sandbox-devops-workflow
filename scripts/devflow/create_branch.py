"""티켓 번호로 작업 브랜치(feature|bugfix|hotfix/AB{id})를 만든다."""
from .config import emit_summary
from .policy import WORK_KINDS, normalize_ticket_id
from .ticket import work_type_of


def _result(ticket_id, branch, base, status, message):
    return {"ticket": ticket_id, "branch": branch, "base": base, "status": status, "message": message}


def create_one(gh, source, cfg, raw_id, type_override, base_override, dry_run):
    tid = normalize_ticket_id(raw_id)
    if not tid:
        return _result(raw_id, None, None, "error", "티켓 번호 형식이 아닙니다. 예: 10001 또는 AB10001")

    ticket = source.get(tid)
    wtype = work_type_of(ticket)
    if type_override and type_override not in WORK_KINDS:
        return _result(tid, None, None, "error", f"작업 유형은 {'/'.join(WORK_KINDS)} 중 하나여야 합니다.")
    if ticket is None:
        if not type_override:
            return _result(tid, None, None, "error", "티켓을 찾을 수 없고 작업 유형 입력도 없습니다.")
        wtype = type_override
    else:
        if wtype is None and not type_override:
            return _result(tid, None, None, "error", f"티켓의 작업 유형({ticket.type})으로 브랜치를 만들 수 없습니다.")
        if wtype and type_override and wtype != type_override:
            return _result(tid, None, None, "error", f"티켓 작업 유형({wtype})과 입력({type_override})이 다릅니다.")
        wtype = wtype or type_override
        if ticket.repo and ticket.repo.split("/")[-1].lower() != gh.name.lower():
            return _result(tid, None, None, "error", f"티켓의 대상 Repository({ticket.repo})가 현재 저장소({gh.name})와 다릅니다.")

    branch = f"{wtype}/AB{tid}"
    base = base_override or cfg["base_by_type"][wtype]
    base_sha = gh.get_branch_sha(base)
    if base_sha is None:
        return _result(tid, branch, base, "error", f"기준 브랜치 '{base}' 가 없습니다.")

    if gh.get_branch_sha(branch):
        if not dry_run:
            source.report_branch(tid, branch, "exists")
        return _result(tid, branch, base, "exists", "이미 존재합니다(변경 없음).")

    if dry_run:
        return _result(tid, branch, base, "dry-run", f"{base}({base_sha[:7]}) 에서 생성 예정")

    gh.create_branch(branch, base_sha)
    source.report_branch(tid, branch, "created")
    return _result(tid, branch, base, "created", f"{base}({base_sha[:7]}) 에서 생성")


def render_summary(results, dry_run):
    title = "### 브랜치 생성 (dry-run: 실제 생성 없음)" if dry_run else "### 브랜치 생성"
    lines = [title, "", "| 티켓 | 브랜치 | 기준 | 결과 | 비고 |", "| :-- | :-- | :-- | :-- | :-- |"]
    for r in results:
        lines.append(f"| AB{r['ticket']} | {r['branch'] or '-'} | {r['base'] or '-'} | {r['status']} | {r['message']} |")
    return "\n".join(lines) + "\n"


def run(gh, source, cfg, tickets, type_override=None, base_override=None, dry_run=True, out=print):
    ids = [t for t in (x.strip() for x in tickets.replace(";", ",").split(",")) if t]
    if not ids:
        out("::error::티켓 번호가 없습니다.")
        return 1
    results = [create_one(gh, source, cfg, i, type_override, base_override, dry_run) for i in ids]
    for r in results:
        line = f"AB{r['ticket']}: {r['status']} - {r['message']}"
        out(f"::error::{line}" if r["status"] == "error" else line)
    emit_summary(render_summary(results, dry_run))
    return 1 if any(r["status"] == "error" for r in results) else 0
