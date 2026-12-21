"""PR 정책 검증. warn 모드는 코멘트만 남기고 통과, enforce 모드는 위반 시 실패한다."""
from .config import emit_summary
from .policy import PrFacts, WORK_KINDS, check_pr, has_errors, parse_branch
from .versioning import bump_labels

ICON = {"error": "❌", "warn": "⚠️"}


def build_facts(gh, pull, cfg):
    head_ref = pull["head"]["ref"]
    base_ref = pull["base"]["ref"]
    head_repo = pull["head"].get("repo")
    is_fork = head_repo is None or head_repo["full_name"] != pull["base"]["repo"]["full_name"]
    head = parse_branch(head_ref, cfg)
    base = parse_branch(base_ref, cfg)

    files = []
    if head.kind == "hotfix" and not is_fork:
        files = gh.list_pull_files(pull["number"])

    head_in_develop = None
    if head.kind in ("feature", "bugfix") and base.kind == "release" and not is_fork:
        try:
            status = gh.compare_status(cfg["branches"]["develop"], pull["head"]["sha"])
            head_in_develop = status in ("behind", "identical")
        except Exception as e:  # 비교 실패는 경고로만 다룬다
            print(f"::warning::develop 포함 여부 확인 실패: {e}")

    return PrFacts(
        head=head_ref,
        base=base_ref,
        title=pull["title"],
        labels=[l["name"] for l in pull.get("labels", [])],
        files=files,
        is_fork=is_fork,
        head_in_develop=head_in_develop,
    )


def render_comment(findings, mode, marker):
    errors = [f for f in findings if f.level == "error"]
    if not findings:
        head = "✅ 통과"
    elif errors:
        head = "❌ 위반 있음"
    else:
        head = "⚠️ 경고 있음"
    lines = [marker, f"### PR 정책 검증 — {head}", ""]
    if mode == "warn":
        lines += ["> 경고 모드입니다. 위반이 있어도 병합은 차단되지 않습니다.", ""]
    if findings:
        lines += ["| 구분 | 코드 | 내용 |", "| :-: | :-- | :-- |"]
        for f in findings:
            lines.append(f"| {ICON[f.level]} | {f.code} | {f.message} |")
    else:
        lines.append("모든 규칙을 만족합니다.")
    return "\n".join(lines) + "\n"


def upsert_comment(gh, number, body, marker, has_findings):
    existing = next((c for c in gh.list_comments(number) if marker in (c.get("body") or "")), None)
    if existing:
        gh.update_comment(existing["id"], body)
    elif has_findings:
        gh.create_comment(number, body)


def run(gh, number, cfg, mode="warn", out=print):
    """종료 코드를 돌려준다. enforce 모드에서 위반이 있으면 1."""
    pull = gh.get_pull(number)

    # Label 자동 부여(정책에서 켠 경우): 브랜치 유형별 기본값을 한 번만 붙인다.
    head = parse_branch(pull["head"]["ref"], cfg)
    if cfg["labels"].get("auto_assign") and head.kind in WORK_KINDS:
        current = [l["name"] for l in pull.get("labels", [])]
        if not bump_labels(current, cfg["labels"]["bump"]):
            default = cfg["labels"]["default_by_type"][head.kind]
            gh.add_labels(number, [default])
            pull["labels"] = list(pull.get("labels", [])) + [{"name": default}]
            out(f"Label 자동 부여: {default}")

    findings = check_pr(build_facts(gh, pull, cfg), cfg)
    marker = cfg["comment_marker"]
    body = render_comment(findings, mode, marker)

    for f in findings:
        out(f"::{'error' if f.level == 'error' else 'warning'}::[{f.code}] {f.message}")
    if not findings:
        out("PR 정책 검증 통과")

    upsert_comment(gh, number, body, marker, bool(findings))
    emit_summary(body.replace(marker + "\n", ""))

    if mode == "enforce" and has_errors(findings):
        return 1
    return 0
