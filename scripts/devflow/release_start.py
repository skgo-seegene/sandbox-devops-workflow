"""release 시작: 담을 티켓을 받아 release 브랜치에 PR 로 담는다. (release 는 단일 브랜치)

- release 는 한 번에 한 묶음만 쓴다. 묶음이 main 에 병합되면 release 는 main 과 같아져 다시 비는(idle) 상태가 된다.
- mode=start: 비어 있는 release 를 main 기준으로 맞추고 새 묶음을 시작한다.
- mode=add:   진행 중인 묶음에 브랜치를 더 담는다(UAT 수정 등).
- 티켓을 주지 않으면 담을 수 있는 후보와 release 상태만 보여 준다.
- 버전은 만들지 않는다. "이 묶음이면 vX.Y.Z" 는 예상값이고, Tag 는 main 병합 시 만든다.
"""
import json
import os
import re

from .config import emit_output, emit_summary
from .policy import normalize_ticket_id, parse_branch
from .versioning import bump, bump_labels, highest_level, latest_tag

_IN = ("behind", "identical")  # base...head 에서 head 가 base 에 이미 포함
VERSION_LABEL = re.compile(r"^v\d+\.\d+\.\d+$")
VERSION_MARK = "<!-- devflow:expected-version -->"


def _in_main(gh, cfg, ref_or_sha):
    return gh.compare_status(cfg["release_base"], ref_or_sha) in _IN


def _merged_develop_prs(gh, cfg):
    prs = gh.list_pulls(state="closed", base=cfg["branches"]["develop"])
    merged = [p for p in prs if p.get("merged_at")]
    merged.sort(key=lambda p: p["merged_at"])
    return merged


def release_state(gh, cfg):
    """release 가 비어 있는지(idle) 확인한다. idle = main 에 없는 커밋도, 열린 PR 도 없음."""
    rb = cfg["branches"]["release_name"]
    sha = gh.get_branch_sha(rb)
    if sha is None:
        return {"exists": False, "sha": None, "idle": True}
    open_prs = gh.list_pulls(state="open", base=rb)
    return {"exists": True, "sha": sha, "idle": _in_main(gh, cfg, sha) and not open_prs}


def current_batch(gh, cfg):
    """진행 중인 묶음: release 로 향한 feature·bugfix PR 중 아직 main 에 없는 것."""
    batch = []
    for p in gh.list_pulls(state="all", base=cfg["branches"]["release_name"]):
        if p["state"] == "closed" and not p.get("merged_at"):
            continue
        if parse_branch(p["head"]["ref"], cfg).kind not in ("feature", "bugfix"):
            continue
        if p["state"] == "closed" and _in_main(gh, cfg, p["head"]["sha"]):
            continue  # 이전 묶음
        batch.append(p)
    return batch


def batch_labels(batch, cfg):
    out = []
    for p in batch:
        out += bump_labels([l["name"] for l in p.get("labels", [])], cfg["labels"]["bump"])
    return out


def list_candidates(gh, cfg, batch=None):
    """develop 에 병합됐고, 브랜치가 남아 있으며, 현재 묶음·main 어디에도 없는 작업 브랜치."""
    batch = current_batch(gh, cfg) if batch is None else batch
    taken = {p["head"]["ref"] for p in batch}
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
        if sha is None or _in_main(gh, cfg, sha):
            continue
        out.append(p)
    return out


def resolve_selection(gh, cfg, ticket_ids, batch):
    """티켓마다 담을 PR 을 찾고 게이트(G7)를 확인한다. (선택 목록, 오류 목록) 반환."""
    merged = _merged_develop_prs(gh, cfg)
    taken = {p["head"]["ref"] for p in batch}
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
            errors.append(f"AB{tid}: 이미 현재 release 묶음에 담겨 있습니다.")
            continue
        sha = gh.get_branch_sha(ref)
        if sha is None:
            errors.append(f"AB{tid}: 브랜치 {ref} 가 삭제되어 release PR 을 만들 수 없습니다.")
            continue
        if gh.compare_status(cfg["branches"]["develop"], sha) not in _IN:
            errors.append(f"AB{tid}: {ref} 의 끝 커밋이 develop 에 없습니다(G7). 스쿼시 병합이면 이 방식으로 담을 수 없습니다.")
            continue
        if _in_main(gh, cfg, sha):
            errors.append(f"AB{tid}: {ref} 는 이미 main 에 포함되어 있습니다.")
            continue
        labels = bump_labels([l["name"] for l in pr.get("labels", [])], bump_names)
        if len(labels) != 1:
            errors.append(f"AB{tid}: 원본 PR #{pr['number']} 의 증가 유형 Label 이 {len(labels)}개입니다(1개 필요).")
            continue
        picked.append({"ticket": tid, "branch": ref, "pr": pr["number"], "title": pr["title"], "label": labels[0], "sha": sha})
    return picked, errors


def expected_version(gh, cfg, labels):
    """묶음의 Label 중 최상위를 최신 Tag 에 적용한 예상 버전. (최신 Tag, 증가 유형, 예상 버전)"""
    current = latest_tag(gh.list_tags())
    level = highest_level(labels)
    return current, level, (bump(current, level) if level else None)


def render_status(state, batch):
    if state["idle"]:
        head = "release 상태: **사용 가능**(main 과 같음, 진행 중인 묶음 없음)"
    else:
        head = f"release 상태: **사용 중**(진행 중인 묶음 {len(batch)}건) — 추가는 mode=add"
    return head


def render_candidates(cands, state, batch):
    lines = ["### release 에 담을 수 있는 후보", "", render_status(state, batch), ""]
    if not cands:
        return "\n".join(lines + ["후보가 없습니다."]) + "\n"
    lines += ["| 티켓 | 브랜치 | PR | 제목 |", "| :-- | :-- | :-- | :-- |"]
    for p in cands:
        tid = p["head"]["ref"].split("/AB", 1)[1]
        lines.append(f"| AB{tid} | {p['head']['ref']} | #{p['number']} | {p['title']} |")
    lines += ["", "담을 티켓을 `tickets` 입력(쉼표 구분)에 넣고 다시 실행하세요."]
    return "\n".join(lines) + "\n"


def render_preview(mode, current, level, new, picked, batch, dry_run):
    kind = "미리보기(dry-run, 생성 없음)" if dry_run else "구성"
    lines = [
        f"### release {kind} ({mode}): 이 묶음이면 예상 **{new}**",
        "",
        f"- 최신 Tag: {current}",
        f"- 묶음의 Label 중 최상위: {level} → {new}",
        "- 버전(Tag)은 main 병합 시 확정됩니다. 지금 만들지 않습니다.",
        "",
        "| 구분 | 티켓 | 브랜치 | PR | Label |",
        "| :-- | :-- | :-- | :-- | :-- |",
    ]
    for p in batch:
        tid = p["head"]["ref"].split("/AB", 1)[1]
        lab = bump_labels([l["name"] for l in p.get("labels", [])], ["major", "minor", "patch"])
        lines.append(f"| 기존 | AB{tid} | {p['head']['ref']} | #{p['number']} | {', '.join(lab) or '-'} |")
    for p in picked:
        lines.append(f"| 신규 | AB{p['ticket']} | {p['branch']} | #{p['pr']} | {p['label']} |")
    return "\n".join(lines) + "\n"


def mark_expected_version(gh, prs, current, level, new, out=print):
    """묶음의 모든 release PR 에 예상 버전을 라벨(vX.Y.Z)과 코멘트로 남긴다. 다시 실행해도 같은 결과(멱등)."""
    body = (
        f"{VERSION_MARK}\n**예상 버전: {new}**\n\n"
        f"- 최신 Tag: {current}\n- 묶음의 Label 최상위: {level}\n"
        "- 아직 확정된 버전이 아닙니다. `main` 병합 시 Tag 로 확정됩니다.\n"
    )
    for p in prs:
        n = p["number"]
        try:
            names = [l["name"] for l in p.get("labels", [])]
            for old in names:
                if VERSION_LABEL.match(old) and old != str(new):
                    gh.remove_label(n, old)
            if str(new) not in names:
                gh.add_labels(n, [str(new)])
            existing = next((c for c in gh.list_comments(n) if VERSION_MARK in (c.get("body") or "")), None)
            if existing:
                gh.update_comment(existing["id"], body)
            else:
                gh.create_comment(n, body)
        except Exception as e:  # 표시 실패가 release 구성을 막지 않게 한다
            out(f"::warning::PR #{n} 에 예상 버전 표시 실패: {e}")


def _pr_title(p):
    return p["title"] if f"AB#{p['ticket']}" in p["title"] else f"AB#{p['ticket']} {p['title']}"


def run(gh, cfg, tickets, mode="start", dry_run=True, out_dir=None, out=print):
    rb = cfg["branches"]["release_name"]
    base = cfg["release_base"]
    ids = [t for t in (x.strip() for x in (tickets or "").replace(";", ",").split(",")) if t]
    state = release_state(gh, cfg)
    batch = current_batch(gh, cfg)

    if not ids:
        text = render_candidates(list_candidates(gh, cfg, batch), state, batch)
        out(text)
        emit_summary(text)
        return 0

    if mode == "start" and not state["idle"]:
        out(f"::error::release 가 사용 중입니다(진행 중인 묶음 {len(batch)}건). 현재 묶음에 더 담으려면 mode=add, 아니면 main 병합 후 다시 시작하세요.")
        return 1
    if mode == "add" and state["idle"]:
        out("::error::진행 중인 묶음이 없습니다. 새로 시작하려면 mode=start 로 실행하세요.")
        return 1
    if mode not in ("start", "add"):
        out(f"::error::mode 는 start 또는 add 여야 합니다: {mode}")
        return 1

    picked, errors = resolve_selection(gh, cfg, ids, batch if mode == "add" else [])
    if errors:
        for e in errors:
            out(f"::error::{e}")
        emit_summary("### release 구성 실패\n\n" + "\n".join(f"- {e}" for e in errors))
        return 1

    labels = [p["label"] for p in picked] + (batch_labels(batch, cfg) if mode == "add" else [])
    current, level, new = expected_version(gh, cfg, labels)
    preview = render_preview(mode, current, level, new, picked, batch if mode == "add" else [], dry_run)
    out(preview)
    emit_summary(preview)
    plan = {"mode": mode, "release_branch": rb, "base": base, "expected_version": str(new), "level": level, "tickets": picked}

    if dry_run:
        _write_plan(plan, out_dir)
        return 0

    base_sha = gh.get_branch_sha(base)
    if base_sha is None:
        out(f"::error::기준 브랜치 '{base}' 가 없습니다.")
        return 1
    if mode == "start":
        if not state["exists"]:
            gh.create_branch(rb, base_sha)
            out(f"{rb} 생성 ({base} {base_sha[:7]})")
        elif state["sha"] != base_sha:
            gh.update_branch(rb, base_sha)  # 비어 있으면 release 는 main 의 조상이므로 빨리감기만 일어난다
            out(f"{rb} 를 {base} 로 맞춤 ({base_sha[:7]})")

    failed = []
    marked = list(batch) if mode == "add" else []
    for p in picked:
        body = (
            "release 묶음에 담는 PR 입니다.\n\n"
            f"- 원본 PR: #{p['pr']}\n- 티켓: AB#{p['ticket']}\n- 증가 유형: {p['label']}\n"
        )
        try:
            created = gh.create_pull(p["branch"], rb, _pr_title(p), body)
            gh.add_labels(created["number"], [p["label"]])
            p["release_pr"] = created["number"]
            marked.append({"number": created["number"], "labels": [{"name": p["label"]}]})
            out(f"AB{p['ticket']}: release PR #{created['number']} 생성")
        except Exception as e:
            failed.append(p["ticket"])
            out(f"::error::AB{p['ticket']}: release PR 생성 실패 - {e}")

    mark_expected_version(gh, marked, current, level, new, out)
    plan["failed"] = failed
    _write_plan(plan, out_dir)
    emit_output("expected_version", str(new))
    return 1 if failed else 0


def _write_plan(plan, out_dir):
    if not out_dir:
        return
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "release_plan.json"), "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)
        f.write("\n")
