# sandbox-devops-workflow

브랜치 전략·release 자동화를 검증하기 위한 **공용 워크플로우 저장소(샌드박스)** 입니다.
서비스 저장소(예: `sandbox-account-api`)는 얇은 호출 파일(`templates/caller/`)만 두고, 실제 규칙과 스크립트는 여기에 둡니다.

> 샌드박스입니다. 회사 소스·실제 티켓 번호·사내 서비스명·토큰을 넣지 마세요. 티켓은 `mock/tickets/` 의 가상 번호를 씁니다.

## 구성

| 기능 | 재사용 워크플로우 | 하는 일 |
| :-- | :-- | :-- |
| PR 정책 검증 | `pr-validation.yml` | 허용 경로·제목 `AB#`·Label 1개·hotfix DB 변경 금지를 검사하고 PR 에 코멘트. `warn`(경고만) / `enforce`(실패) |
| 작업 브랜치 생성 | `create-branch.yml` | 티켓 번호 → `feature·bugfix·hotfix/AB{번호}` 생성 (기본 dry-run) |
| 대기 티켓 브랜치 생성 | `create-branch-pending.yml` | 시작 상태(Active)인 feature·bugfix 티켓을 조회해 이 저장소의 것만 생성. 수동 실행 전용(스케줄 없음, 기본 dry-run) |
| release 시작 | `release-start.yml` | 담을 티켓 선택 → 단일 `release` 브랜치에 PR 로 담기, 묶음의 예상 버전 표시 (기본 dry-run) |
| 릴리즈 노트·manifest | `release-notes.yml` | 현재 release 묶음의 PR 로 노트(md)와 manifest v0(json) 생성 |
| 이 저장소 CI | `ci.yml` | 단위 테스트, 문법·YAML·JSON 검사 |

```
.github/workflows/   재사용 워크플로우 + ci.yml
scripts/flow.py      진입점 (validate-pr | create-branch | create-branch-pending | release-start | release-notes | sync-labels)
scripts/devflow/     규칙·GitHub 호출·티켓 조회·생성 로직 (표준 라이브러리만 사용)
config/policy.json   브랜치 정규식, 기준 브랜치, Label, DB 경로, ADO 필드 이름
config/labels.json   major / minor / patch
mock/tickets/        가상 티켓 (AB10001~10004, AB10009, AB10011·10012)
templates/           서비스 저장소로 복사할 caller 워크플로우, PR 템플릿
tests/               단위 테스트 (GitHub·ADO 는 메모리 가짜 객체)
```

## 규칙 요약

- 브랜치: `feature|bugfix|hotfix/AB{티켓번호}` 와 단일 `release`(이름에 버전 없음). 버전은 사람이 입력하지 않습니다.
- 허용 경로: feature·bugfix → develop, feature·bugfix → `release`(끝 커밋이 develop 에 포함된 경우만), `release` → main, hotfix → main, main → develop·release(동기화). 그 밖은 위반입니다. 전체 표는 `scripts/devflow/policy.py` 와 `tests/test_policy.py` 를 보세요.
- release 는 **한 번에 한 묶음**만 씁니다. 묶음이 main 에 병합되면 release 는 main 과 같아져 비어(idle) 있습니다.
  - `mode=start`: 비어 있을 때만 가능. release 를 main 기준으로 맞추고(없으면 생성, 뒤처졌으면 빨리감기) 선택한 브랜치를 PR 로 담습니다.
  - `mode=add`: 진행 중인 묶음에 더 담습니다(UAT 수정 등).
  - 진행 중인데 `start` 를 하면 거부됩니다.
- 예상 버전은 묶음의 모든 release PR 에 **라벨(`v1.3.0`)과 코멘트**로 남깁니다. 묶음이 바뀌면(add) 라벨은 새 값으로 바뀌고 코멘트는 갱신됩니다. 증가 유형 Label(major/minor/patch)과는 별개라 "Label 1개" 규칙에 영향이 없습니다.
- 버전: 묶음에 담긴 PR 의 Label 중 최상위(major > minor > patch)를 **최신 Tag** 에 적용한 값이 **예상 버전**입니다. 이 저장소는 버전을 확정하거나 Tag 를 만들지 않습니다(main 병합 시 봇이 만드는 것으로 가정, 아직 미구현).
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

권장 시험 순서: `release 시작`(tickets 비움)으로 후보·release 상태 확인 → tickets 입력 + dry-run 으로 "예상 vX.Y.Z" 확인 → dry-run 끄고 실행. 서비스 repo 에는 `main`, `develop` 이 필요하고 `release` 는 처음 실행할 때 main 에서 만들어집니다.

## 이 저장소에서 바로 시험

`develop` 브랜치가 있어야 합니다(없으면 `git push origin main:develop`). Actions 탭의 **(수동 시험)** 두 워크플로우는 실행한 커밋의 코드를 그대로 씁니다.

| 워크플로우 | 입력 | 기대 결과 (dry-run) |
| :-- | :-- | :-- |
| 작업 브랜치 생성 (수동 시험) | `tickets`: `10011,10012` | `feature/AB10011`, `bugfix/AB10012` 생성 예정 |
| 대기 티켓 브랜치 생성 (수동 시험) | 없음 | 위 2건 생성 예정, 나머지 mock 티켓은 이유와 함께 제외 |

대기 티켓 조회는 다음을 제외합니다: 제목에 `[TEMPLATE]`, 대상 유형 아님, Repository 없음·다름, 이미 생성 기록이나 같은 브랜치의 PR 이 있는 티켓. 조건은 `config/policy.json` 의 `pending` 에 있습니다.

## 티켓 모드

| 모드 | 설정 | 설명 |
| :-- | :-- | :-- |
| `mock` (기본) | `TICKET_MODE=mock` | `mock/tickets/AB{번호}.json` 을 읽습니다. ADO 가 없어도 끝까지 동작 |
| `live` | `TICKET_MODE=live`, `ADO_ORG`, `ADO_PROJECT`, secret `ADO_PAT` | Azure DevOps 작업 항목을 읽습니다. `ado_writeback` 을 켜면 결과·실패 사유를 티켓 **Discussion** 에 남깁니다(같은 글은 한 번만, PAT 에 Work Items 읽기·쓰기 필요) |

생성 결과는 필드 대신 Discussion 에 남깁니다. 티켓에 `Created Branch`·`Branch Status` 필드가 있으면 `config/policy.json` 의 `ado.write_fields` 를 `true` 로 켜서 필드에도 기록할 수 있습니다. `live` 의 필드 이름(`Custom.WorkType` 등)은 **가정값**입니다. 실제 프로세스의 필드 참조명으로 `config/policy.json` 의 `ado.fields` 를 바꿔야 합니다. 개인 PAT 대신 서비스 계정을 쓰고, 처음에는 읽기 전용으로 시작하세요.

mock 티켓의 `repo` 는 `sandbox-account-api` 입니다(AB10011·10012 만 이 저장소 이름 `sandbox-devops-workflow`). 다른 이름의 저장소에서 쓰려면 `mock/tickets/*.json` 의 `repo` 를 바꾸세요(저장소가 다르면 브랜치 생성이 거부됩니다).

## 로컬 테스트

```powershell
python -m unittest discover -s tests -t . -v
```

## 아직 검증되지 않은 것

- 실제 GitHub Actions 실행(재사용 워크플로우 호출, App 토큰, PR 코멘트·생성)은 이 저장소를 push 한 뒤에야 확인할 수 있습니다. 로컬에서는 가짜 객체로 로직만 검증했습니다.
- `live` ADO 연동(필드 이름, 인증, 조직 정책)은 실제 환경에서 확인이 필요합니다.
- 스쿼시 병합된 브랜치는 "끝 커밋이 develop 에 포함" 검사를 통과하지 못합니다. 병합 방식은 merge commit 을 가정합니다.
- Tag 는 main 병합 시 봇이 만드는 것으로 정했지만 아직 구현하지 않았습니다. GitHub Release 는 초안까지만 만듭니다.
- 릴리즈 노트는 현재 묶음 기준이라 **main 병합 전에** 만들어야 합니다. 병합 후에는 묶음이 비어 같은 노트를 다시 만들 수 없으니 병합 전 결과를 보관하세요.
- release → main PR 생성, main → develop·release 동기화 PR 은 아직 구현하지 않았습니다.
