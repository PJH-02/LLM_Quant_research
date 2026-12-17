# Phase 1B Plan: Own Quant 경로 (O0 → O1 EVRL-Lite)

- **대상 Phase**: `P1B` (`02 §3`, `03 §1–3, §6.1–6.2`, `05 §2, §5, §7.3`, `06`, `09`, `11`)
- **선행 조건**: `P0` 완료 (`T0_02`~`T0_07`)
- **소속 태스크**: `T1B_01` ~ `T1B_09` (9개 태스크)
- **목표**: `crypto_research` Read-Only 어댑터(O0)를 구축하고, 4 Role Prompt/Context Compiler·FTS5 지식 저장소·Bounded Cross-EDA·Docker Tier A 샌드박스·NAV/비관 비용/MVS 통계·P0-07 Triage/Judge·K=12 고정 슬롯 Cycle Controller를 연결해 **EVRL-Lite 2사이클 완주**를 달성한다.

---

## 1. 아키텍처 및 데이터 흐름

```mermaid
flowchart TD
  T1B_01["T1B_01: crypto_research Bridge & O0 Inventory"] --> T1B_04["T1B_04: Fixed Panels & Bounded EDA"]
  T1B_01 --> T1B_05["T1B_05: Docker Tier A Sandbox & Leakage Checks"]
  T1B_01 --> T1B_06["T1B_06: NAV, Pessimistic Cost, HAC, Placebo, MVS"]
  T1B_02["T1B_02: 3-Pool Atoms & SQLite FTS5"] --> T1B_04
  T1B_02 --> T1B_07["T1B_07: Card Validator, P0-07 Triage, Own Judge"]
  T1B_03["T1B_03: 6-Layer Prompt/Context Compiler & 13 Skills"] --> T1B_07
  T1B_06 --> T1B_07
  T1B_04 --> T1B_08["T1B_08: EVRL-Lite Controller, K=12 Slots, Autopsy, CLI"]
  T1B_05 --> T1B_08
  T1B_07 --> T1B_08
  T1B_08 --> T1B_09["T1B_09: 15 Prompt Harness Fixtures & 2-Cycle E2E"]
```

---

## 2. Wave 스케줄

| Wave | 실행 태스크 | 최대 동시 워커 | 설명 |
|---|---|---|---|
| **Wave 1** | `T1B_01 \|\| T1B_02 \|\| T1B_03` | 3 | 레거시 브리지·지식 FTS5·프롬프트/컨텍스트 컴파일러 병렬 구축 |
| **Wave 2** | `T1B_04 \|\| T1B_05 \|\| T1B_06` | 2 (Docker 포함) | 관측/EDA·Docker Tier A 샌드박스·NAV/비용/통계/MVS 병렬 구축 |
| **Wave 3** | `T1B_07` | 1 | Card 스키마 검증·5분류 Triage·Spec 등록·Stage 0-3 Own Judge 통합 |
| **Wave 4** | `T1B_08` | 1 | `ORIENT→OBSERVE-FIXED→OBSERVE-EXPLORE→GENERATE→TRIAGE→REGISTER→IMPLEMENT→TEST→AUTOPSY→UPDATE` 루프 |
| **Wave 5** | `T1B_09` | 1 | `11 §10/§13` 15개 픽스처 + EVRL-Lite 2-Cycle 완주 E2E |

---

## 3. 핵심 결정 및 기술 제약 반영 (`Q3`, `Q6`, `UD-01`, `V4.3.1-E1`)
1. **`crypto_research` Read-Only 브리지 & `alpha.explore` 격리 (`T1B_01`)**:
   - `crypto_research` `main` (`59e13d6`)을 수정하지 않는다.
   - `alpha.explore`를 한 번 import하면 동일 프로세스에서 `alpha.data.load`의 IS 로드가 차단되므로(`data_rules.md` L19), 어댑터는 `window="discovery"`(`2020`)와 `window="is"` 슬라이스(`2021-01-01..2021-12-31` Discovery / `2022-01-01..2024-12-31` IS)를 **격리된 서브프로세스** 또는 `IS_END_MS` 준수 직접 Parquet 스캐너로 안전하게 분리한다.
   - `crypto_research/registry/runs.jsonl` 및 `crypto_research_ag` Cycle 39 이력을 사전 `ExposureEvent`로 임포트한다.
2. **Own Crypto Campaign 1 구간 및 비용 정책 (`T1B_01`, `T1B_06`, `T1B_07`)**:
   - **Discovery**: `2020-01-01 ~ 2021-12-31` (2020년은 11~25종목 저유동/소종목 경고 태그 부착).
   - **IS**: `2022-01-01 ~ 2024-12-31` (`ADAPTIVE_DEV` / `LOCKED_HISTORICAL`).
   - **OOS**: `2025-01-01~` (Zone A에서 절대 접근 불가, Phase 2 Zone B 전용).
   - **비용**: Stage 3 primary = `perp:stress/robust_1`(왕복 10bp + 2틱), 기본 참고 = `perp:stress/base`(왕복 10bp + 1틱), `0% fee`는 정보성 열로만 병기.
3. **13개 Own Skill 및 6계층 Prompt Compiler (`T1B_03`)**:
   - 4 Role(`director`, `researcher`, `engineer`, `reviewer`) + 핵심 7 Skill(`insight_discovery`, `eda_plan`, `eda_interpret`, `hypothesis_card`, `implement_and_debug`, `falsification_audit`, `symmetric_autopsy`)을 코드와 연결하고, 나머지 6 Skill(`open_discovery`, `data_opportunity`, `lesson_derivation`, `academic_extension`, `contradiction_research`, `procedural_retrospective`)은 Markdown과 `policies/skill_manifest.yaml`로 완비·검증한다(단, `open_discovery`, `data_opportunity`, `lesson_derivation`은 `K=12` 슬롯 호출을 위해 바로 연결 가능 상태로 둔다).
4. **기각 규칙 (`UD-01`) & Refinement 상한 (`D-13`)**:
   - Stage 3 경제성 미달·표본 부족 후보는 `INCONCLUSIVE + REJECT`로 종료하고 보존 큐를 생성하지 않는다(최소 기록 + `Lesson`만 저장).
   - `root_id`당 Stage 1–2 refinement는 최대 2회이며 Card `version` 재생성 우회를 금지한다.
   - `T1B_08`의 `Controller`는 Phase 3(`T3_01`)에서 무충돌 확장이 가능하도록 `SlotAllocatorProtocol`, `MapUpdaterProtocol` 플러그인 인터페이스를 제공한다.

---

## 4. Phase 1B 종료 게이트 (`P1B Exit Gate`)
1. `uv run python tools/dev_gate.py --phase-gate P1B` exit code `0`.
2. `tests/prompt_fixtures/` 15종(보안·시계·비용·제출 차단·ID 변조 거부 등) 전원 통과.
3. Docker Tier A 샌드박스에서 `--network none`·read-only mount·메모리/시간 제한 및 Prefix/Future 누출 차단 테스트 통과.
4. Mock 구독 CLI 응답과 합성 시장 데이터를 이용해 Own EVRL-Lite **2개 연속 Cycle 완주**(`ORIENT → UPDATE`), K=12 고정 슬롯, Root당 refinement ≤ 2, `INCONCLUSIVE + REJECT` 큐 미생성 확인.
5. `crypto_research` `git status` 변경 `0`.
