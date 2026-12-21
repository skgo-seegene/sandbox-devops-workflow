import json
import os

# scripts/devflow/config.py -> 저장소 루트
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def load_config(path=None):
    """정책 파일을 읽는다. 우선순위: 인자 > 환경변수 FLOW_POLICY > config/policy.json"""
    path = path or os.environ.get("FLOW_POLICY") or os.path.join(ROOT, "config", "policy.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def emit_summary(markdown):
    """GitHub Actions 실행 요약(Step Summary)에 마크다운을 덧붙인다."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        f.write(markdown.rstrip() + "\n\n")


def emit_output(name, value):
    """GitHub Actions 단계 출력(GITHUB_OUTPUT)을 기록한다."""
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"{name}={value}\n")
