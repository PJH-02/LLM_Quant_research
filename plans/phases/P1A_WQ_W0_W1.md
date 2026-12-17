# Phase 1A Plan: WQ Commercial 경로 (W0 → W0.5 → W1)

- **대상 Phase**: `P1A` (`03 §7`, `05 §7.2`, `06 §8`, `11 §7`, `UD-04`, `D-16`, `D-18`, `R-22`, `R-28`)
- **선행 조건**: `P0` 완료 (`T0_03`, `T0_04`, `T0_05`, `T0_07` 머지)
- **소속 태스크**: `T1A_01`, `T1A_02`, `T1A_03`, `T1A_04`, `T1A_05`
- **병렬 관계**: `P1B`(Own O0~O1)와 파일 소유권이 완전히 분리되어 있어 동시 진행 가능.

---

## 1. 아키텍처 및 2계층 계정 라우팅

```mermaid
flowchart LR
  T1A_01["T1A_01: W0 NoSubmit Guard & Pure Module Allowlist"] --> T1A_02["T1A_02: 2-Tier Account Router & Fail-Closed Judge"]
  T1A_02 --> T1A_03["T1A_03: W0.5 0-LLM GA Baseline Runner"]
  T1A_02 --> T1A_04["T1A_04: W1 WQ_TEMPLATE & Failure Diagnosis"]
  T1A_03 --> T1A_05["T1A_05: Zone C Fixtures & Smoke"]
  T1A_04 --> T1A_05
```

---

## 2. Wave 스케줄

| Wave | 실행 태스크 | 설명 |
|---|---|---|
| **Wave 1** | `T1A_01` | **하드 W0 게이트**: `GenomicWQB` 순수 모듈 화이트리스트, `NoSubmitWqbClient`, Zone C 암호화 볼트. W0 통과 전 W0.5 실행 금지. |
| **Wave 2** | `T1A_02` | 2계층 계정 라우터(Tier-1 다계정 ↔ Tier-2 RC 전용), Fail-Closed 상태 머신, Zone C 원장 미러링, 수동 `SUBMITTED` CLI. |
| **Wave 3** | `T1A_03 \|\| T1A_04` | W0.5 0-LLM 헤드리스 GA/밴딧 baseline과 W1 구독 CLI 기반 `WQ_TEMPLATE`/`WQ_FAILURE_DIAGNOSIS` 병렬 구현. |
| **Wave 4** | `T1A_05` | Zone C 전용 픽스처 + W0→W0.5→W1 E2E 스모크 및 `submit_alpha` 차단 회귀 검증. |

---

## 3. 핵심 경계 및 계약 (Q4, Q8, UD-04)
1. **GenomicWQB 원본 보호 & 금지 모듈 차단 (`T1A_01`)**:
   - `C:\Users\박제형\Desktop\GenomicWQB`(`2f57dd2`) 파일은 일절 수정하지 않으며 Flask/웹 워커는 독립 유지한다.
   - `adapters/genomic_wqb/module_guard.py`는 `sys.meta_path` 및 정적 AST 검사로 `app`, `worker`, `submit_push`, `superalpha`, `wqb_backend`(제출 경로 보유)의 import를 런타임에 차단한다.
   - 허용 순수 모듈만 `importlib`로 로드한다: `alpha_ast`, `alpha_lint`, `genome_models`, `alpha_mutate`, `alpha_repair`, `directed_mutation`, `criteria`, `result_cache`, `settings_fp`, `research_v2`, `bandit`, `selection`, `datafield_palette`, `reward`, `wqb_api`.
2. **이중 No-Submit 물리 차단 (`T1A_01`)**:
   - `NoSubmitWqbClient(WqbApiClient)`는 `submit_alpha()` 오버라이드 시 무조건 `SubmitForbiddenError`를 raise한다.
   - 동시에 내부 `requests.Session.request`를 훅(hook)으로 래핑해 URL에 `/submit` (예: `/alphas/.*/submit`)이 포함된 어떤 HTTP 호출도 전송 직전 차단한다.
3. **2계층 다계정 라우팅 (`Q8`, `T1A_02`)**:
   - **Tier-1 (`GENERATED → SYNTAX_VALID → SIMULATED → METRIC_CHECKED`)**: `policies/wq_accounts.yaml`에 등록된 모든 활성 계정(`standard` + `research_consultant`)에 시뮬레이션 쿼터/동시성에 따라 분배.
   - **Tier-2 (`SUBMISSION_CHECKED → SUBMITTABLE`)**: `check_alpha` 및 `self`/`prod` 상관 평가는 **반드시 `role == "research_consultant"` 계정의 클라이언트로만 실행**한다. `standard` 계정으로 Tier-2 평가 시도 시 `AccountRoleError`로 즉시 차단.
4. **Fail-Closed 적격성 판정 (`UD-04`, `T1A_02`)**:
   - `PENDING` → `CHECKS_PENDING`, `ERROR`/scrape 실패/`PASS 6` 요약 fallback → `CHECK_UNVERIFIED`, 제출 시점에만 판정되는 검사 → `UNVERIFIABLE_WITHOUT_SUBMIT`, 상관 초과 → `CORR_BLOCKED`.
   - 오직 모든 필수 검사가 통과되고 `FAIL == 0`, `ERROR == 0`, `PENDING == 0` (또는 확인 가능한 최종 상관 검사 완료)일 때만 `(account_alias, checked_at)` 스냅샷과 함께 `SUBMITTABLE`로 판정한다.
   - 사용자가 BRAIN 웹에서 직접 제출한 뒤 `python -m silos.worldquant.manual_submit_cli record`로 `SUBMITTED (MANUAL / HUMAN / USER_REPORTED)`를 append-only 기록한다.
5. **Zone C ↔ Zone A 격리**: Zone C SQLite DB(`zone_c_ledger.sqlite`)와 Fernet/DPAPI 볼트는 Zone A에서 읽기/쓰기 불가하며, Own 전략·성과 데이터를 Zone C 프롬프트에 주입하지 않는다.

---

## 4. Phase 1A 종료 게이트 (`P1A Exit Gate`)
1. `uv run python tools/dev_gate.py --phase-gate P1A` exit code `0`.
2. 모든 경로(`NoSubmitWqbClient`, `HeadlessRunner`, `W05Baseline`, `W1Seeder`, `ManualSubmitCLI`)에서 BRAIN 제출 API 호출이 구조적으로 불가능함을 테스트로 입증.
3. 다계정(Tier-1 standard + Tier-2 RC) 모의 환경에서 Tier-1 통과 알파가 Tier-2 RC 계정으로 이관되어 `check_alpha`를 거쳐 `SUBMITTABLE → REPORTED` 또는 `CHECKS_PENDING`/`CHECK_UNVERIFIED`/`CORR_BLOCKED`로 정확히 전이됨을 확인.
4. `GenomicWQB` `git status` 변경 `0`.
