# 02. 구현 의도 및 불변 원칙 (Design Intent)

이 문서는 코드가 왜 이렇게 엄격하게 작성되어 있는지, 그리고 리팩토링·확장 시 **절대 깨뜨려서는 안 되는 불변 원칙**을 설명합니다.

---

## 1. 핵심 문제의식

기존의 "사람이 아이디어를 내고 AI는 백테스트 코드만 짜는" 방식에서 **AI가 직접 관측·가설 수립·구현·검증·회고를 수행**하는 방식으로 넘어가면 다음 네 가지 실패가 필연적으로 발생합니다.

1. **AI Slop**: 경제적 근거·반증 조건 없이 그럴듯한 설명만 있는 전략 제안
2. **데이터 스누핑 / 미래 정보 누수**: OOS나 `2025+` 봉인 데이터를 간접 열람하거나, 고정된 검증 지점을 회피
3. **적응적 평가 과적합**: 수많은 시도를 숨기고 잘 나온 결과만 보고하거나, 탈락 전략을 보존 풀에 쌓았다가 재활성화
4. **권한 오남용 / 자동 제출 사고**: LLM·에이전트가 BRAIN 알파를 자동 제출하거나 유료 API를 무단 호출

본 저장소의 모든 가드, 트리거, 서명, Zone 분리는 위 네 가지 실패를 **프롬프트 부탁이 아니라 코드·OS·DB 레벨에서 물리적으로 차단**하기 위해 설계되었습니다.

---

## 2. 확정된 사용자 결정 및 설계 이유

### `UD-01`: 불확실·기준 미달 전략의 즉시 기각
- `INCONCLUSIVE + REJECT`(`ECONOMIC_THRESHOLD_NOT_MET`, `INSUFFICIENT_EVIDENCE`)와 통계적 반증(`REFUTED_IN_SCOPE`)을 명확히 분리해 기록합니다.
- `SIGNAL_POOL`, `DORMANT_UNLOVED`, `PILOT_ELIGIBLE`, `NEAR_MISS` 같은 **보존·재활성화 큐를 만들지 않습니다.**
- **이유**: "아까운 후보"를 모아두었다가 재시험하면 다중 검정과 사후 선택 편향이 통제 불가능해집니다. 실패 원인은 전략 자체가 아니라 **Lesson**으로만 다음 사이클에 전달합니다.

### `UD-02`: 연구자별 로컬 평가 (중앙 권한 서버 배제)
- 중앙 Evaluation Authority, 전역 SQLite, 분산 lock, 실시간 전역 Evidence 예약 서버를 두지 않습니다.
- 모든 평가·노출·cohort는 연구자 로컬 원장에 기록하고, 팀원 간 공유는 사후 Git Export/Import로만 교환합니다.
- **이유**: 개인/소규모 팀 환경에서 단일 중앙 DB는 병목과 장애 지점이 되며, 로컬 우선 원장은 재현성과 독립 검증 가능성을 보장합니다.

### `UD-03`: Own 경로의 종착점 제한
- `LIVE_PILOT_READY → REPORTED (Candidate Report) → NEXT_RESEARCH`에서 종료합니다.
- 자동 실거래 배포, OMS, 실주문, `LIVE_PILOT` 추적, kill switch, netting을 이 저장소에 구현하지 않습니다.
- **이유**: 리서치 하네스와 실운용 트레이딩 시스템을 분리해 연구 코드의 결함이 실제 자금 손실로 직결되지 않게 합니다.

### `UD-04` / `D-16` / `R-28`: WorldQuant BRAIN 영구 수동 제출
- `SUBMITTABLE → REPORTED → NEXT_RESEARCH`에서 종료하며 실제 제출은 사람이 BRAIN 웹 UI에서 직접 수행합니다.
- `GenomicWQB/server/{app,worker,submit_push,superalpha}.py` 런타임 import와 `submit_alpha` / `POST /alphas/*/submit` 호출을 AST 스캔(`tools/dev_gate.py`) + 메서드 오버라이드 + HTTP 세션/URL 정규화 훅으로 3중 차단합니다.
- `PENDING` / `ERROR` / 미확인 / summary fallback 응답은 절대 `SUBMITTABLE`로 기록하지 않습니다.
- **이유**: 플랫폼 정책 위반·계정 정지·저품질 알파 대량 제출 사고를 구조적으로 불가능하게 만듭니다.

### 구독 CLI 전용 AI 실행 & 유료 API 차단
- 런타임 LLM은 **구독 CLI (`agy`, `claude`, `codex`) 전용**이며 월간 USD API 예산을 두지 않습니다.
- `src/core/cli_adapters.py`는 subprocess 호출 시 `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY` 환경변수를 제거해 의도치 않은 종량제 과금 폴백을 차단합니다.
- 일 호출 수, 세션 시간, 쿼터 소진 패턴 기반 서킷브레이커로 통제하며 전체 CLI 소진 시 체크포인트 저장 후 중단합니다.

### Own Crypto 비관 비용 및 구간 고정
- Stage 3 primary 비관 비용은 `perp:stress/robust_1`(왕복 수수료 10bp + 2틱 슬리피지)이며 `0% fee`는 참고 열로만 병기합니다.
- Campaign 1 구간은 `Discovery 2020-01-01 ~ 2021-12-31`(2020년 저유동 경고 태그), `IS 2022-01-01 ~ 2024-12-31`, `OOS 2025-01-01 ~`로 고정합니다.
- **이유**: 낙관 비용 가정과 OOS 오염을 막아 실전 가능성 있는 후보만 남기기 위함입니다.

---

## 3. 아키텍처 불변 가드

| 불변 가드 | 구현 위치 | 의도 |
|---|---|---|
| **`C:/QuantResearchOS` 분리** | `policies/zones.yaml`, `scripts/bootstrap_zones_windows.ps1` | Git 코드 저장소는 팀원 공유용이므로 SQLite 원장, Zone C Fernet 볼트/세션 쿠키, Ed25519 키, Zone B OOS 봉인 데이터를 OS NTFS ACL이 걸린 저장소 외부 경로에 격리합니다. Zone B의 봉인 디렉토리(`zone_b/sealed_vault`)는 상위 디렉토리의 ACL을 상속하며 Zone B 밖의 경로는 허용하지 않습니다. 또한 저장소 경로에 비ASCII 문자(`박제형`)가 포함될 수 있어 런타임 상태 분리가 더 안전합니다. |
| **Append-Only SQLite 원장** | `src/registry/ledger.py`, `src/registry/migrations/*.sql` | `BEFORE UPDATE`/`BEFORE DELETE` 트리거로 과거 실행·노출·판정·스킬 제안 이력의 위변조를 차단합니다. |
| **Zero Mock / Fail-Closed** | 전 모듈 | 예외 삼킴, 조용한 fallback, 가짜 수치 하드코딩, 허용오차 완화를 금지합니다. 예를 들어 `policies/trust_anchors.yaml`이 비어 있으면 동결/스킬 승인이 통과되지 않고 즉시 실패합니다. |
| **SHA-256 고정 스킬 프롬프트** | `policies/skill_manifest.yaml`, `src/core/prompt_compiler.py` | 에이전트 역할·규칙 프롬프트가 런타임에 몰래 변조되는 것을 방지합니다. 스킬 변경은 `skill_patch.py` + `skill_authorization.py`(Ed25519 서명) + 고정 픽스처 회귀 테스트를 거쳐야 합니다. |
| **FTS5 검색 인덱스 차단 목록** | `policies/doc_manifest.yaml`, `src/research/knowledge/fts_store.py` | 폐기 문서·아카이브·봉인 문서나 프롬프트 파일이 연구자 지식 검색에 섞여 오염되는 것을 방지합니다. |
| **교차 계열 적대적 검증** | `src/core/model_gateway.py`, `tools/review_attest.py` | 구현 모델과 감사·부검·리뷰 모델을 반드시 다른 계열(`google` / `anthropic` / `openai`)로 분리해 동일 모델의 맹점을 줄입니다. |
| **Windows / 비ASCII / UTF-8 방어** | `pyproject.toml`, `src/core/file_lock.py`, `src/core/cli_adapters.py` | Windows 경로(`박제형`)의 editable install 깨짐(`dev-mode-exact = true`), cp949 인코딩 오류(`PYTHONUTF8=1`), PowerShell 5.1/cmd 인자 인젝션, `msvcrt.locking` 차이를 구조적으로 흡수합니다. |
| **외부 고정 저장소 불변성** | `src/adapters/`, `tools/dev_gate.py` | `crypto_research`(`59e13d6`)와 `GenomicWQB`(`2f57dd2`)는 읽기 전용 의존성으로만 참조합니다. |

---

## 4. WQ `evolve`: 비슷한 알파로 쏠리지 않는 유전 탐색

### 왜 이렇게 만들었나

수식을 유전자로, 성과 점수를 보상으로 쓰는 유전 알고리즘은 점수가 잘 나오는 한 가지 모양으로 쏠리기 쉽습니다. 점수 하나로 줄을 세우면 가장 쉬운 봉우리만 남고, 설명할 수 없는 기호 조합도 점수만 높으면 살아남습니다. `evolve`는 다음 방법으로 이를 줄입니다.

- **가설이 먼저입니다.** 모든 수식은 경제적 이유, 방향, 기간, 데이터 종류를 정한 가설에서 출발합니다. 가설은 `policies/wq_hypotheses.yaml`의 목록이나 W1이 공개 문헌에서 만든 시드에서 옵니다. 결과를 본 뒤 부호를 뒤집지 않으며, 부호만 뒤집은 수식은 이미 시도한 것으로 봅니다.
- **수집한 카탈로그만 씁니다.** 연산자 설명문에서 인자 종류를 읽고, 확실히 읽을 수 없는 연산자는 빼고 이유와 함께 출력합니다.
- **같은 칸 안에서만 겨룹니다.** 칸은 데이터 종류 × 수식 구조 × 기간입니다. 칸 안에서도 점수를 합치지 않고 Sharpe, 회전율, 낙폭, 상관을 따로 비교합니다. 부모는 덜 쓴 칸에서 먼저 뽑습니다.
- **비슷한 수식은 시뮬레이션 전에 버립니다.** 순서나 기간만 바꾼 수식, `rank`를 `zscore`로 바꾼 정도의 수식은 새 시도가 아닙니다. 이전 실행에서 검사한 수식도 원장에서 읽어 비교합니다.
- **상관이 높으면 부모가 될 수 없습니다.** self/prod 상관이 0.7 이상이면 Sharpe가 아무리 높아도 제외합니다.
- **한쪽으로 몰 수 없습니다.** 데이터 종류와 구조마다 예산 상한이 있고, 세대마다 새 가설을 일정 비율 이상 넣습니다. 다양성이 떨어지면 그 비율을 올립니다.
- **통과한 수식은 한 번 더 확인합니다.** 기간을 한 단계씩 줄이고 늘려도 Sharpe가 70% 이상 남아야 보고합니다. 이 확인도 시뮬레이션 예산에 포함됩니다. 예산이 부족해 확인하지 못하면 보고하지 않습니다.
- **몇 번 만에 나온 결과인지 적습니다.** 보고서에 앞선 시뮬레이션 수, 시도한 가설 수, 실행 전 원장의 검사 수, 수식이 바뀌어 온 과정을 함께 적습니다.

모든 수치와 그 이유는 `policies/wq_evolve.yaml`에 있습니다. 부모 후보는 실행 중 메모리에만 있고 저장하지 않습니다(`UD-01`). LLM은 W1 시드로 가설만 제공하며 점수를 매기지 않습니다.

### 막지 못하는 것

- 많이 시도하면 우연히 통과하는 알파가 나옵니다. 시도 횟수를 보여 줄 뿐, 우연을 없애지는 못합니다.
- 가설 목록은 교과서에 있는 생각들이라 이미 붐비는 것이 많습니다. 새로운 생각은 W1 시드나 사람이 넣어야 합니다.
- BRAIN의 self 상관은 이미 제출한 알파와 비교합니다. 같은 실행에서 나온 두 후보가 서로 비슷할 수 있으니 제출 전에 직접 비교해야 합니다.
- 기간을 바꿔도 버티는 것은 필요한 조건일 뿐, 앞으로 수익이 난다는 증거가 아닙니다.
- 카탈로그에 맞는 가설이 없는 데이터 종류는 탐색하지 않습니다. 출력의 `categories_without_template`에서 확인할 수 있습니다.

**합성 시험 결과(실제 알파 성과가 아님).** 쉽지만 상관이 높은 봉우리 하나와 평범한 좋은 구역 여섯 개를 가진 가상 점수판에서, 시드 20개로 60번씩 시뮬레이션했습니다.

| 방법 | 시도한 칸 | 가장 큰 데이터 종류의 비중 | 평균 유사도 | 찾은 좋은 구역(6개 중) | 평균 Sharpe |
|---|---|---|---|---|---|
| 점수 하나로 고르는 GA | 17.6 | 37% | 0.23 | 4.5 | 1.71 |
| 같은 GA, 상관이 높으면 0점 | 17.9 | 43% | 0.21 | 4.8 | 1.46 |
| `evolve`에서 새 가설만 사용 | 24.0 | 21% | 0.20 | 5.0 | 1.43 |
| `evolve` | 27.7 | 20% | 0.18 | 5.2 | 1.31 |

`evolve`는 더 넓게 찾고 한쪽으로 덜 쏠립니다. 다만 평균 Sharpe는 가장 낮고, 새 가설만 쓴 경우와 비교하면 찾은 구역 수의 차이는 작습니다(시드 20개 중 7개에서 더 많고 3개에서 더 적음). 이 시험에서 효과는 대부분 가설을 고르게 뽑고 상한을 둔 데서 나왔으며, 변이와 교차가 도움이 된다는 증거는 아직 약합니다. 같은 표는 `uv run python -m tests.unit.test_wq_evolve_landscape`로 다시 만들 수 있습니다.

### 실행

먼저 카탈로그 파일을 수집하고 `login`을 마친 뒤 실행합니다. `--account`에는 공식 검사가 가능한 Research Consultant 계정만 쓸 수 있습니다.

```powershell
uv run python -m silos.worldquant.cli evolve --live --catalog-file <카탈로그.json> --campaign-id wq_evolve_first --account wq_rc_main --sims 3
```

`--sims`는 최대 시뮬레이션 수입니다. 실패한 요청도 한 번으로 셉니다. W1 결과를 쓰려면 `w1 --out`으로 만든 파일을 `--seeds-file`로 넘깁니다. 기간이 없는 수식처럼 쓸 수 없는 시드는 이유와 함께 출력합니다. 난수는 `--seed`로 정하며, 카탈로그, 원장, 시뮬레이션 결과가 같으면 같은 후보가 나옵니다. 확인까지 통과한 후보의 보고서는 Zone C `reports` 폴더의 `wq_evolve_<campaign-id>.md`에 쌓이고, 제출은 사용자가 BRAIN에서 직접 합니다.
