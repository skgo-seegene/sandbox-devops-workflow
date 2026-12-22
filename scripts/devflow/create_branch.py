"""작업 브랜치(feature|bugfix|hotfix/AB{id})를 만든다. 티켓 번호 지정(run)과 대기 티켓 조회(run_pending)."""
from .config import emit_summary
from .github import GitHubError
from .policy import WORK_KINDS, normalize_ticket_id
from .ticket import PENDING_LIMIT, TicketError, split_repos, work_type_of


def _result(ticket_id, branch, base, status, message):
    return {"ticket": ticket_id, "branch": branch, "base": base, "status": status, "message": message}


def create_one(gh, source, cfg, raw_id, type_override, base_override, dry_run, report_exists=True):
    """브랜치를 만들고(또는 이유를 정하고) 결과를 티켓 Discussion 에 남긴다. dry-run 은 남기지 않는다."""
    tid = normalize_ticket_id(raw_id)
    if not tid:
        return _result(raw_id, None, None, "error", "티켓 번호 형식이 아닙니다. 예: 10001 또는 AB10001")

    ticket = source.get(tid)
    result = _create(gh, source, cfg, tid, ticket, type_override, base_override, dry_run, report_exists)
    if not dry_run and ticket is not None:
        _leave_comment(gh, source, ticket, result)
    return result


def _leave_comment(gh, source, ticket, result):
    if result["status"] in ("created", "exists"):
        # 생성과 재실행의 문구를 같게 해 같은 글이 두 번 남지 않게 한다.
        branch = result["branch"]
        text = (f"[devflow] 작업 브랜치: {branch} (저장소: {gh.name})\n"
                f"git fetch origin && git switch {branch}")
    elif result["status"] == "error" and ticket.repo:
        # Repository 를 적지 않은 티켓(번호를 잘못 입력한 무관한 티켓 등)에는 남기지 않는다.
        text = f"[devflow] 작업 브랜치를 만들지 못했습니다 (저장소: {gh.name})\n{result['message']}"
    else:
        return
    try:
        source.comment(ticket.id, text)
    except TicketError as e:  # 브랜치 처리 결과는 그대로 두고 알리기만 한다
        print(f"::warning::AB{ticket.id} {e}")


def _create(gh, source, cfg, tid, ticket, type_override, base_override, dry_run, report_exists):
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
        if ticket.body_type and ticket.type and ticket.body_type != ticket.type:
            return _result(tid, None, None, "error", f"티켓 필드의 작업 유형({ticket.type})과 본문 표식({ticket.body_type})이 다릅니다. 본문을 수정하세요.")
        wtype = wtype or type_override
        repos = split_repos(ticket.repo)
        if len(repos) > 1:
            return _result(tid, None, None, "error", f"티켓에는 Repository 를 1개만 입력해야 합니다({ticket.repo}). 여러 repo 는 티켓을 나누세요.")
        if repos and gh.name.lower() not in repos:
            return _result(tid, None, None, "error", f"티켓의 대상 Repository({ticket.repo})가 현재 저장소({gh.name})와 다릅니다.")
        if ticket.body_repo and ticket.repo and split_repos(ticket.body_repo) != repos:
            return _result(tid, None, None, "error", f"티켓 필드의 Repository({ticket.repo})와 본문 입력({ticket.body_repo})이 다릅니다. 본문을 수정하세요.")

    branch = f"{wtype}/AB{tid}"
    base = base_override or cfg["base_by_type"][wtype]
    base_sha = gh.get_branch_sha(base)
    if base_sha is None:
        return _result(tid, branch, base, "error", f"기준 브랜치 '{base}' 가 없습니다.")

    if gh.get_branch_sha(branch):
        if not dry_run and report_exists:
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


def _skip_reason(gh, ticket, work_types, pr_heads):
    """대기 티켓 중 처리하지 않을 이유. 처리 대상이면 None."""
    if "[TEMPLATE]" in (ticket.title or "").upper():
        return "템플릿 티켓(제목에 [TEMPLATE])"
    if ticket.type not in work_types:
        return f"대상 작업 유형이 아님({ticket.type or '없음'})"
    repos = split_repos(ticket.repo)
    if not repos:
        return "Repository 입력 없음"
    if gh.name.lower() not in repos:
        return "다른 저장소의 티켓"
    if ticket.created_branch:
        return f"생성 기록이 있음({ticket.created_branch})"
    if f"{ticket.type}/AB{ticket.id}" in pr_heads:
        return "이미 PR 이 있는 브랜치(병합 후 삭제했을 수 있어 다시 만들지 않음)"
    return None


def run_pending(gh, source, cfg, dry_run=True, days=None, out=print):
    """시작 상태인 티켓을 조회해, 이 저장소의 것만 브랜치를 만든다."""
    pending = cfg["pending"]
    days = pending["days"] if days is None else days
    tickets = source.list_pending(pending["states"], days)
    if len(tickets) >= PENDING_LIMIT:
        out(f"::warning::조회 결과가 {PENDING_LIMIT}건에 도달했습니다. 일부 티켓이 빠졌을 수 있으니 조회 기간을 줄이세요.")
    pr_heads = {p["head"]["ref"] for p in gh.list_pulls(state="all")} if tickets else set()

    results, skipped = [], []
    for t in tickets:
        reason = _skip_reason(gh, t, pending["work_types"], pr_heads)
        if reason:
            skipped.append((t.id, reason))
            continue
        try:
            results.append(create_one(gh, source, cfg, t.id, None, None, dry_run, report_exists=False))
        except (TicketError, GitHubError) as e:  # 한 건이 실패해도 나머지는 진행
            results.append(_result(t.id, None, None, "error", str(e)))

    out(f"대기 티켓 {len(tickets)}건 조회: 처리 {len(results)}건, 제외 {len(skipped)}건")
    for tid, reason in skipped:
        out(f"AB{tid}: 제외 - {reason}")
    for r in results:
        line = f"AB{r['ticket']}: {r['status']} - {r['message']}"
        out(f"::error::{line}" if r["status"] == "error" else line)
    summary = render_summary(results, dry_run)
    if skipped:
        rows = "\n".join(f"| AB{tid} | {reason} |" for tid, reason in skipped)
        summary += f"\n#### 제외한 티켓\n\n| 티켓 | 이유 |\n| :-- | :-- |\n{rows}\n"
    emit_summary(summary)
    return 1 if any(r["status"] == "error" for r in results) else 0
