# Phase 3 Plan: Full EVRL, W2 비교, Korea 활성화, Git 협업 & Drive 5TB

- **대상 Phase**: `P3` (`02 §3`, `04 §2–3`, `05 §7.2 W2 / §7.3 O3`, `06 §6, §8.5`, `07 §2–6`, `09 §3.3, §3.5b, §4.2–4.6`, `11 §5.11, §13`, `P1-04`, `T06`)
- **선행 조건**: `P1A`, `P1B`, `P2` 완료
- **소속 태스크**: `T3_01`, `T3_02`, `T3_03`, `T3_04`, `T3_05`, `T3_06`, `T3_07`
- **목표**: EVRL-Lite를 **Full EVRL**(Research Map 자동 갱신·적응 슬롯·집중도 규칙·SUSPECT 전파·REFUTED-only Reopen Audit·OOS 격리 Procedural Retrospective·Synthetic Replay + 6종 Attack Fixture)로 확장하고, **WQ W2 비교**, **Korea 사일로 PIT 실사/어댑터**, **비공개 Git 협업(Commit-Reveal/Matcher)** 및 **Windows `rclone` Google Drive 5TB 연동**을 완결한다.

---

## 1. 아키텍처 및 병렬 트랙

```mermaid
flowchart TD
  P1B_P2["P1B + P2 Done"] --> T3_01["T3_01: Full EVRL Map, Adaptive Slots, Reopen"]
  P1B_P2 --> T3_03["T3_03: Synthetic Replay & 6 Attack Fixtures"]
  P1B_P2 --> T3_05["T3_05: Korea Silo PIT Audit & Adapter"]
  P1A_Done["P1A Done"] --> T3_04["T3_04: WQ W2 Sequential Comparison"]
  P1A_P2["T1A_02 + T2_02"] --> T3_06["T3_06: Git Export/Import, Commit-Reveal, Matcher"]
  T3_01 --> T3_02["T3_02: Procedural Retrospective & Skill Lifecycle"]
  T3_03 --> T3_02
  T3_06 --> T3_07["T3_07: rclone Drive 5TB & G: Offload"]
  T0_06["T0_06 Done"] --> T3_07
```

---

## 2. Wave 스케줄

| Wave | 실행 태스크 | 최대 동시 워커 | 설명 |
|---|---|---|---|
| **Wave 1** | `T3_01 \|\| T3_03 \|\| T3_04 \|\| T3_05 \|\| T3_06` | 3 (2 batch) | 5개 독립 확장 트랙 병렬 구현 (파일 소유권 완전 분리) |
| **Wave 2** | `T3_02 \|\| T3_07` | 2 | Procedural Retrospective(T3_01/T3_03 연동) 및 rclone 오프로드(T0_06/T3_06 연동) |

---

## 3. 핵심 불변식 및 정교화된 요구사항
1. **Full EVRL 슬롯 적응·집중도·Reopen Audit (`T3_01`)**:
   - `T1B_08`의 `Controller`가 제공하는 프로토콜 훅을 구현한다.
   - 캠페인 종료 후에만 arm당 `Card >= 30` 조건에서 `±1` 슬롯 조정(`Stage 2 생존/비용`, `유효 Card 비율`, `유사 링크 비율`).
   - 집중도 상한 초과 시 가장 집중된 경로 `-1`, `OPEN_DISCOVERY` 또는 `R05` `+1`, `RANDOM`은 항상 `1` 고정 (`P1-02`, `09 §3.3`).
   - `Reopen Audit`은 오직 **`REFUTED_IN_SCOPE`만 대상**으로 하며 `REJECTED_INCONCLUSIVE`/`EVIDENCE_GAP`은 절대 재오픈 대상에 포함하지 않는다(`UD-01`).
   - `SUSPECT 전파`: `run`이 `INVALID` 재판정되거나 `supersedes` 이벤트 수신 시 하위 `scope_verdicts`, `map_cells`, `lessons`, `atom.transfer_status`, 파생 `Card`를 일괄 `SUSPECT` 마킹한다.
2. **Procedural Retrospective OOS 격리 (`T3_02`)**:
   - 입력에서 Zone B / Stage 4 / OOS / `LIVE_PILOT_READY` 성과 및 PASS/FAIL 파생 지표를 물리적으로 차단한다(`P18`, `09 §4.5`). 오직 `IMPL_DEFECT`(3회 이상), 스키마 오류, 도구 오용, 토큰/지연 기록만 읽고 고정 픽스처 회귀 비교와 인간 승인을 거쳐 다음 캠페인부터 적용한다.
3. **Full-Pipeline Synthetic Replay (`T06`, `P1-04`, `T3_03`)**:
   - 1~2회 실행 결과는 반드시 `PIPELINE_SMOKE_TEST` 라벨로 기록하고 오발견률(`FDR`) 주장 출력을 금지한다.
   - `11 §13` 6종 Attack Capability Fixture를 실행 가능하게 구현한다.
4. **Korea 사일로 실사·데이터 특이성 처리 (`T3_05`)**:
   - `crypto_research/docs/data_inventory.md`에 기록된 로컬 데이터 함정을 결정론적으로 처리한다:
     - 역순 정렬 파일(`KOSDAQ_150_ohlcv.csv`, `KOSDAQ_150_fut_foreign.csv`, `미국달러_일봉.csv`) 타임스탬프 오름차순 정규화
     - TOSS ETF 1m `bar_end` KST 라벨 → UTC 변환 및 4-시각 불변식(`t_event <= t_available <= t_decision < t_execution`) 검사
     - `2025~2026` 혼재 파일은 읽기 즉시 `IS_END` (`2024-12-31 23:59:59.999`)로 hard-cut하며 `sealed_2025`·`2026` 전용 파일은 절대 미개봉
     - 미보유 항목(2025 이전 선물 분봉, 장중 투자자 수급, 옵션 IV)은 `NOT_AVAILABLE`로 보고
   - `pit_audit_passed == true` AND `policies/silo_backlog.yaml` `korea.external_execution_confirmed == true` 둘 다 충족해야 `ACTIVE` 승격.
5. **비공개 Git 협업 + Windows `rclone` Drive 5TB (`T3_06`, `T3_07`)**:
   - `ResearchExport`에 `UD-02` `evaluation_accounting` 전체 필드 포함.
   - Peer 결과 임포트 시 중첩 표본·시행 수 합산(불명 시 `UNKNOWN`)·시스템 노출 상속 및 `evidence_warnings` (`SHARED_EVALUATION_EXPOSURE`, `OVERLAPPING_MARKET_SAMPLE`, `CROSS_RESEARCH_MULTIPLE_TESTING`, `UNKNOWN_NETWORK_TRIAL_COUNT`, `POST_SELECTION_COMPARISON`) 자동 부착.
   - 외부 동료는 `policies/peer_acl.yaml` `charter_signed: true` 전까지 차단되고 솔로 독립 세션(`node_a`/`node_b`)만 허용.
   - Google Drive는 WinFsp FUSE 마운트 없이 `rclone copy` CLI + SHA-256 검증 + 로컬 SSD LRU 캐시 + `G:` 볼트 냉각 오프로드로 구현.

---

## 4. Phase 3 및 전체 프로젝트 최종 게이트 (`Final Acceptance Gate`)
1. `uv run python tools/dev_gate.py --phase-gate P3` exit code `0` (Phase 0~3 전체 회귀 테스트 통과).
2. `validate_dag.py` 및 `dev_gate.py` AST 스캔에서 금지 경로·제출 경로·Archive 혼입 0건.
3. `crypto_research` (`59e13d6`) 및 `GenomicWQB` (`2f57dd2`) 변경 0건, `LLM_Quant_research` 기존 V4.3.1 문서 변경 0건.
4. 오케스트레이터는 모든 32개 태스크의 `reviews/<TASK_ID>.attest.json` 검증 완료 후 최종 완료 보고를 출력한다.
