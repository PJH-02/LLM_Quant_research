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
