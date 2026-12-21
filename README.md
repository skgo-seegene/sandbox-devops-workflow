# sandbox-devops-workflow

브랜치 전략·release 자동화를 검증하기 위한 **공용 워크플로우 저장소(샌드박스)** 입니다.
서비스 저장소(예: `sandbox-account-api`)는 얇은 호출 파일(`templates/caller/`)만 두고, 실제 규칙과 스크립트는 여기에 둡니다.

> 샌드박스입니다. 회사 소스·실제 티켓 번호·사내 서비스명·토큰을 넣지 마세요. 티켓은 `mock/tickets/` 의 가상 번호를 씁니다.

## 구성

| 기능 | 재사용 워크플로우 | 하는 일 |
| :-- | :-- | :-- |
| PR 정책 검증 | `pr-validation.yml` | 허용 경로·제목 `AB#`·Label 1개·hotfix DB 변경 금지를 검사하고 PR 에 코멘트. `warn`(경고만) / `enforce`(실패) |
| 작업 브랜치 생성 | `create-branch.yml` | 티켓 번호 → `feature·bugfix·hotfix/AB{번호}` 생성 (기본 dry-run) |
| release 시작 | `release-start.yml` | 담을 티켓 선택 → 버전 산정 → `release/vX.Y.Z` 와 release PR 생성 (기본 dry-run) |
| 릴리즈 노트·manifest | `release-notes.yml` | release 에 담긴 PR 로 노트(md)와 manifest v0(json) 생성 |
| 이 저장소 CI | `ci.yml` | 단위 테스트, 문법·YAML·JSON 검사 |

```
.github/workflows/   재사용 워크플로우 + ci.yml
scripts/flow.py      진입점 (validate-pr | create-branch | release-start | release-notes | sync-labels)
scripts/devflow/     규칙·GitHub 호출·티켓 조회·생성 로직 (표준 라이브러리만 사용)
config/policy.json   브랜치 정규식, 기준 브랜치, Label, DB 경로, ADO 필드 이름
config/labels.json   major / minor / patch
mock/tickets/        가상 티켓 (AB10001~10004, AB10009)
templates/           서비스 저장소로 복사할 caller 워크플로우, PR 템플릿
tests/               단위 테스트 (GitHub·ADO 는 메모리 가짜 객체)
```

## 규칙 요약

- 브랜치: `feature|bugfix|hotfix/AB{티켓번호}`, `release/vX.Y.Z`. 버전은 사람이 입력하지 않습니다.
- 허용 경로: feature·bugfix → develop, feature·bugfix → `release/v*`(끝 커밋이 develop 에 포함된 경우만), `release/v*` → main, hotfix → main, main → develop·release(동기화). 그 밖은 위반입니다. 전체 표는 `scripts/devflow/policy.py` 와 `tests/test_policy.py` 를 보세요.
- 버전: 담긴 PR 의 Label 중 최상위(major > minor > patch)를 **최신 Tag 와 열린 release 예약 중 최댓값**에 적용합니다. 열린 `release/v1.3.0` 이 있으면 다음은 그 위에서 계산해 겹치지 않습니다.
- Label 은 정확히 1개. hotfix 는 patch 만. `config/policy.json` 의 `labels.auto_assign` 을 `true` 로 하면 없을 때 유형별 기본값(feature=minor, bugfix·hotfix=patch)을 붙입니다.

## 사용 순서 (서비스 저장소 기준)

1. 이 저장소를 public 으로 둡니다(다른 저장소가 `uses:` 로 호출하고 도구를 checkout 하기 위해).
2. 서비스 저장소에 `main`, `develop` 브랜치와 초기 Tag(`v1.2.3` 등)를 만들고, Label 을 맞춥니다.
   ```powershell
   $env:GH_TOKEN = gh auth token
   python scripts/flow.py --repo <owner>/<서비스저장소> sync-labels
   ```
3. `templates/caller/*.yml` 을 서비스 저장소의 `.github/workflows/` 로, `templates/pull_request_template.md` 를 `.github/pull_request_template.md` 로 복사합니다.
4. (release PR 이 PR 검증을 자동 실행하게 하려면) GitHub App 을 만들어 서비스 저장소에 `APP_ID`, `APP_PRIVATE_KEY` secret 을 등록합니다. 없으면 `GITHUB_TOKEN` 으로 동작하지만, 이 토큰으로 만든 PR 은 다른 워크플로우를 시작시키지 않습니다. 키 값은 채팅·문서에 붙이지 않습니다.
5. Actions 탭에서 `작업 브랜치 생성` → `release 시작` → `릴리즈 노트 생성` 순으로 실행합니다. 모두 dry-run 이 기본입니다.

권장 시험 순서: `release 시작`(tickets 비움)으로 후보 확인 → tickets 입력 + dry-run 으로 "이 선택이면 vX.Y.Z" 확인 → dry-run 끄고 실행.

## 티켓 모드

| 모드 | 설정 | 설명 |
| :-- | :-- | :-- |
| `mock` (기본) | `TICKET_MODE=mock` | `mock/tickets/AB{번호}.json` 을 읽습니다. ADO 가 없어도 끝까지 동작 |
| `live` | `TICKET_MODE=live`, `ADO_ORG`, `ADO_PROJECT`, secret `ADO_PAT` | Azure DevOps 작업 항목을 읽습니다. 기록(생성된 브랜치 등)은 `ado_writeback` 을 켠 경우에만 |

`live` 의 필드 이름(`Custom.WorkType` 등)은 **가정값**입니다. 실제 프로세스의 필드 참조명으로 `config/policy.json` 의 `ado.fields` 를 바꿔야 합니다. 개인 PAT 대신 서비스 계정을 쓰고, 처음에는 읽기 전용으로 시작하세요.

mock 티켓의 `repo` 는 `sandbox-account-api` 입니다. 다른 이름의 저장소에서 쓰려면 `mock/tickets/*.json` 의 `repo` 를 바꾸세요(저장소가 다르면 브랜치 생성이 거부됩니다).

## 로컬 테스트

```powershell
python -m unittest discover -s tests -t . -v
```

## 아직 검증되지 않은 것

- 실제 GitHub Actions 실행(재사용 워크플로우 호출, App 토큰, PR 코멘트·생성)은 이 저장소를 push 한 뒤에야 확인할 수 있습니다. 로컬에서는 가짜 객체로 로직만 검증했습니다.
- `live` ADO 연동(필드 이름, 인증, 조직 정책)은 실제 환경에서 확인이 필요합니다.
- 스쿼시 병합된 브랜치는 "끝 커밋이 develop 에 포함" 검사를 통과하지 못합니다. 병합 방식은 merge commit 을 가정합니다.
- Tag 생성 시점(release 생성 시 vs main 병합 시)은 미정이라 이 저장소는 Tag 를 만들지 않습니다. GitHub Release 는 초안까지만 만듭니다.
- release → main PR 생성, main → develop·release 동기화 PR 은 아직 구현하지 않았습니다.
