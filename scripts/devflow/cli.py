import argparse
import json
import os
import sys

from . import create_branch, release_notes, release_start, validate_pr
from .config import ROOT, load_config
from .github import GitHub, GitHubError
from .ticket import TicketError, make_ticket_source


def _bool(text):
    return str(text).strip().lower() in ("1", "true", "yes", "y")


def _gh(args):
    repo = args.repo or os.environ.get("GITHUB_REPOSITORY")
    if not repo:
        raise SystemExit("저장소를 알 수 없습니다. --repo owner/name 또는 GITHUB_REPOSITORY 를 지정하세요.")
    return GitHub(repo)


def build_parser():
    p = argparse.ArgumentParser(prog="flow.py", description="브랜치 전략·release 자동화 도구")
    p.add_argument("--repo", help="owner/name (기본: GITHUB_REPOSITORY)")
    p.add_argument("--policy", help="정책 파일 경로 (기본: config/policy.json)")
    sub = p.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate-pr", help="PR 정책 검증")
    v.add_argument("--pr", type=int, required=True)
    v.add_argument("--mode", choices=["warn", "enforce"], default="warn")

    c = sub.add_parser("create-branch", help="티켓 번호로 작업 브랜치 생성")
    c.add_argument("--tickets", required=True, help="쉼표 구분. 예: 10001,AB10002")
    c.add_argument("--type", dest="work_type", help="feature|bugfix|hotfix (티켓에 없을 때)")
    c.add_argument("--base", help="기준 브랜치(기본: 유형별 정책)")
    c.add_argument("--dry-run", default="true", help="true|false (기본 true)")

    q = sub.add_parser("create-branch-pending", help="시작 상태인 티켓을 조회해 이 저장소의 작업 브랜치 생성")
    q.add_argument("--dry-run", default="true", help="true|false (기본 true)")
    q.add_argument("--days", default="", help="최근 며칠 안에 변경된 티켓만 (비우면 정책 기본값)")

    r = sub.add_parser("release-start", help="release 묶음 구성 (티켓 없으면 후보·상태만 표시)")
    r.add_argument("--tickets", default="", help="쉼표 구분. 비우면 후보만 표시")
    r.add_argument("--mode", choices=["start", "add"], default="start", help="start: 새 묶음, add: 진행 중인 묶음에 추가")
    r.add_argument("--dry-run", default="true", help="true|false (기본 true)")
    r.add_argument("--out", default=".flow-out")

    n = sub.add_parser("release-notes", help="릴리즈 노트·manifest v0 생성")
    n.add_argument("--version", help="예: v1.3.0 (비우면 Label 로 예상 버전 계산)")
    n.add_argument("--service", help="서비스 이름(기본: 저장소 이름)")
    n.add_argument("--release-id")
    n.add_argument("--release-ticket")
    n.add_argument("--deployment-ticket")
    n.add_argument("--uat-date")
    n.add_argument("--build-mode", help="예: build-per-env (프론트엔드)")
    n.add_argument("--out", default=".flow-out")
    n.add_argument("--draft", default="false", help="GitHub Release 초안 생성 true|false")

    sub.add_parser("sync-labels", help="config/labels.json 의 Label 을 저장소에 맞춤")
    return p


def sync_labels(gh, labels, out=print):
    existing = {l["name"].lower(): l for l in gh.list_labels()}
    for lb in labels:
        cur = existing.get(lb["name"].lower())
        if cur is None:
            gh.create_label(lb["name"], lb["color"], lb["description"])
            out(f"생성: {lb['name']}")
        elif cur["color"].lower() != lb["color"].lower() or (cur.get("description") or "") != lb["description"]:
            gh.update_label(cur["name"], lb["color"], lb["description"])
            out(f"갱신: {lb['name']}")
        else:
            out(f"유지: {lb['name']}")
    return 0


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    cfg = load_config(args.policy)
    gh = _gh(args)
    try:
        if args.command == "validate-pr":
            return validate_pr.run(gh, args.pr, cfg, mode=args.mode)
        if args.command == "create-branch":
            source = make_ticket_source(cfg, ROOT)
            return create_branch.run(
                gh, source, cfg, args.tickets, type_override=args.work_type,
                base_override=args.base, dry_run=_bool(args.dry_run),
            )
        if args.command == "create-branch-pending":
            source = make_ticket_source(cfg, ROOT)
            days = args.days.strip()
            if days and (not days.isdigit() or int(days) == 0):
                raise ValueError(f"--days 는 1 이상의 정수여야 합니다: {days}")
            return create_branch.run_pending(
                gh, source, cfg, dry_run=_bool(args.dry_run), days=int(days) if days else None,
            )
        if args.command == "release-start":
            return release_start.run(
                gh, cfg, args.tickets, mode=args.mode, dry_run=_bool(args.dry_run), out_dir=args.out,
            )
        if args.command == "release-notes":
            source = make_ticket_source(cfg, ROOT)
            return release_notes.run(
                gh, cfg, source, args.version, service=args.service, out_dir=args.out,
                draft=_bool(args.draft), release_id=args.release_id, release_ticket=args.release_ticket,
                deployment_ticket=args.deployment_ticket, uat_date=args.uat_date, build_mode=args.build_mode,
            )
        if args.command == "sync-labels":
            with open(os.path.join(ROOT, "config", "labels.json"), encoding="utf-8") as f:
                return sync_labels(gh, json.load(f))
    except (GitHubError, TicketError, ValueError) as e:
        print(f"::error::{e}")
        return 1
    return 2
