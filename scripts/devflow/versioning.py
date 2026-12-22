"""버전 산정: 선택된 PR 의 Label 중 최상위(major > minor > patch)를 최신 버전에 적용한다."""
import re
from dataclasses import dataclass

LEVELS = {"patch": 0, "minor": 1, "major": 2}
_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


@dataclass(frozen=True, order=True)
class Version:
    major: int
    minor: int
    patch: int

    def __str__(self):
        return f"v{self.major}.{self.minor}.{self.patch}"


ZERO = Version(0, 0, 0)


def parse_version(text):
    """'v1.2.3' 또는 '1.2.3' -> Version. 형식이 아니면 None."""
    m = _VERSION_RE.match((text or "").strip())
    if not m:
        return None
    return Version(int(m.group(1)), int(m.group(2)), int(m.group(3)))


def bump(version, level):
    if level == "major":
        return Version(version.major + 1, 0, 0)
    if level == "minor":
        return Version(version.major, version.minor + 1, 0)
    if level == "patch":
        return Version(version.major, version.minor, version.patch + 1)
    raise ValueError(f"알 수 없는 증가 유형: {level}")


def bump_labels(labels, allowed):
    """라벨 목록에서 증가 유형 라벨만 소문자로 추려 돌려준다."""
    allowed = {a.lower() for a in allowed}
    return [l.lower() for l in labels if l.lower() in allowed]


def highest_level(levels):
    """증가 유형 목록 중 최상위. 비어 있으면 None."""
    levels = [l for l in levels if l in LEVELS]
    if not levels:
        return None
    return max(levels, key=lambda l: LEVELS[l])


def level_between(previous, current):
    """두 버전 사이의 증가 유형 (표시용)."""
    if previous is None or current.major != previous.major:
        return "major"
    if current.minor != previous.minor:
        return "minor"
    return "patch"


def latest_tag(tags):
    """최신 Tag 버전. 버전 형식의 Tag 가 없으면 v0.0.0."""
    found = [v for v in (parse_version(t) for t in tags) if v]
    return max(found) if found else ZERO


def previous_tag(tags, version):
    """version 보다 낮은 Tag 중 최댓값(직전 운영 버전). 없으면 None."""
    lower = [v for v in (parse_version(t) for t in tags) if v and v < version]
    return max(lower) if lower else None
