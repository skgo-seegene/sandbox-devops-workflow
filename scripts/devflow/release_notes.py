"""릴리즈 노트(md)와 manifest v0(json) 생성. 같은 입력이면 같은 결과가 나온다(멱등)."""
import json
import os
from datetime import datetime, timedelta, timezone

from .config import emit_summary
from .policy import normalize_ticket_id, parse_branch, tickets_in_text
from .release_start import batch_labels, current_batch
from .versioning import bump, highest_level, latest_tag, level_between, parse_version, previous_tag

KST = timezone(timedelta(hours=9))
SECTIONS = (("feature", "기능"), ("bugfix", "버그 수정"), ("hotfix", "Hotfix"))


def collect(source, cfg, batch):
    """현재 release 묶음의 PR 을 티켓 단위로 묶는다."""
    groups = {}
    for p in batch:
        head = parse_branch(p["head"]["ref"], cfg)
        found = tickets_in_text(p["title"]) or ([head.ticket] if head.ticket else [])
        if not found:
            continue
        g = groups.setdefault(found[0], {"id": found[0], "kinds": set(), "prs": [], "titles": []})
        g["kinds"].add(head.kind)
        g["prs"].append(p["number"])
        g["titles"].append(p["title"])

    tickets = []
    for tid in sorted(groups, key=int):
        g = groups[tid]
        t = source.get(tid)
        kind = t.type if t and t.type in ("feature", "bugfix", "hotfix") else sorted(g["kinds"])[0]
        title = t.title if t and t.title else _strip_ticket(g["titles"][0], tid)
        tickets.append({"id": tid, "type": kind, "title": title, "prs": sorted(set(g["prs"]))})
    return tickets


def _strip_ticket(title, tid):
    return title.replace(f"AB#{tid}", "").strip(" -:") or title


def build_data(gh, cfg, source, version=None, service=None, release_id=None, release_ticket=None,
               deployment_ticket=None, uat_date=None, build_mode=None, now=None):
    """현재 release 묶음으로 노트 데이터를 만든다. version 을 주지 않으면 Label 로 예상 버전을 계산한다."""
    branch = cfg["branches"]["release_name"]
    sha = gh.get_branch_sha(branch)
    if sha is None:
        raise ValueError(f"release 브랜치가 없습니다: {branch}")
    batch = current_batch(gh, cfg)
    if not batch:
        raise ValueError("release 에 담긴 PR 이 없습니다.")
    tags = gh.list_tags()
    if version:
        v = parse_version(version)
        if v is None:
            raise ValueError(f"버전 형식이 아닙니다: {version}")
    else:
        level = highest_level(batch_labels(batch, cfg))
        if level is None:
            raise ValueError("묶음의 PR 에 증가 유형 Label 이 없어 예상 버전을 계산할 수 없습니다. 버전을 직접 지정하세요.")
        v = bump(latest_tag(tags), level)
    prev = previous_tag(tags, v)
    now = now or datetime.now(KST)
    return {
        "release_id": release_id or str(v),
        "version": str(v),
        "version_confirmed": str(v) in tags,
        "branch": branch,
        "service": service or gh.name,
        "source_sha": sha,
        "previous": str(prev) if prev else None,
        "bump": level_between(prev, v),
        "release_ticket": release_ticket,
        "deployment_ticket": deployment_ticket,
        "uat_date": uat_date,
        "build_mode": build_mode,
        "created_at": now.isoformat(timespec="seconds"),
        "tickets": collect(source, cfg, batch),
    }


def _ref(value):
    if not value:
        return "-"
    return f"AB#{normalize_ticket_id(value) or value}"


def render_notes(d):
    pr_total = sum(len(t["prs"]) for t in d["tickets"])
    lines = [
        f"# Release {d['release_id']}",
        "",
        "| 항목 | 내용 |",
        "| :--- | :--- |",
        f"| Release ID | {d['release_id']} |",
        f"| Release Ticket | {_ref(d['release_ticket'])} |",
        f"| Deployment Ticket | {_ref(d['deployment_ticket'])} |",
        f"| UAT 검증 | {d['uat_date'] + ' (UAT 결과: Passed)' if d['uat_date'] else '(미기입)'} |",
        "| 운영 반영 | (확정 시 자동 기입) |",
        "",
        "## 포함 서비스",
        "",
        "| 서비스 | 버전 | release 브랜치 | 증가 유형 | 직전 운영 버전 |",
        "| :--- | :--- | :--- | :--- | :--- |",
        f"| {d['service']} | {d['version']}{'' if d['version_confirmed'] else ' (예정)'} | {d['branch']} | {d['bump']} | {d['previous'] or '(없음)'} |",
        "",
    ]
    for kind, label in SECTIONS:
        lines.append(f"## {label}")
        items = [t for t in d["tickets"] if t["type"] == kind]
        if not items:
            lines.append("- (없음)")
        for t in items:
            prs = ", ".join(f"#{n}" for n in t["prs"])
            lines.append(f"- AB#{t['id']} {t['title']} — {d['service']} ({prs})")
        lines.append("")
    lines += [
        "## 참고",
        f"- 변경 티켓 {len(d['tickets'])}건 / PR {pr_total}건",
        f"- 롤백 대상: {d['service']} {d['previous']}" if d["previous"] else "- 롤백 대상: (직전 Tag 없음)",
        f"- manifest: manifest_{d['release_id']}.json",
    ]
    return "\n".join(lines) + "\n"


def build_manifest(d):
    """manifest v0: 이미지·digest 없이 버전·소스·포함 티켓만 담는다."""
    service = {"name": d["service"], "version": d["version"], "versionConfirmed": d["version_confirmed"], "sourceSha": d["source_sha"]}
    if d["build_mode"]:
        service["buildMode"] = d["build_mode"]
    return {
        "manifestVersion": 0,
        "release": d["release_id"],
        "releaseTicket": _ref(d["release_ticket"]) if d["release_ticket"] else None,
        "createdAt": d["created_at"],
        "services": [service],
        "tickets": [
            {"id": f"AB#{t['id']}", "type": t["type"], "title": t["title"], "prs": t["prs"]}
            for t in d["tickets"]
        ],
    }


def write_files(d, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    notes_path = os.path.join(out_dir, f"release_{d['release_id']}.md")
    manifest_path = os.path.join(out_dir, f"manifest_{d['release_id']}.json")
    with open(notes_path, "w", encoding="utf-8") as f:
        f.write(render_notes(d))
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(build_manifest(d), f, ensure_ascii=False, indent=2)
        f.write("\n")
    return notes_path, manifest_path


def publish_draft(gh, d, notes):
    """GitHub Release 초안을 만들거나 갱신한다(게시는 하지 않는다)."""
    tag = d["version"]
    name = f"Release {d['release_id']}"
    for r in gh.list_releases():
        if r.get("tag_name") == tag and r.get("draft"):
            gh.update_release(r["id"], name, notes)
            return "updated"
    gh.create_release(tag, d["branch"], name, notes, draft=True)
    return "created"


def run(gh, cfg, source, version=None, service=None, out_dir=".flow-out", draft=False, out=print, **meta):
    data = build_data(gh, cfg, source, version, service, **meta)
    notes_path, manifest_path = write_files(data, out_dir)
    notes = render_notes(data)
    out(f"릴리즈 노트: {notes_path}")
    out(f"manifest: {manifest_path}")
    emit_summary(notes)
    if draft:
        out(f"GitHub Release 초안: {publish_draft(gh, data, notes)}")
    return 0
