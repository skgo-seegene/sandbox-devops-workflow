"""release 시작: 담을 티켓을 받아 버전을 산정하고 release/vX.Y.Z 와 release PR 을 만든다.

- 티켓을 주지 않으면 담을 수 있는 후보 목록만 보여 준다.
- dry-run(기본) 은 "이 선택이면 vX.Y.Z" 미리보기까지만 한다. 확인 후 dry-run 을 끄고 다시 실행한다.
"""
import json
import os

from .config import emit_output, emit_summary
from .policy import normalize_ticket_id, parse_branch
from .versioning import bump, bump_labels, highest_level, latest_reserved

_IN_BRANCH = ("behind", "identical")  # base...head 에서 head 가 base 에 이미 포함


def _merged_develop_prs(gh, cfg):
    prs = gh.list_pulls(state="closed", base=cfg["branches"]["develop"])
    merged = [p for p in prs if p.get("merged_at")]
    merged.sort(key=lambda p: p["merged_at"])
    return merged


def _branches_in_releases(gh, cfg):
    """열린 release 브랜치에 이미 PR 로 담긴 작업 브랜치 {브랜치: release 브랜치}."""
    taken = {}
    for rb in gh.list_branches(cfg["branches"]["release_prefix"]):
        if parse_branch(rb, cfg).kind != "release":
            continue
        for p in gh.list_pulls(state="all", base=rb):
            if p["state"] == "closed" and not p.get("merged_at"):
                continue
            taken[p["head"]["ref"]] = rb
    return taken


def list_candidates(gh, cfg):
    """develop 에 병합됐고, 브랜치가 남아 있으며, 어떤 release·main 에도 아직 없는 작업 브랜치."""
    taken = _branches_in_releases(gh, cfg)
    latest = {}
    for p in _merged_develop_prs(gh, cfg):
        ref = p["head"]["ref"]
        if parse_branch(ref, cfg).kind in ("feature", "bugfix"):
            latest[ref] = p
    out = []
    for ref, p in latest.items():
        if ref in taken:
            continue
        sha = gh.get_branch_sha(ref)
        if sha is None:
            continue
        if gh.compare_status(cfg["release_base"], sha) in _IN_BRANCH:
            continue  # 이미 main 에 있음
        out.append(p)
    return out


def resolve_selection(gh, cfg, ticket_ids):
    """티켓마다 담을 PR 을 찾고 게이트(G7)를 확인한다. (선택 목록, 오류 목록) 반환."""
    merged = _merged_develop_prs(gh, cfg)
    taken = _branches_in_releases(gh, cfg)
    bump_names = cfg["labels"]["bump"]
    picked, errors = [], []
    for raw in ticket_ids:
        tid = normalize_ticket_id(raw)
        if not tid:
            errors.append(f"{raw}: 티켓 번호 형식이 아닙니다.")
            continue
        refs = {f"feature/AB{tid}", f"bugfix/AB{tid}"}
        cands = [p for p in merged if p["head"]["ref"] in refs]
        if not cands:
            errors.append(f"AB{tid}: develop 에 병합된 feature/bugfix PR 이 없습니다.")
            continue
        pr = cands[-1]
        ref = pr["head"]["ref"]
        if ref in taken:
            errors.append(f"AB{tid}: 이미 {taken[ref]} 에 담겨 있습니다.")
            continue
        sha = gh.get_branch_sha(ref)
        if sha is None:
            errors.append(f"AB{tid}: 브랜치 {ref} 가 삭제되어 release PR 을 만들 수 없습니다.")
            continue
        if gh.compare_status(cfg["branches"]["develop"], sha) not in _IN_BRANCH:
            errors.append(f"AB{tid}: {ref} 의 끝 커밋이 develop 에 없습니다(G7). 스쿼시 병합이면 이 방식으로 담을 수 없습니다.")
            continue
        labels = bump_labels([l["name"] for l in pr.get("labels", [])], bump_names)
        if len(labels) != 1:
            errors.append(f"AB{tid}: 원본 PR #{pr['number']} 의 증가 유형 Label 이 {len(labels)}개입니다(1개 필요).")
            continue
        picked.append({"ticket": tid, "branch": ref, "pr": pr["number"], "title": pr["title"], "label": labels[0], "sha": sha})
    return picked, errors


def plan_version(gh, cfg, picked):
    tags = gh.list_tags()
    reserved = gh.list_branches(cfg["branches"]["release_prefix"])
    current = latest_reserved(tags, reserved)
    level = highest_level([p["label"] for p in picked])
    return current, level, bump(current, level)


def render_candidates(cands):
    lines = ["### release 에 담을 수 있는 후보", ""]
    if not cands:
        return "\n".join(lines + ["후보가 없습니다."]) + "\n"
    lines += ["| 티켓 | 브랜치 | PR | 제목 |", "| :-- | :-- | :-- | :-- |"]
    for p in cands:
        tid = p["head"]["ref"].split("/AB", 1)[1]
        lines.append(f"| AB{tid} | {p['head']['ref']} | #{p['number']} | {p['title']} |")
    lines.append("")
    lines.append("담을 티켓을 `tickets` 입력(쉼표 구분)에 넣고 다시 실행하세요.")
    return "\n".join(lines) + "\n"


def render_preview(current, level, new, picked, dry_run):
    mode = "미리보기(dry-run, 생성 없음)" if dry_run else "생성"
    lines = [
        f"### release {mode}: 이 선택이면 **{new}**",
        "",
        f"- 기준 버전(최신 Tag·예약 중 최댓값): {current}",
        f"- 포함 Label 중 최상위: {level} → {new}",
        f"- release 브랜치: `release/{new}`",
        "",
        "| 티켓 | 브랜치 | 원본 PR | Label |",
        "| :-- | :-- | :-- | :-- |",
    ]
    for p in picked:
        lines.append(f"| AB{p['ticket']} | {p['branch']} | #{p['pr']} | {p['label']} |")
    return "\n".join(lines) + "\n"


def _pr_title(p):
    return p["title"] if f"AB#{p['ticket']}" in p["title"] else f"AB#{p['ticket']} {p['title']}"


def run(gh, cfg, tickets, dry_run=True, base=None, out_dir=None, out=print):
    base = base or cfg["release_base"]
    ids = [t for t in (x.strip() for x in (tickets or "").replace(";", ",").split(",")) if t]

    if not ids:
        text = render_candidates(list_candidates(gh, cfg))
        out(text)
        emit_summary(text)
        return 0

    picked, errors = resolve_selection(gh, cfg, ids)
    if errors:
        for e in errors:
            out(f"::error::{e}")
        emit_summary("### release 구성 실패\n\n" + "\n".join(f"- {e}" for e in errors))
        return 1

    current, level, new = plan_version(gh, cfg, picked)
    branch = f"release/{new}"
    if gh.get_branch_sha(branch) or str(new) in gh.list_tags():
        out(f"::error::{new} 는 이미 예약되었거나 Tag 가 있습니다.")
        return 1

    preview = render_preview(current, level, new, picked, dry_run)
    out(preview)
    emit_summary(preview)
    plan = {"version": str(new), "branch": branch, "base": base, "level": level, "tickets": picked}

    if dry_run:
        _write_plan(plan, out_dir)
        return 0

    base_sha = gh.get_branch_sha(base)
    if base_sha is None:
        out(f"::error::기준 브랜치 '{base}' 가 없습니다.")
        return 1
    gh.create_branch(branch, base_sha)
    out(f"{branch} 생성 ({base} {base_sha[:7]})")

    failed = []
    for p in picked:
        body = (
            f"release `{new}` 에 담는 PR 입니다.\n\n"
            f"- 원본 PR: #{p['pr']}\n- 티켓: AB#{p['ticket']}\n- 증가 유형: {p['label']}\n"
        )
        try:
            created = gh.create_pull(p["branch"], branch, _pr_title(p), body)
            gh.add_labels(created["number"], [p["label"]])
            p["release_pr"] = created["number"]
            out(f"AB{p['ticket']}: release PR #{created['number']} 생성")
        except Exception as e:
            failed.append(p["ticket"])
            out(f"::error::AB{p['ticket']}: release PR 생성 실패 - {e}")

    plan["failed"] = failed
    _write_plan(plan, out_dir)
    emit_output("version", str(new))
    emit_output("release_branch", branch)
    return 1 if failed else 0


def _write_plan(plan, out_dir):
    if not out_dir:
        return
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "release_plan.json"), "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)
        f.write("\n")
