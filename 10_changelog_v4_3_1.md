# 10. Changelog — V4.2 → V4.3 → V4.3.1 → V4.3.1-E1

- 작성일: 2026-12-15. V4.3.1 근거(F01~F12, H01~H06, V01~V06의 채택·수정·기각)는 `V4.3.1_Freeze_Report.md` §1과 `00A` §7.
- 원칙: 이전 본문은 삭제하지 않는다. 추가는 `[V4.3.1]` 표기로 원 위치에 넣고, 대체한 문장은 Part II §B에 원문을 보존한다. 문서 전체를 다시 쓴 09는 V4.3 원본 파일을 `history/v4_3/`에 바이트 그대로 둔다. 사용자 확정 전제 P1~P12는 바뀌지 않았다.

## Part III. V4.3.1 → V4.3.1-E1 (Final Freeze + Errata 1, 2026-12-16)
- 근거: 사용자 최종 결정 UD-01~UD-04와 GPT 추가 재감사의 국소 수정(P0-02·05·07, P1-01~04, T01~T06, D01~D04). 항목별 "기존 문제 / 수정 내용 / 파일·섹션 / 구현 시점 / 삭제·유예 / 최소 검수"는 `V4.3.1_Freeze_Report.md`(E1판) §1.
- 보존: 정오표 이전 정본 17개 파일은 `history/v4_3_1/`에 바이트 그대로 두었고, 파일별 unified diff는 `history/diff_v4_3_1_to_v4_3_1_E1.patch`. 파일명은 바꾸지 않았다.
- 원칙: 충돌하는 기존 문구는 문서 끝에 덧붙이지 않고 원 위치에서 직접 고쳤으며(D03), 고친 위치에 `[E1]` 표기를 남겼다. 사용자 확정 전제 P1~P12는 변경하지 않았고 UD-01~UD-04를 같은 지위로 추가했다(00A §8.1).

### III.A 문서 내 변경 목록
| # | 문서 | 유형 | 내용(앞부분) | 근거 |
|---|---|---|---|---|
| 09-1 | 09 | REPLACE(섹션) | # 09. Research Cycle & Learning Loop — 실행 루프 정본 (V4.3 신설, V4 | E1 |
| 09-2 | 09 | REPLACE(섹션) | ③ 시장 증거는 동결 이후 prospective 관측뿐이다(P5). ①·②는 어떤 후보의 승격·확대·기각 근 | D03 09 §0, T06 |
| 09-3 | 09 | REPLACE(섹션) | - **[V4.3.1]** 2개 연속 Cycle에서 Stage 2 생존 Card가 0이고 | D01, UD-03 |
| 09-4 | 09 | REPLACE(섹션) | ## 2. 사이클 단계 | UD-03, P0-07, P1-01, P1-02 |
| 09-5 | 09 | REPLACE(섹션) | method: UNCONDITIONAL/EVENT_STUDY/RANK_SPREAD/NET_CARRY/EXEC | T01, T05 |
| 09-6 | 09 | REPLACE(섹션) | ### 3.3 슬롯 배분 | P1-02, UD-01, D03 07↔09 |
| 09-7 | 09 | REPLACE(섹션) | ### 3.4 Triage | P0-07, T01, T05 |
| 09-8 | 09 | REPLACE(섹션) | ### 3.5b Full-pipeline Synthetic Replay | T06 |
| 09-9 | 09 | REPLACE(섹션) | ### 4.1 Autopsy & Lesson | P1-03, UD-01 |
| 09-10 | 09 | REPLACE(섹션) | ### 4.2 Research Map | F03, D03 04 §2, UD-01 |
| 09-11 | 09 | REPLACE(섹션) | - 슬롯별 context pack(토큰 상한 내): 관련 셀 요약, notable observations·E | D03 09 §4.4 |
| 09-12 | 09 | REPLACE(섹션) | ### 4.6 Reopen Audit | UD-01, P1-01..03 |
| 09-13 | 09 | REPLACE(섹션) | ## 5. 레코드 | UD-01, D01, P0-07, P1-02, P1-04, T06 |
| 1 | 00 | REPLACE | - 버전: **V4.3.1 Final Freeze + Errata 1 (V4.3.1-E1)** / 2026-12-16 / V4.3.1에 사용자 최종 결정 4건(UD-01~UD-04)과 국소 수정(P0-02·P0-05… | E1 버전 |
| 2 | 00 | REPLACE | 자체 투자 연구의 HAC/Shadow 등의 절차를 강제하지 않는다. **[E1 UD-04]** 연구 OS는 알파 생성·시뮬레이션·계정별 제출 가능 여부(SUBMITTABLE) 판정과 보고까지 하며, 실제 제출은 사용… | UD-04 |
| 3 | 00 | REPLACE | 신규 OS는 전략 발견, 검증, 동결, 검토를 담당한다. **[E1 UD-03]** 초기 책임은 시장 관측·가설 생성·구현·Dev/IS 검증·사전등록 OOS 검증·적격 판정·적격 전략과 연구 결과 보고(`LIVE_P… | UD-03 |
| 4 | 00 | REPLACE | B --> E[LIVE_PILOT_READY 후보 보고 → 사용자가 별도 Trading System 이전 판단] | UD-03 |
| 5 | 00 | REPLACE | C --> W[SUBMITTABLE 보고 → 사용자 수동 BRAIN 제출] | UD-04 |
| 6 | 00 | REPLACE | 역할별 성공 기준, archive 원문 부록(Appendix A). → V4.3.1-E1: 사용자 결정(불확실 전략 보존 없음, 연구자별 로컬 평가, LIVE_PILOT_READY 보고 종료, WQ 수동 제출), T… | E1 |
| 7 | 00 | REPLACE | **[V4.3.1-E1] 우선순위.** P0 = (i) 공통 Day-1 통제(연구자 로컬 예산 예약, Zone 권한, append-only ledger, prospective 수집, WQ 제출 경로 차단) + 준비된… | D01, UD-02~04 |
| 8 | 00 | ADD | **[V4.3.1-E1]** 정오표 1은 GPT의 추가 재감사와 사용자 최종 결정을 반영한 국소 수정이며 아키텍처를 재설계하지 않았다. 판정은 `V4.3.1_Freeze_Report.md`(E1판), 정오표 이전 보… | E1 |
| 9 | 00 | ADD | ## 7. [V4.3.1-E1] 문서 계층과 검색 범위 (D04) / 계층 / 내용 / 위치(초기) / Researcher 자동 검색 / /---/---/---/---/ / 1 Full Design Archive /… | D04 |
| 10 | 00A | REPLACE | # 00-A. Decision Log & Fixed Premises — V4.3.1 Final Freeze + Errata 1 (V4.2 기반, §6 V4.3, §7 V4.3.1, §8 E1 결정) | E1 |
| 11 | 00A | REPLACE | - canonical 문서 00~11, Appendix A, 10 changelog 및 archive 보존 방식. V4.1·V4.2·V4.3·V4.3.1과 충돌할 때 V4.3.1-E1 규칙 우선(§8). | E1 |
| 12 | 00A | REPLACE | 데이터·평가 노출은 네트워크 단위로 추적. *[E1 해석, UD-02] 네트워크 단위 추적은 각 연구자의 로컬 기록과 공유 Research Export를 통한 사후 집계를 뜻하며, 중앙 실시간 통제·전역 예약을 뜻하… | UD-02 |
| 13 | 00A | REPLACE | 연구 OS는 전략 Export 및 연구적 검증까지만. *[E1 해석, UD-03] 초기 책임은 LIVE_PILOT_READY 후보의 사용자 보고까지이며 Export 자동화는 범위 밖.* | UD-03 |
| 14 | 00A | REPLACE | 동결·봉인·Export 인간 승인, WQ 제출 별도. *[E1] WQ 제출은 사용자 수동(UD-04), Export는 초기 범위 밖(UD-03)* / | UD-03, UD-04 |
| 15 | 00A | REPLACE | 생성·관측·선별·튜닝 절차는 full-pipeline synthetic replay로 점검하되 1~2회 실행은 PIPELINE_SMOKE_TEST이며 오발견 확률 주장은 충분한 반복 실험에서만 한다([E1 T06])… | T06, D03 |
| 16 | 00A | REPLACE | / P15 / **[E1 축소, UD-03] Evidence 분류**: E0 Dev(적응) → E1 동결 평가의 evidence_class `HISTORICAL_PASS`(노출 가능 역사 구간) / `INDEPEND… | UD-03 |
| 17 | 00A | REPLACE | 경제적 효과와 메커니즘 증거는 별도 판정한다. *[E1] PILOT_ELIGIBLE 경로는 폐지(UD-01·UD-03).* | UD-01 |
| 18 | 00A | REPLACE | / D-10 / **[E1 폐기, UD-04]** batch approval 없음. WQ 제출은 사용자가 BRAIN에서 직접. *원 문구: "WQ 제출은 계정별 batch approval. 자동 제출 OFF 유지"*… | UD-04 |
| 19 | 00A | REPLACE | - (E1: LIVE_PILOT은 연구 OS 범위 밖으로 이동해 검증 가정에서 제외) | UD-03 |
| 20 | 00A | REPLACE | Cohort는 선택 규칙·후보 집합·기간·기준·release 규칙까지 **연구자별 로컬로** 사전등록하며 네트워크 수준은 공유 기록의 사후 집계다([E1] UD-02, 03 §5.1). | UD-02 |
| 21 | 00A | REPLACE | *[E1 축소, UD-03]* 초기에는 Candidate Report(03 §6.3)에 개별 전략 위험 항목(MaxDD·Calmar·비용·stress·노출·헤지 조건)을 담는 것으로 충분하다. Strategy Ris… | UD-03 |
| 22 | 00A | REPLACE | / D-16 / **[E1 정정, UD-04] GenomicWQB 제출 경로 차단**: 자동 제출 기능을 비활성화하거나 연구 OS 호출 경로에서 제거하고 W0에서 확인한다. 어떤 worker에도 제출 권한 없음, b… | UD-04 |
| 23 | 00A | REPLACE | / D-17 / 예산 종류별 예약·throttle(01 §2). 경고·제한 비율 초기값 80%/95%는 캠페인 전 선택. *[E1 D02] 예약 항목 확장(입력·출력·reasoning 토큰, tool 비용, 재시도,… | D02 |
| 24 | 00A | REPLACE | Full-pipeline replay는 생성·선별·튜닝 정책을 기본값으로 채택할 때 1–2회(*[E1 T06] PIPELINE_SMOKE_TEST*) / | T06 |
| 25 | 00A | REPLACE | - (E1: 실운용 연동 시점의 가정으로 이동) 외부 트레이딩 시스템이 ExportRiskContract 필드를 수용하고 ack를 반환할 수 있다. | UD-03 |
| 26 | 00A | REPLACE | - (E1 T06로 철회) 1~2회 replay는 smoke test로만 해석한다. | T06 |
| 27 | 00A | ADD | ## 8. V4.3.1-E1 결정 (2026-12-16, 정오표 1) §8은 §1~§7과 충돌하면 우선한다. 충돌하던 행은 위에서 직접 수정하고 `[E1]`로 표시했다. 상세 근거·검수는 `V4.3.1_Freeze_… | E1 §8 |
| 28 | 01 | REPLACE | 연구자별·캠페인별 예산을 각 연구자가 로컬에서 기록·관리한다. **[E1 UD-02]** 공유 평가 코호트를 위한 네트워크 차원의 사전 할당·전역 예약·중앙 hard cap은 두지 않는다. | UD-02 |
| 29 | 01 | REPLACE | **[V4.3.1-E1] 예산 예약과 종류별 throttle(D-17, F10, D02).** 각 job은 실행 전에 필요한 예산을 **종류별로 모두** 예약한 뒤 실행하며 하나라도 부족하면 실행하지 않는다. *Mo… | D02, UD-02 |
| 30 | 01 | REPLACE | 고정 전략 진단(same-spec placebo), full-pipeline synthetic replay(1~2회는 PIPELINE_SMOKE_TEST), 독립적인 신규 시장 증거의 역할을 구분한다(09 §0, §… | T06, D03 |
| 31 | 01 | REPLACE | - Own: 데이터/실행/회계 무결성 → 순수익 경제성 → 강건성·불확실성 → IS·사전등록 OOS 판정 → `LIVE_PILOT_READY` 보고. 단계별 순차 비용 투입. **[E1 UD-01]** 사전등록 기준… | UD-01, UD-03 |
| 32 | 01 | REPLACE | → SUBMITTABLE 판정·보고 → 사용자 수동 제출([E1] UD-04) → received compensation. | UD-04 |
| 33 | 01 | REPLACE | / Human Director / 예산·정책 승인, 동결·OOS 평가 개시 승인, LIVE_PILOT_READY 후보 검토, WQ 수동 제출, 동료 권한 / 사람 / | UD-03, UD-04 |
| 34 | 01 | REPLACE | Campaign Envelope 승인 후 허용 범위의 discovery, Stage 0~3, 사전등록 및 제한된 refinement는 자율. Legacy 승인 규칙을 위반하면 adapter 차단(필요 시 기존 절차를… | UD-03, UD-04 |
| 35 | 01 | REPLACE | 반복 구현 오류, 실질 중복 생성의 반복(정확히 같은 실험은 fail-fast 사유가 아니라 저장 결과 재사용, 09 §3.4), 응답/실험 제한 초과. | D03 01 §6 |
| 36 | 02 | REPLACE | 성과 Gate 및 Sprint 시점은 V4.3.1-E1 03/05/09/11 우선. | D03 02 |
| 37 | 02 | ADD | *[E1 UD-01] `DORMANT_UNLOVED`·`DORMANT`는 사일로·연구 영역의 상태 표기이며 개별 전략의 보존·자동 재활성화 큐를 뜻하지 않는다.* | UD-01 |
| 38 | 02 | REPLACE | / WQ / ACTIVE / GenomicWQB typed AST/GA/LLM, 필드 탐색, 제출 적격성·상관 확인과 보고(실제 제출은 사용자 수동, UD-04), 보상 기록. / | UD-04 |
| 39 | 03 | REPLACE | 기존 Stage 0~6 번호 유지하여 migration 비용 최소화. **[E1 UD-03]** 초기 연구 OS의 범위는 Stage 0~4와 `LIVE_PILOT_READY` 판정·보고까지이며 Stage 5·6은 참… | UD-03 |
| 40 | 03 | REPLACE | 부족하면 실행하지 않고 DEFERRED(큐 없음)로 기록하거나 탐색용으로만 쓴다. | UD-01 |
| 41 | 03 | REPLACE | [E1] PILOT_ELIGIBLE 경로 폐지(UD-01). / | UD-01 |
| 42 | 03 | REPLACE | 경제성 기준 미달 후보는 REJECT([E1] signal pool 보존 없음, UD-01). | UD-01 |
| 43 | 03 | REPLACE | primary 경제성 판정은 실행 방식별 비관 비용(§3.1, T05), c* 병기. / | T05 |
| 44 | 03 | REPLACE | / 4 Frozen OOS / historical gate / 동결 정책의 사전등록 평가 / 코드·데이터·정책·비용·모델·선별 및 코호트 hash pin, 고정 기준 적용. exposure 여부와 실제 release… | UD-03, P0-05 |
| 45 | 03 | REPLACE | / 5 Prospective Shadow / 새로운 시간의 평가 / **[E1 UD-03] 초기 범위 밖(참고 정의).** 동결 후 새로운 데이터, parity, operational integrity 및 실현 가능… | UD-03 |
| 46 | 03 | REPLACE | / 6 Export / 전략 전달 / **[E1 UD-03] 초기 범위 밖(참고 정의).** 초기에는 적격 전략을 Candidate Report(§6.3)로 사용자에게 보고하고 다음 연구로 넘어간다. Export b… | UD-03 |
| 47 | 03 | REPLACE | **[E1 UD-01]** Stage 1에서 예측/edge가 양호해도 Stage 3 비용 후 사전등록 기준에 못 미치면 REJECT한다. `SIGNAL_POOL`·분산 슬리브·`DORMANT_UNLOVED` 같은 별… | UD-01 |
| 48 | 03 | REPLACE | / Trigger / 입력 ≥2 → ablation: **변수 제거 + 적절한 재추정** 후 사전등록 비교 기준으로 비교(우선). 입력 noise 치환(Finding Alphas Ch.15)은 선택 진단이며 데이터 … | T03 |
| 49 | 03 | REPLACE | / Trigger / 중첩 보유기간·자기상관 → HAC·block bootstrap. lag는 보유기간을 수익률 관측 빈도 단위로 환산한 중첩 길이에서 출발해 실제 자기상관(ACF) 구조를 보고 정한다. 보유기간 이… | T02 |
| 50 | 03 | REPLACE | / Trigger / 사건 수 적음 → MDE·검정력 기록. 결론 불가면 INCONCLUSIVE + REJECT(INSUFFICIENT_EVIDENCE), 재연구 큐 없음([E1 UD-01]) / 0–3 / 증거 수… | UD-01 |
| 51 | 03 | REPLACE | / Trigger / 생성·선별·튜닝 정책을 캠페인 기본값으로 채택 → full-pipeline synthetic replay 1~2회 = `PIPELINE_SMOKE_TEST`(09 §3.5b, [E1 T06]).… | T06 |
| 52 | 03 | REPLACE | - 다중검정의 1차 통제는 연구자 로컬 cohort 사전등록과 로컬 Evidence budget이다(§5.1). Evidence budget은 평가 접근을 통제하는 수단이며 유의수준·FDR을 보장하지 않는다([E1 … | UD-02, P0-02 |
| 53 | 03 | REPLACE | **[E1 T04]** CAGR·MaxDD·Calmar는 외부 현금흐름을 제거한 성과지수 $I_t=\prod_{s\le t}(1+r_s)$ 기준으로 계산한다: MaxDD = min_t(I_t/max_{s≤t} I_s… | T04 |
| 54 | 03 | ADD | **[E1 T01]** 비용 비교는 같은 평가 기간·같은 자본 기준(NAV 또는 투자자본)에서 기대 gross PnL, 실제 거래대금(Σ/Δ포지션 명목//자본), 비용(거래대금 × 실행 방식별 비용률 + carry·… | T01 |
| 55 | 03 | REPLACE | - Stage 3의 primary 경제성 판정은 사일로 Factsheet의 **실행 방식별 비관 비용**으로 한다([E1 T05]). taker = spread crossing + 수수료 + 슬리피지 버퍼. make… | T05 |
| 56 | 03 | REPLACE | 반복 캠페인은 연구자 로컬 코호트/Evidence budget으로 관리; 공유 Research Export로 네트워크 탐색 수를 사후 집계하되(불명은 UNKNOWN) 단순 합산이 곧 유효 FWER 보장이라는 주장 금… | UD-02 |
| 57 | 03 | REPLACE | ### 5.1 [V4.3.1-E1] Cohort·Evidence Budget — 연구자 로컬 관리 (P18, V02, UD-02, P0-02) - **cohort_id와 evidence_scope를 구분한다(P0-0… | UD-02, P0-02 |
| 58 | 03 | REPLACE | `execution_status: VALID / INVALID / BLOCKED`; `evidence_status: SUPPORTED_IN_SCOPE / INCONCLUSIVE / REFUTED_IN_SCOPE`; … | UD-01 |
| 59 | 03 | REPLACE | ### 6.2 [V4.3.1-E1] Own Lifecycle 상태와 판정 매핑 (정본, UD-03) Lifecycle state는 후보가 "어디에 있는가", decision은 "판정이 무엇인가"다. 두 enum을 섞… | UD-03, UD-01 |
| 60 | 03 | REPLACE | - 채택된 overlay는 Candidate Report(§6.3)의 policy 일부로 보고한다. | UD-03 |
| 61 | 03 | REPLACE | ### 6.5 [V4.3.1] Strategy Risk Fingerprint (P19, V03) — [E1 UD-03] 참고 계약: 초기에는 §6.3 Candidate Report의 위험 항목만 필수, 아래 전체 표… | UD-03 |
| 62 | 03 | REPLACE | ### 6.6 [V4.3.1] Export 이후: Decay·비용 drift·중단의 경계 (P19, V04) — [E1 UD-03] 참고 계약(초기 범위 밖) | UD-03 |
| 63 | 03 | REPLACE | ## 7. WQ Commercial Judge (별도 상태 머신, [E1] UD-04 개정) `GENERATED → SYNTAX_VALID → SIMULATED → METRIC_CHECKED → SUBMISSION_… | UD-04 |
| 64 | 04 | REPLACE | (2) Research Map 셀 라벨은 결정론 규칙으로만 갱신하고 | D03 04 §2 |
| 65 | 04 | REPLACE | (4) [E1] 반증·기각 판정은 (hypothesis_version, scope) 단위 `scope_verdicts`(REFUTED / REJECTED_INCONCLUSIVE)에 기록하고 셀 라벨은 요약이다. RE… | D03 04 §2, UD-01 |
| 66 | 04 | ADD | **[E1 D04] 문서 계층과 검색 범위.** Researcher의 자동 검색 인덱스에는 Knowledge Atom(Pool A/B/C), 승인된 Skill, 허용된 Dev 기록만 넣는다. Full Design A… | D04 |
| 67 | 04 | REPLACE | [E1 UD-02] 평가 family·cohort release 회계는 각 연구자가 로컬로 하며, 공유 Research Export로 네트워크 수준을 사후 집계한다(불명은 UNKNOWN). | UD-02 |
| 68 | 04 | ADD | **[E1 UD-02] 공동 연구의 평가 노출과 증거 경고.** 각 연구자는 자기 평가를 로컬로 관리하고, 공유 Research Export(07 §3)에 평가 회계 필드를 담는다. 다른 연구자의 결과를 pull해 … | UD-02 |
| 69 | 04 | ADD | **[E1 P0-02, P0-05]** cohort_id(동결 후보 집합·평가 계약)와 evidence_scope(실제 데이터 기간·시장·종목·정보·노출 범위)를 따로 기록하며 새 cohort_id는 새 독립 증거가… | P0-02, P0-05 |
| 70 | 04 | REPLACE | 연구 목적 Shadow가 실제 주문을 대신하지 않음. [E1 UD-03] 연구 목적 Shadow 운영은 초기 범위 밖이며, Day-1 수집 데이터는 향후 `INDEPENDENT_OOS` 평가용이다. | UD-03 |
| 71 | 04 | ADD | [E1] 추가: peer 결과가 영향을 준 파생 Card에 evidence_warnings와 노출 상속이 붙음; 노출 구간 재검증 결과가 새 cohort_id에도 HISTORICAL_PASS로 분류됨; Researc… | UD-02, D04, P0-05 |
| 72 | 05 | ADD | **[E1 D01·D04]** EVRL-Lite에서는 이 중 `core/{budget,prompt_compiler}`, `research/{cycle,hypothesis}`(단순 CLI), `evaluation/st… | D01, D04 |
| 73 | 05 | REPLACE | Candidate Report(03 §6.3)는 첫 IS 통과 후보 전에, Strategy Risk Fingerprint 전체·ExportRiskContract·StrategyExport는 실운용 연동 시(초기 범위… | UD-03 |
| 74 | 05 | REPLACE | Own [E1, 03 §6.2가 정본]: PROPOSED→TRIAGED→REGISTERED/LOCKED→IMPLEMENTED→(Stage 0–3 RUNNING)→IS_EVALUATED→FREEZE_PENDING→FR… | UD-03, UD-01, UD-04 |
| 75 | 05 | ADD | **[E1 P0-05] Tier B 신뢰 경계.** 동결 코드의 hash는 변경 여부만 확인하며 안전성이나 평가 독립성을 보장하지 않는다. Tier B에서도 AI 생성 전략 코드를 신뢰하지 않는다. 기능을 나눈다: … | P0-05 |
| 76 | 05 | ADD | [E1 UD-03] backtest vs shadow parity는 실운용 연동 시의 항목이다. 초기에는 가능한 경우 batch vs streaming·warmup 재현 결과를 Candidate Report에 넣는다… | UD-03 |
| 77 | 05 | REPLACE | ## 6. Strategy Export 최소 계약 — [E1] 참고 계약(초기 범위 밖) **[E1 UD-03]** 초기 연구 OS는 적격 후보를 Candidate Report(03 §6.3)로 사용자에게 보고하고 … | UD-03 |
| 78 | 05 | REPLACE | **[V4.3.1-E1] 최소 구현 순서 (D01; V4.3.1 표를 대체, 원문은 `history/v4_3_1/`).** WQ와 Own은 독립 준비도를 가지며 준비된 경로부터 가동하고 서로 기다리지 않는다. 기간은… | D01, UD-01~04 |
| 79 | 05 | REPLACE | WQ 계정별 check 기록과 연구 OS 제출 경로 부재; | UD-04 |
| 80 | 05 | REPLACE | reproducible Candidate Report and no order key. | UD-03 |
| 81 | 05 | REPLACE | (실운용 연동 시) 03 §6.5·§6.6, 05 §6 fixture; | UD-03 |
| 82 | 05 | REPLACE | 06 §8(템플릿 재사용·cache·실패 복구·계정 격리, 연구 OS의 어떤 경로에서도 submit 불가, 공식 검사 누락·실패·PENDING·ERROR·fallback 결과는 SUBMITTABLE로 기록되지 않음,… | UD-04 |
| 83 | 05 | ADD | **[E1] 추가 검수:** 03 §6.1(경제적 기각 INCONCLUSIVE+REJECT와 REFUTED 기준 구분), 03 §6.2(LIVE_PILOT_READY 이후 자동 상태 없음, evidence_class… | E1 |
| 84 | 06 | REPLACE | 각 Card는 `route`(R01~R06/RANDOM/OPEN_DISCOVERY)와 | P1-02 |
| 85 | 06 | REPLACE | **Sprint 1** (Lesson 기반, 새 데이터·실질적으로 다른 가설 필요, 09 슬롯) / | UD-01 |
| 86 | 06 | REPLACE | RANDOM(미탐색 셀) 슬롯을 추가했다. [E1] 분류체계 밖 현상을 위한 OPEN_DISCOVERY 슬롯을 추가했다(09 §3.3).* | P1-02 |
| 87 | 06 | REPLACE | 전략도 **[E1 UD-01]** 별도 보존·재활성화 큐로 관리하지 않는다. 스타일 스프레드 확대·크라우딩 완화 자체를 새 관측 데이터로 삼아 새 가설(R04·OPEN_DISCOVERY)로 연구할 수 있다. `DOR… | UD-01 |
| 88 | 06 | REPLACE | 표본 부족 시 `INSUFFICIENT_EVIDENCE`로 기록하고 기각, UD-01) | UD-01 |
| 89 | 06 | REPLACE | Dynamic knowledge retrieval는 04 정책 준수. **[E1 P1-01] DATA_OPPORTUNITY task**(11 §5.12): 기존 가설에 부족한 데이터를 요청하는 DATA_GAP과 달리… | P1-01 |
| 90 | 06 | REPLACE | 을 full-pipeline synthetic replay(09 §3.5b)로 점검한다. 1~2회 실행은 `PIPELINE_SMOKE_TEST`이며 batch 수준 오발견률 판단에는 충분한 반복과 적절한 DGP가 필… | T06, P1-04 |
| 91 | 06 | REPLACE | / 자동 Submit / **[E1 D-16, UD-04]** 비활성화하거나 연구 OS의 호출 가능 경로에서 제거. 어떤 worker에도 제출 권한 없음. W0에서 차단을 확인하기 전 baseline(W0.5) 실행… | UD-04 |
| 92 | 06 | REPLACE | / **신규** SUBMITTABLE 보고·수동 기록 / 계정별 SUBMITTABLE 후보(수식·설정·계정·check snapshot·확인 시점)를 사용자에게 보고. 사용자가 BRAIN에서 직접 제출 후 SUBMIT… | UD-04 |
| 93 | 06 | REPLACE | ### 8.2 상태 매핑 (03 §7과 정합, [E1] UD-04 개정) `GENERATED → SYNTAX_VALID(lint) → SIMULATED → METRIC_CHECKED → SUBMISSION_CHECK… | UD-04 |
| 94 | 06 | REPLACE | 가능하면 사용자의 수동 제출 전에 비교하거나 시점 block으로 나눈다. | UD-04 |
| 95 | 06 | REPLACE | ### 8.6 batch 판단 규칙·적응 위험·예산 | UD-04 |
| 96 | 06 | REPLACE | SUBMITTABLE 판정은 플랫폼 공식 check 결과로만 하며 제출은 사용자가 직접 한다. | UD-04 |
| 97 | 06 | REPLACE | 공식 검사 우회 금지. | UD-04 |
| 98 | 07 | REPLACE | 생성·선별 절차는 full-pipeline synthetic replay로 점검한다(P14, 09 §3.5b; 1~2회는 PIPELINE_SMOKE_TEST). | T06 |
| 99 | 07 | REPLACE | 사전등록 상한 초과 시 09 §3.3의 집중도 규칙(가장 집중된 경로 −1, OPEN_DISCOVERY 또는 R05 +1; RANDOM은 1 고정)을 Full EVRL에서 적용한다([E1] D03 07↔09 통합). | D03, P1-02 |
| 100 | 07 | REPLACE | policy_version: v4.3.1-e1 | D03 07 |
| 101 | 07 | REPLACE | evidence_status: INCONCLUSIVE # [E1] 경제 기준 미달 + 반증 증거 불충분(03 §6.1). REFUTED_IN_SCOPE는 사전 정의 반증 기준을 충족할 때만 decision: REJE… | UD-01, D03 07 |
| 102 | 07 | ADD | evaluation_accounting: # [E1 UD-02] 연구자별 로컬 평가의 공유 필드 hypothesis_root_id: example_root strategy_lineage: [example_h001] … | UD-02 |
| 103 | 07 | ADD | **[E1 UD-02] 연구자별 평가와 peer 결과 활용.** 각 연구자는 evaluation cohort·Evidence Budget·trial accounting·노출 기록·동결·평가 기록·공개 범위를 자기 로… | UD-02 |
| 104 | 07 | REPLACE | [E1 UD-02] 중앙 trial·exposure ledger와 공유 sealed cohort budget은 두지 않는다. 연구자별 로컬 관리와 공유 Export의 사후 집계로 대신한다(04 §3, 03 §5.1)… | UD-02 |
| 105 | 08 | REPLACE | **[V4.3.1-E1]** 패키지는 `README.md`(인계 체크리스트 포함), 정본 14개(`00`, `00A`, `01`~`11`, `A_appendix_archive_v4_1_reference_v4_3_1.… | D03 08 §1 |
| 106 | 08 | REPLACE | / 외부 Trading System의 Strategy Export interface / read-only 명세/API schema, instrument IDs/capabilities/cost/state require… | UD-03 |
| 107 | 08 | REPLACE | / [V4.3] LIVE_PILOT 자본 cap·kill rule 승인 경로 / [E1] 초기 범위 밖, 실운용 연동 시(UD-03) / | UD-03 |
| 108 | 08 | REPLACE | / [V4.3.1-E1] GenomicWQB checkout pin·README 대비 기능·자동 제출 비활성화 또는 호출 경로 제거 확인(D-16, UD-04) / WQ W0.5 가동 조건(05 §7.2) / | UD-04 |
| 109 | 08 | REPLACE | / [V4.3.1] 외부 시스템의 ExportRiskContract 수용·ack / [E1] 실운용 연동 시 참고(UD-03), 초기 조건 아님 / | UD-03 |
| 110 | 08 | REPLACE | 2. P1~P20, UD-01~UD-04 및 R-01~R-30 재논쟁 금지. | E1 |
| 111 | 08 | REPLACE | 4. WQ는 W0 → W0.5(기존 GenomicWQB baseline, 05 §7.2), Own은 O0 → EVRL-Lite(05 §7.3)로 가장 저비용인 연구를 먼저 가동. | D01 |
| 112 | 08 | REPLACE | 6. 동결·OOS 평가 승인 전제 준수, Own은 LIVE_PILOT_READY 보고에서 종료, WQ 제출은 사용자 수동. | UD-03, UD-04 |
| 113 | 09 | REPLACE | [E1] `PILOT_ELIGIBLE` 경로는 폐지되었다(UD-01·UD-03). 보조예측 미검증 상태를 메커니즘 증거로 대체할 수 없다. | UD-01 |
| 114 | 11 | REPLACE | 프롬프트 성능·비용은 미실측이다. **[E1, 2026-12-16]** 정오표: `DATA_OPPORTUNITY`(§5.12)·`OPEN_DISCOVERY`(§5.13) skill과 절차 few-shot(§5.14)… | E1 |
| 115 | 11 | REPLACE | ### 5.7 LESSON_DERIVATION (구 NEAR_MISS_DERIVATION) / Researcher | UD-01 |
| 116 | 11 | REPLACE | [E1] 목적은 기각된 전략의 구제가 아니라 새 데이터 또는 실질적으로 다른 경제 가설의 도출이다. 그런 근거가 없으면 STOP_SCOPE를 반환하라. Dev Lesson(DEV_POSITIVE_PATTERN·BOU… | UD-01, P1-03 |
| 117 | 11 | REPLACE | / Feedback Explorer / `LESSON_DERIVATION`, | UD-01 |
| 118 | 11 | ADD | ### 5.12 [E1] DATA_OPPORTUNITY / Researcher (Director도 요청 가능, P1-01) ```text 목표는 기존 가설에 부족한 데이터를 요청하는 것(DATA_GAP)이 아니라, … | P1-01, P1-02, P1-04 |
| 119 | 11 | REPLACE | 1. Researcher INSIGHT_DISCOVERY / OPEN_DISCOVERY / DATA_OPPORTUNITY → 질문 제안 | P1-01, P1-02 |
| 120 | 11 | REPLACE | 기존 흐름 대비 증분은 06 §8.5의 순차 비교로만 판단한다. | D03 11 §7 |
| 121 | 11 | REPLACE | **[E1 UD-04]** 실제 제출은 사용자가 BRAIN에서 직접 하며 어떤 Role·worker에도 제출 권한이 없다. WQ 작업의 출력은 SUBMITTABLE 판정과 보고까지다(03 §7). | UD-04 |
| 122 | 11 | ADD | common/{open_discovery,data_opportunity,lesson_derivation,academic_extension,contradiction_research,procedural_retrospec… | P1-01, P1-02 |
| 123 | 11 | ADD | - **[E1 P1-04] Attack capability fixture**(선택, 기존 synthetic null/alternative suite에 추가): 약한 조건부 신호 발견, horizon에 따라 방향이 바… | P1-04, UD-04 |
| 124 | 05 | REPLACE | (삭제) | D01: V4.3.1 구현 순서 표 제거(05 §7.1–7.4로 대체) |
| 125 | 06 | REPLACE | `CHECK_UNVERIFIED`로 기록하고 SUBMITTABLE 판정에 쓰지 않는다 | UD-04 용어 통일 |
| 126 | 06 | REPLACE | / ERROR·CHECK_UNVERIFIED / 기술 문제로 분리, 공식 검사 결과를 다시 확보한 뒤 판단(제출로 확인하지 않음). | UD-04 |
| 127 | 11 | REPLACE | contradiction·lesson(R06)·OPEN_DISCOVERY 슬롯 | UD-01, P1-02 |
| 128 | 11 | REPLACE | map, Dev lesson(DEV_POSITIVE_PATTERN 등), budget. [E1] 불확실 전략 보존 목록은 없다(UD-01). | UD-01 |
| 129 | 11 | REPLACE | peer score/strategy ranking, Dev lesson의 성과 요약 | UD-01 |
| 130 | 11 | REPLACE | (05 §7.3 O3 Full EVRL) | D03 참조 정정 |
| 131 | 00A | REPLACE | 실제 연구 기록이 생긴 뒤(05 §7 (vi); E1 이후 05 §7.3 O3)로 미룬다. | D03 참조 정정 |
| 132 | 08 | REPLACE | ## 5. Sprint 0(E1: Day-1·W0·O0, 05 §7) 필수 입력값 및 차단 조건 | D01 용어 정렬 |
| 133 | 08 | REPLACE | 3. Sprint 0(Day-1·W0·O0)에서 existing repo | D01 용어 정렬 |
| 134 | 05 | INSERT | ### 7.5 검수 (acceptance) 제목 추가 | D01 구조 정리 |

09는 섹션 단위로 다시 썼다(§0 일부, §2, §3.3, §3.4, §3.5b, §4.1, §4.2, §4.6–4.7, §5–6). 원문은 `history/v4_3_1/09_…`.

### III.B 대체된 V4.3.1 원문 (00~08, 11; 09는 history 참조)
#### III.B.1 [00] (E1 버전)
````text
- 버전: **V4.3.1 Final Freeze** / 2026-12-15 / 구현 착수용 기준 명세(V4.3 후속 재감사 F01~F12·H01~H06·V01~V06 반영, 구현·수익성 미검증). 모든 변경은 `10_changelog_v4_3_1.md`에 위치·근거와 함께 기록한다.
````

#### III.B.2 [00] (UD-04)
````text
자체 투자 연구의 HAC/Shadow 등의 절차를 강제하지 않는다.
````

#### III.B.3 [00] (UD-03)
````text
신규 OS는 전략 발견, 검증, 동결, 검토, Export 및 연구 목적 Shadow까지 담당한다.
````

#### III.B.4 [00] (UD-03)
````text
B --> E[Strategy Export: 별도 Trading System]
````

#### III.B.5 [00] (UD-04)
````text
C --> W[승인된 BRAIN 제출]
````

#### III.B.6 [00] (E1)
````text
역할별 성공 기준, archive 원문 부록(Appendix A).
````

#### III.B.7 [00] (D01, UD-02~04)
````text
**[V4.3.1] 우선순위.** P0 = (i) 공통 Day-1 통제(예산 예약, Zone 권한, append-only ledger, prospective 수집, WQ no-submit) + 준비된 수익 경로의 최소 구현: WQ는 GenomicWQB 재사용 + 신규 연구 능력(06 §8), Own은 EVRL(09 Research Cycle·EDA sub-loop, 11의 4 Role 프롬프트·Prompt/Context Compiler 최소형, Stage 0–3 + MVS + 비관 비용, Dev verdict·lesson, Sandbox Tier A). P1 = 첫 동결 후보 전 Zone B cohort·release(03 §5.1, 04 §4), 첫 Export 전 Strategy Risk Fingerprint·ExportRiskContract·외부 ack(03 §6.5, 05 §6), 학습 갱신 전체, Korea 활성, 경량 협업. P2/Deferred = prompt·모델·GA 증분 비교, full-pipeline replay 정기화, semantic matcher, Drive mount, Wiki, Portfolio, TSFM, MAP-Elites. **WQ-first는 비용·보상에 관한 현재 가설인 구현 기본값이며 사용자 확정 순서나 WQ 수익 보장이 아니다.** WQ와 Own 중 준비된 경로부터 가동하고 다른 경로의 완료를 기다리지 않는다(00A D-01).
````

#### III.B.8 [00A] (E1)
````text
# 00-A. Decision Log & Fixed Premises — V4.3.1 Final Freeze (V4.2 기반, §6 V4.3 결정, §7 V4.3.1 결정)
````

#### III.B.9 [00A] (E1)
````text
- canonical 문서 00~11, Appendix A, 10 changelog 및 archive 보존 방식. V4.1·V4.2·V4.3과 충돌할 때 V4.3.1 규칙 우선.
````

#### III.B.10 [00A] (UD-02)
````text
데이터·평가 노출은 네트워크 단위로 추적.
````

#### III.B.11 [00A] (UD-03)
````text
연구 OS는 전략 Export 및 연구적 검증까지만.
````

#### III.B.12 [00A] (UD-03, UD-04)
````text
동결·봉인·Export 인간 승인, WQ 제출 별도 |
````

#### III.B.13 [00A] (T06, D03)
````text
생성·관측·선별·튜닝 절차의 오발견 경향은 full-pipeline synthetic replay로, 시장 증거는 동결 이후 prospective로만 주장한다.
````

#### III.B.14 [00A] (UD-03)
````text
| P15 | **Evidence Ladder**: E0 Dev → E1 Historical(Stage 4) → E2 Shadow/parity → E3 LIVE_PILOT(소자본·kill rule·외부 승인) → E4 확대(외부). LIVE_PILOT 실적은 Stage 5 prospective 증거이며 실거래 승인이 아니다. | Revenue-first와 미래 증거 대기 사이의 공백(03 §6.3) |
````

#### III.B.15 [00A] (UD-01)
````text
경제적 효과와 메커니즘 증거는 별도 판정하며 PILOT_ELIGIBLE은 보조예측 실제 통과를 요구한다.
````

#### III.B.16 [00A] (UD-04)
````text
| D-10 | WQ 제출은 계정별 batch approval. 자동 제출 OFF 유지 | 01 §6 건별 승인 해석 |
````

#### III.B.17 [00A] (UD-03)
````text
- LIVE_PILOT 자본 cap에서 얻는 정보가치가 손실 한도보다 크다.
````

#### III.B.18 [00A] (UD-02)
````text
Cohort는 선택 규칙·후보 집합·기간·기준·release 규칙까지 policy·network 단위로 사전등록한다(03 §5.1).
````

#### III.B.19 [00A] (UD-03)
````text
첫 Export 전에 Strategy Risk Fingerprint를 산출한다(03 §6.5). LIVE_PILOT·LIVE_CANDIDATE Export는 외부 시스템이 ExportRiskContract를 수용·ack한 뒤에만 승인한다(05 §6).
````

#### III.B.20 [00A] (UD-04)
````text
| D-16 | **GenomicWQB no-submit**: 첫 실행 전 자동 제출 경로가 비활성이거나 계정별 batch approval gate 뒤에 있음을 확인(필요 시 그 부분만 패치). PENDING ≠ PASS, scrape fallback 결과는 CHECKS_UNVERIFIED, 제출 후 공식 상태 재조회 |
````

#### III.B.21 [00A] (D02)
````text
| D-17 | 예산 종류별 예약·throttle(01 §2). 경고·제한 비율 초기값 80%/95%는 캠페인 전 선택 | D-12 |
````

#### III.B.22 [00A] (T06)
````text
Full-pipeline replay는 생성·선별·튜닝 정책을 기본값으로 채택하거나 개선을 주장할 때 1–2회 |
````

#### III.B.23 [00A] (UD-03)
````text
- 외부 트레이딩 시스템이 ExportRiskContract 필드를 수용하고 ack를 반환할 수 있다.
````

#### III.B.24 [00A] (T06)
````text
- Full-pipeline replay가 축소 예산에서도 의미 있는 오발견 경향을 보여준다.
````

#### III.B.25 [01] (UD-02)
````text
연구자별·캠페인별 예산을 기록하고 공유 평가 코호트 Evidence는 네트워크 차원에서 사전 할당한다.
````

#### III.B.26 [01] (D02, UD-02)
````text
**[V4.3.1] 예산 예약과 종류별 throttle(D-17, F10).** 각 job은 실행 전 예산 종류별 상한(토큰은 max_output_tokens×호출 상한, compute는 시간·RSS 상한, search는 예상 셀 수, evidence는 cohort 조회 수)을 예약하고 실제 사용으로 정산한다. 예약 합계는 hard cap을 넘을 수 없고 동시 작업도 예약으로 관리하며, 진행 중 작업도 예약 범위 안에서만 완료한다. 종류별 제한: Model 부족 → 신규 LLM 호출 제한, Compute 부족 → 신규 계산 제한, Search 부족 → 신규 EDA·변형 제한, Evidence 부족 → 해당 cohort 조회·평가 제한, WQ sim quota는 별도 hard limit. 경고·제한 시작 비율(초기값 80%/95%)은 캠페인 전에 정하는 운영 기본값이다. 95% 단계 보고는 결정론적 저비용 출력으로 만들거나 비용을 미리 예약한다. 승인 없는 예산 전용·증액 금지.
````

#### III.B.27 [01] (T06, D03)
````text
고정 전략 진단(same-spec placebo), full-pipeline synthetic replay, prospective 시장 증거의 역할을 구분한다(09 §0, §3.5–3.5b).
````

#### III.B.28 [01] (UD-01, UD-03)
````text
- Own: 데이터/실행/회계 무결성 → 순수익 경제성 → 강건성·불확실성 → 승인 Export. 단계별 순차 비용 투입. 단독 수익성이 부족한 신호와 분산 후보는 명시적으로 보존하되 최초 수익 창출 우선.
````

#### III.B.29 [01] (UD-04)
````text
→ eligible submission → received compensation.
````

#### III.B.30 [01] (UD-03, UD-04)
````text
| Human Director | 예산·정책 승인, 동결/평가/Export/WQ 제출 승인 및 동료 권한 | 사람 |
````

#### III.B.31 [01] (UD-03, UD-04)
````text
Campaign Envelope 승인 후 허용 범위의 discovery, Stage 0~3, 사전등록 및 제한된 refinement는 자율. Legacy 승인 규칙을 위반하면 adapter 차단(필요 시 기존 절차를 따름). Stage3→4/frozen Shadow, 평가 release, Export 승인, 정책/예산 변경은 인간 승인. WQ 시뮬레이션은 사전 허가 범위에서 자동; 자동 제출 기본 OFF, 계정별 명시 승인 없이는 금지. 실운용 시스템으로의 Export는 실거래 승인과 동일하지 않다. **[V4.3]** LIVE_PILOT Export(03 §6.3)는 자본 cap·kill rule을 인간이 승인해야 하며 실제 주문 승인은 외부 시스템이 한다. WQ 제출 승인은 계정별 batch 목록 단위로 할 수 있다(D-10). **[V4.3.1]** LIVE_PILOT·LIVE_CANDIDATE Export는 외부 시스템이 ExportRiskContract를 수용·ack한 뒤에만 승인한다(05 §6). 여러 pilot의 합산 손실 cap은 외부 시스템이 관리하며 pilot 교체로 초기화되지 않는다. 인간이 평가 결과를 본 뒤 연구 방향·우선순위·mandate를 바꾸면 `human_direction` event로 기록한다(04 §4).
````

#### III.B.32 [01] (D03 01 §6)
````text
반복 구현 오류, 실질 중복, 응답/실험 제한 초과.
````

#### III.B.33 [02] (D03 02)
````text
성과 Gate 및 Sprint 시점은 V4.3 03/05/09 우선.
````

#### III.B.34 [02] (UD-04)
````text
| WQ | ACTIVE | GenomicWQB typed AST/GA/LLM, 필드 탐색, 제출·상관·보상. |
````

#### III.B.35 [03] (UD-03)
````text
기존 Stage 0~6 번호 유지하여 migration 비용 최소화.
````

#### III.B.36 [03] (UD-01)
````text
부족하면 defer/탐색용.
````

#### III.B.37 [03] (UD-01)
````text
검정력 부족 후보의 `PILOT_ELIGIBLE` 표시는 보조예측 **실제 통과**가 필요(§6.3). |
````

#### III.B.38 [03] (UD-01)
````text
경제성 없는 후보 reject/defer/signal pool.
````

#### III.B.39 [03] (T05)
````text
primary 경제성 판정은 Factsheet 비관 비용(§3.1), c* 병기. |
````

#### III.B.40 [03] (UD-03, P0-05)
````text
| 4 Frozen historical gate | 동결 정책 별도 평가 | 코드·데이터·정책·비용·모델·선별 및 코호트 hash pin, 고정 기준 적용. exposure 여부와 실제 release 기록. `HISTORICAL_PASS` ≠ 순수 OOS. |
````

#### III.B.41 [03] (UD-03)
````text
| 5 Prospective Shadow | 새로운 시간의 평가 | 동결 후 새로운 데이터, parity, operational integrity 및 실현 가능한 성과. 관측 기간/사건 수/위험 기준을 사전등록, 검정력 부족이면 defer. 30~90일 일률 의무 아님. |
````

#### III.B.42 [03] (UD-03)
````text
| 6 Export | 전략 전달 | 완전한 package/승인/외부 인터페이스 검증. `EXPORT_ELIGIBLE`는 승인된 목적에 한정. 실거래 권한은 외부 시스템 책임. Canary/production은 연구 OS에서 실행하지 않음. **[V4.3]** 용도에 `LIVE_PILOT` 추가(§6.3). |
````

#### III.B.43 [03] (UD-01)
````text
Stage 1에서 예측/edge가 양호해도 Stage 3 비용 후 부진하면 `SIGNAL_POOL`(포트폴리오 연구용) 보존 가능. 분산 슬리브와 DORMANT_UNLOVED는 후속 연구 큐이며 손실 전략을 현재 수익성 후보로 승격하는 예외가 아님.
````

#### III.B.44 [03] (T03)
````text
| Trigger | 입력 ≥2 → ablation(입력을 noise로 치환; Finding Alphas Ch.15) | 2 | 불필요 자유도 | 낮음 |
````

#### III.B.45 [03] (T02)
````text
| Trigger | 중첩 보유기간·자기상관 → HAC(lag ≥ 보유기간)·block bootstrap | 1–2 | 의존성 | 중 |
````

#### III.B.46 [03] (UD-01)
````text
| Trigger | 사건 수 적음(UNDERPOWERED) → MDE·검정력 보고, PILOT_ELIGIBLE 검토 | 0–3 | FN 통제 | 낮음 |
````

#### III.B.47 [03] (T06)
````text
| Trigger | [V4.3.1] 생성·선별·튜닝 정책을 캠페인 기본값으로 채택하거나 개선을 주장 → 소형 full-pipeline synthetic replay(09 §3.5b) | 정책 단위 | 절차의 오발견·검정력 | 중–높음 |
````

#### III.B.48 [03] (UD-02, P0-02)
````text
- 다중검정의 1차 통제는 policy·network 단위 cohort 사전등록과 Evidence budget이다(§5.1).
````

#### III.B.49 [03] (T04)
````text
MaxDD = min_t(NAV_t/running_max_NAV_t -1). Calmar = CAGR/|MaxDD|,
````

#### III.B.50 [03] (T05)
````text
- Stage 3의 primary 경제성 판정은 사일로 Factsheet의 **비관 비용**(full spread crossing + 수수료 + 슬리피지 버퍼, 해당 시 funding/borrow/roll)으로 한다. 중앙값 비용 결과는 병기한다.
````

#### III.B.51 [03] (UD-02)
````text
반복 캠페인은 코호트/Evidence budget으로 관리; network 전체 탐색 수를 기록하되 단순 합산이 곧 유효 FWER 보장이라는 주장 금지.
````

#### III.B.52 [03] (UD-02, P0-02)
````text
### 5.1 [V4.3.1] Cohort·Evidence 예산의 policy/network 단위 관리 (P18, V02)
- Stage 4/5 cohort를 열기 전에 다음을 사전등록·동결한다: 제출 후보 집합과 **선택 규칙**, 평가 시점·기간, 평가 목적, 비용·통계량·기준, primary endpoint와 검정 수, 보정·alpha allocation, release 시점·필드·보고 규칙, 중간 평가 여부와 순차 절차.
- 같은 cohort에서 일부 결과를 본 뒤 후보를 추가·교체·재시도하거나 정책을 바꾸지 않는다. 바꾸면 새 cohort다.
- 동결 cohort 안의 사전 정의 선택은 가능하나 selection-adjusted 판단을 기록하며, winner의 평가 성과를 편향 없는 기대수익으로 보고하지 않는다.
- 중간 결과를 보고 조기 중단·확대하면 사전등록한 순차 절차를 따르거나 증거 한계를 명시한다. 운영상 kill rule은 자본 보전 목적이며 통계적 성공·실패 판정과 다르다.
- family 안 Holm만으로 여러 family·연구자·모델·variant·선택이 통제되지 않는다. 잠근 confirmatory family와 cohort 전체의 primary endpoint·검정 수·보정은 정책에서 정한다. Dev p값은 descriptive이고, 같은 시장·기간의 복제는 독립 시장 표본이 아니며, full-pipeline replay도 보장이 아니다.
- 네트워크 단위: peer import로 같은 결과·가설이 들어오면 family·exposure를 연결한다(04 §3). 독립 cohort가 부족하면 추가 확인을 보류하거나 증거 등급을 낮춘다.
- 운영 원칙: 전수 검정을 강제하지 않는다. 저비용 Dev filter → 소수 동결 후보 → 미래 평가.
````

#### III.B.53 [03] (UD-01)
````text
`execution_status: VALID | INVALID | BLOCKED`; `evidence_status: SUPPORTED_IN_SCOPE | INCONCLUSIVE | REFUTED_IN_SCOPE`; `decision: ADVANCE | REVISE | DEFER | REJECT | SIGNAL_POOL | DORMANT_UNLOVED`; failure_tags 복수(DATA/CLOCK/LEAKAGE/COST/EXECUTION/STAT_NULL/FRAGILITY/UNDERPOWERED 등). 결과 예: ECONOMIC_FAIL=VALID+scope 기록+REJECT/COST; 검정력 부족=INCONCLUSIVE+DEFER; historical pass=단계 상태, evidence scope 별도. 부진과 오류 구분. V4.1 세 필드 구조 호환 adapter 필요.
````

#### III.B.54 [03] (UD-03, UD-01)
````text
### 6.2 [V4.3] Lifecycle 상태와 판정 매핑 (D-11, 정본)
Lifecycle state는 후보가 "어디에 있는가", decision은 "판정이 무엇인가"다. 두 enum을 섞지 않는다.

| 상황 | execution_status | evidence_status | decision | 다음 lifecycle state |
|---|---|---|---|---|
| Stage 0–2 통과 | VALID | SUPPORTED_IN_SCOPE | ADVANCE | 다음 Stage RUNNING |
| Stage 3 통과 | VALID | SUPPORTED_IN_SCOPE | ADVANCE | FREEZE_PENDING(인간 승인) → FROZEN |
| 수정 후 재시험(같은 Card 새 version) | VALID | INCONCLUSIVE | REVISE | REFINED → REGISTERED |
| 순경제성 primary가 적정 검정력에서 사전등록 기준 미달(ECONOMIC_FAIL) | VALID | REFUTED_IN_SCOPE | REJECT(+tags) | REJECTED |
| 검정력 부족 | VALID | INCONCLUSIVE | DEFER | DEFERRED(UNDERPOWERED), PILOT_ELIGIBLE 표시 가능 |
| 신호 양호·비용 후 실패 | VALID | REFUTED_IN_SCOPE(순경제성) | SIGNAL_POOL | SIGNAL_POOL |
| 스타일 스프레드 확대·대중 이탈 | VALID | INCONCLUSIVE 또는 SUPPORTED_IN_SCOPE | DORMANT_UNLOVED | DORMANT_UNLOVED |
| 코드·데이터 결함 | INVALID | — | — | INVALID(재실행은 새 attempt) |
| OOM/timeout 등 | INVALID(TECHNICAL_FAILURE) | — | — | 같은 spec 새 attempt |
| 데이터·capability·정책·실행 불가 | BLOCKED | — | DEFER | BLOCKED_DATA / BLOCKED_CAPABILITY / BLOCKED_POLICY / BLOCKED_EXECUTION |
| Triage 정확 중복·비용 불명 | — | — | — | EXACT_DUPLICATE(저장 결과 재사용) / DEFERRED(COST_UNKNOWN); 객관적 비용 하한 위반은 BLOCKED_EXECUTION |
| Lesson에서 새 가설 | — | — | — | 새 Card PROPOSED(DERIVED 행위, parent 기록) |

- 동결 이후: FROZEN → HISTORICAL_GATE(Stage 4) → SHADOW 및/또는 LIVE_PILOT(Stage 5 증거 수집) → EXPORT_ELIGIBLE → EXPORTED. 05 §4는 이 표를 따른다.
- evidence_status는 **사전등록 primary estimand** 기준이다. 순경제성을 primary로 둔 후보가 적정 검정력에서 비용 후 기준 미달이면 REFUTED_IN_SCOPE이며 INCONCLUSIVE가 아니다(07 §3 예시 정정).

### 6.3 [V4.3] Evidence Ladder와 LIVE_PILOT (P15)
| 단계 | 증거 | 연구 OS 상태 | 필요 승인 |
|---|---|---|---|
| E0 | Dev(노출 데이터, 적응적) | Stage 0–3 | Campaign Envelope |
| E1 | Locked historical(Stage 4; HISTORICAL_PASS ≠ 순수 OOS) | HISTORICAL_GATE | 동결 승인 |
| E2 | Shadow/paper + parity | SHADOW | Shadow 승인 |
| E3 | 소자본 실거래 파일럿(외부 시스템) | LIVE_PILOT | 자본 cap·kill rule 승인 + 외부 시스템 승인 |
| E4 | 확대 | 외부 시스템 | 외부 |

- **LIVE_PILOT Export 최소 요건**: (a) Stage 3 통과(비관 비용); (b) Stage 4 HISTORICAL_PASS 또는 `PILOT_ELIGIBLE`(Stage 3 통과 + Stage 4 UNDERPOWERED + 보조예측 통과); (c) parity 최소 세트(batch vs streaming, warmup/restart; 05 §5); (d) 사전 kill rule: 최대 허용 손실 Y, 최대 DD, 검토 주기(Finding Alphas Ch.3: 활동 전에 최대 허용 손실을 정하고 초과 시 절단); (e) 인간이 정한 자본 cap; (f) 외부 시스템 인터페이스 확인(05 §6); **[V4.3.1]** (g) Strategy Risk Fingerprint(§6.5); (h) ExportRiskContract(05 §6)를 외부 시스템이 수용하고 test/ack를 반환함. (b)의 PILOT_ELIGIBLE은 보조예측 실제 통과가 필요하며 미검증 상태로 대체할 수 없다.
- 파일럿 실적은 Zone B의 prospective cohort로 집계한다. 실적을 본 뒤 전략을 바꾸면 새 후보·새 cohort다(04 §4).
- LIVE_PILOT은 실거래 승인이 아니다. 주문·자본 집행 승인은 외부 시스템 책임이다(P8).
- `LIVE_CANDIDATE`(확대 후보) Export는 E2 Shadow 또는 E3 LIVE_PILOT 실적이 사전등록 Stage 5 기준(관측 기간·사건 수·위험 기준)을 충족한 뒤에만 쓴다.
- **[V4.3.1]** LIVE_PILOT은 수익성 입증이 아니라 제한적 증거 수집이다. Shadow 통과는 실제 fill·슬리피지·마진 성과를 보장하지 않는다. kill rule은 자본 보전 장치이며 통계 판정이 아니다. 여러 pilot의 합산 자본·위험·손실 cap은 외부 시스템이 관리하고, 손실 난 pilot을 새 후보로 교체해 합산 cap을 우회하지 않는다.
````

#### III.B.55 [03] (UD-03)
````text
- 채택된 overlay는 Strategy Export의 policy 일부로 전달한다.
````

#### III.B.56 [03] (UD-03)
````text
### 6.5 [V4.3.1] Strategy Risk Fingerprint (P19, V03; 첫 Export 전 필수)
````

#### III.B.57 [03] (UD-03)
````text
### 6.6 [V4.3.1] Export 이후: Decay·비용 drift·중단의 경계 (P19, V04)
````

#### III.B.58 [03] (UD-04)
````text
## 7. WQ Commercial Judge (별도 상태 머신)
`GENERATED → SYNTAX_VALID → SIMULATED → CHECKS_PASS → SUBMITTABLE → APPROVED_SUBMISSION → SUBMITTED → REWARD_RECORDED`. 실패/요청 오류/쿼터/보류/중복은 명시 상태와 이유로 저장. Check snapshot: official account/region/universe/delay/alpha type/settings, Sharpe, Return, Fitness, Drawdown, Turnover, Weight/Sub-universe/Correlation 및 기타 실제 필수 check, check timestamp/version, response IDs. 필수 조건은 공식 계정별 결과를 정본; 누락/오류/미확인 상태는 pass 아님. 수치 경계 하드코드하지 않고 정책 version/플랫폼 응답 기록. 상관 test와 제출 상태는 계정별로 분리, 공유 알파가 모든 계정에서 제출 가능하다고 가정하지 않는다.

목적은 $E[\Delta compensation]-C_{AI}-C_{compute}$; 실제 수령 보상 전 proxy: metric pass/eligible yield, nonduplicate families, cost per eligible/approved/submitted, simulation failures, correlation fail, reward per dollar. 공식 정책이 기준, 실제 제출 승인 및 계정 권한 준수. HAC/Time Under Water/Prospective/Own Calmar gate는 기본 생략. 개발용 성과 개선·강건성 분석은 보상/적격성 증분 가치가 있을 때만. WQ 자체 결과를 Own evidence로 이전하지 않는다.

**[V4.3.1]** WQ 생성·탐색 절차는 `06 §8`이 정본이다(기존 GenomicWQB 재사용, D-16·D-18). WQ 상태에 CHECKS_PENDING·CHECKS_UNVERIFIED·REJECTED_AT_SUBMIT·CORR_BLOCKED를 둔다(06 §8.2). **PENDING은 PASS가 아니다.** 자동 제출 기본 OFF와 계정별 batch approval을 유지하고, 제출 후 공식 상태를 재조회해 기록한다. WQ는 commercial 목적상 플랫폼의 허용 피드백에 적응하는 탐색을 허용하지만 이는 Own의 시장 근거·순수 OOS가 아니며, eligibility proxy는 실제 보상을 보장하지 않는다(V06). 실수령 보상과 기존 GenomicWQB baseline 대비 비용을 계측한다(06 §8.5). 공식 검사·계정별 승인 외의 우회를 하지 않는다.
````

#### III.B.59 [04] (D03 04 §2)
````text
(2) Research Map 셀 상태는 결정론 규칙으로만 갱신하고
````

#### III.B.60 [04] (D03 04 §2, UD-01)
````text
(4) CLOSED_IN_SCOPE는 만료·reopen 조건을 가지며 캠페인당 1회 Reopen Audit로 잘못 닫힌 셀을 감사한다.
````

#### III.B.61 [04] (UD-02)
````text
팀 전체 평가 family 및 cohort release 회계 필요.
````

#### III.B.62 [04] (UD-03)
````text
연구 목적 Shadow가 실제 주문을 대신하지 않음.
````

#### III.B.63 [05] (UD-03)
````text
Strategy Risk Fingerprint(03 §6.5)·ExportRiskContract(05 §6)·StrategyExport는 첫 Export 전에,
````

#### III.B.64 [05] (UD-03, UD-01, UD-04)
````text
Own [V4.3, 03 §6.2가 정본]: PROPOSED→TRIAGED→REGISTERED/LOCKED→IMPLEMENTED→RUNNING→DIAGNOSED→{다음 Stage RUNNING | REFINED | REJECTED | DEFERRED | SIGNAL_POOL | DORMANT_UNLOVED | INVALID | BLOCKED_* | FREEZE_PENDING}→FROZEN→HISTORICAL_GATE→{SHADOW | LIVE_PILOT}→EXPORT_ELIGIBLE→EXPORTED. Triage 종료 상태로 EXACT_DUPLICATE·DEFERRED(COST_UNKNOWN)·BLOCKED_EXECUTION을 둔다. [V4.3.1] LIVE_PILOT 전이는 외부 ExportRiskContract ack가 필요하다(03 §6.3). OBSERVE-EXPLORE의 EDA sub-loop(09 §3.1b)와 job 결과 상태(11 §2.1)는 Card lifecycle과 별개다. WQ lifecycle은 03 §7·06 §8.2. DERIVED는 상태가 아니라 parent를 가진 새 Card를 만드는 행위다(V4.2의 `REJECT/DEFER/DERIVED/REFINED/FROZEN` 혼합 표기를 대체). Shadow는 조건 충족 시 Stage4와 병행/직행 가능하나 사전 승인 및 필수 평가 생략 금지. TECHNICAL_FAILURE는 제한 retry(same spec, new attempt), ECONOMIC_FAIL과 구별. Derived/refined는 새로운 version/spec, parent/exposure 상속. 인간 승격은 01/03 준수. WQ는 03 별도 machine, auto submit default OFF.
````

#### III.B.65 [05] (UD-03)
````text
## 6. Strategy Export 최소 계약
````

#### III.B.66 [05] (D01, UD-01~04)
````text
**[V4.3.1] 최소 구현 순서(V4.3 Sprint 계획을 대체, 원문은 `history/v4_3/` 및 `10_changelog_v4_3_1.md` Part II §B).** WQ 경로와 Own 경로는 독립 준비도를 가지며 먼저 준비된 경로부터 가동한다(D-01). 기간은 1인·주 20–25시간·코딩 AI 사용 가정의 범위 추정(미실측).
````

#### III.B.67 [05] (UD-04)
````text
WQ 계정별 check/submit approval;
````

#### III.B.68 [05] (UD-03)
````text
reproducible Strategy Export and no order key.
````

#### III.B.69 [05] (UD-03)
````text
03 §6.5·§6.6 fixture; 05 §6 ExportRiskContract fixture;
````

#### III.B.70 [05] (UD-04)
````text
06 §8(템플릿 재사용·cache·실패 복구·계정 격리, 승인 없는 submit 불가, 공식 검사 누락·실패·PENDING·fallback 결과는 적격으로 기록되지 않음)
````

#### III.B.71 [06] (P1-02)
````text
각 Card는 `route`(R01~R06/RANDOM)와
````

#### III.B.72 [06] (UD-01)
````text
**Sprint 1** (Near-miss 발생 즉시, 09 슬롯) |
````

#### III.B.73 [06] (P1-02)
````text
RANDOM(미탐색 셀) 슬롯을 추가했다.*
````

#### III.B.74 [06] (UD-01)
````text
전략은 영구 폐기(`RETIRED_STRUCTURAL`) 대신 **`DORMANT_UNLOVED`**로 보존하여 스프레드·크라우딩 완화 시 재활성화 후보로 관리한다.
````

#### III.B.75 [06] (UD-01)
````text
표본 부족 시 `UNDERPOWERED`)
````

#### III.B.76 [06] (P1-01)
````text
Dynamic knowledge retrieval는 04 정책 준수.
````

#### III.B.77 [06] (T06, P1-04)
````text
은 **full-pipeline synthetic replay**(09 §3.5b)로 구현한다.
````

#### III.B.78 [06] (UD-04)
````text
| 자동 Submit | **D-16**: 첫 실행 전 비활성 또는 계정별 batch approval gate 뒤로. README 기본 동작은 그대로 돌리지 않는다 |
````

#### III.B.79 [06] (UD-04)
````text
| **신규** batch approval | 계정별 SUBMITTABLE 목록 → 인간 일괄 승인 |
````

#### III.B.80 [06] (UD-04)
````text
### 8.2 상태 매핑 (03 §7과 정합)
`GENERATED → SYNTAX_VALID(lint) → SIMULATED → {CHECKS_PASS | CHECKS_PENDING | CHECKS_FAIL | CHECKS_ERROR | CHECKS_UNVERIFIED} → SUBMITTABLE → APPROVED_SUBMISSION → {SUBMITTED | REJECTED_AT_SUBMIT} → REWARD_RECORDED`.
- SUBMITTABLE: 공식 결과에서 필수 PASS 충족, FAIL·ERROR 0, UNVERIFIED 아님. PENDING 항목(예: 제출 시점에 검사되는 self-correlation)은 "플랫폼이 제출 시 판정"으로 표시하며 PASS로 계수하지 않는다. 인간은 이를 알고 제출 시도를 승인할 수 있다.
- 제출 후 공식 상태를 재조회해 SUBMITTED 또는 REJECTED_AT_SUBMIT로 기록한다. 상관 사유 실패는 `CORR_BLOCKED` 태그와 상관 대상 ID를 남긴다.
- 수치 경계(예: README에 적힌 self-correlation 0.7)는 하드코드하지 않고 계정별 플랫폼 응답과 정책 snapshot을 따른다.
````

#### III.B.81 [06] (UD-04)
````text
가능하면 제출 승인 전에 비교하거나 시점 block으로 나눈다.
````

#### III.B.82 [06] (UD-04)
````text
### 8.6 batch 규칙·적응 위험·예산
````

#### III.B.83 [06] (UD-04)
````text
채택은 플랫폼 공식 check와 계정별 승인으로만 한다.
````

#### III.B.84 [06] (UD-04)
````text
공식 검사·계정별 승인 외 우회 금지.
````

#### III.B.85 [07] (T06)
````text
생성·선별 절차의 품질은 full-pipeline synthetic replay로 점검한다(P14, 09 §3.5b).
````

#### III.B.86 [07] (D03, P1-02)
````text
사전등록 상한 초과 시 다음 캠페인의 RANDOM·R05 슬롯을 늘린다.
````

#### III.B.87 [07] (D03 07)
````text
policy_version: v4.3
````

#### III.B.88 [07] (UD-01, D03 07)
````text
evidence_status: REFUTED_IN_SCOPE   # [V4.3] 순경제성 primary 기준 미달(03 §6.2). V4.2 예시의 INCONCLUSIVE를 정정
  decision: REJECT
  failure_tags: [COST]
````

#### III.B.89 [07] (UD-02)
````text
Network-level trial/exposure ledger 및 shared sealed cohort budget은 04.
````

#### III.B.90 [08] (D03 08 §1)
````text
**[V4.3.1]** 패키지는 `README.md`, canonical 00·00A·01~11, `A_appendix_archive_v4_1_reference_v4_3_1.md`, `10_changelog_v4_3_1.md`, `V4.3.1_Freeze_Report.md`, 통합본, archive 8개 원문(`archive_v4_1/`), 이전 정본 사본(`history/v4_3/`)으로 구성한다. V4.3에서 미수령이던 archive_v4_1은 V4.3.1에서 수령해 Appendix A로 이관했다. `Alpha_Research_Guideline.md`와 VibeQuant 게시글 원문은 V4.3.1 검토자도 받지 못했다.
````

#### III.B.91 [08] (UD-03)
````text
| 외부 Trading System의 Strategy Export interface | read-only 명세/API schema, instrument IDs/capabilities/cost/state requirements, 예제 package 및 paper/parity test. 실거래 key 불필요 |
````

#### III.B.92 [08] (UD-03)
````text
| [V4.3] LIVE_PILOT 자본 cap·kill rule 승인 경로 | LIVE_PILOT 활성 조건(03 §6.3) |
````

#### III.B.93 [08] (UD-04)
````text
| [V4.3.1] GenomicWQB checkout pin·README 대비 기능·no-submit 확인(D-16) | WQ 경로 활성 조건(05 §7 W0) |
````

#### III.B.94 [08] (UD-03)
````text
| [V4.3.1] 외부 시스템의 ExportRiskContract 수용·ack | LIVE_PILOT 활성 조건(05 §6) |
````

#### III.B.95 [08] (E1)
````text
2. P1~P20 및 R-01~R-26 재논쟁 금지.
````

#### III.B.96 [08] (D01)
````text
4. EVRL(05 §7 Sprint 1)로 가장 저비용인 Own 캠페인(09 Research Cycle)과 WQ 탐색(06 §8)을 완주.
````

#### III.B.97 [08] (UD-03, UD-04)
````text
6. 동결·평가·export/제출 승인 전제 준수.
````

#### III.B.98 [09] (UD-01)
````text
`PILOT_ELIGIBLE`(03 §6.3)은 실제 보조예측 통과를 요구하며 미검증 상태로 대체할 수 없다.
````

#### III.B.99 [11] (E1)
````text
프롬프트 성능·비용은 미실측이다.
````

#### III.B.100 [11] (UD-01)
````text
### 5.7 NEAR_MISS_DERIVATION / Researcher
````

#### III.B.101 [11] (UD-01, P1-03)
````text
Dev Lesson에 정의된 실패 범위와 최초 가설을 먼저 확인하라.
````

#### III.B.102 [11] (UD-01)
````text
| Feedback Explorer | `NEAR_MISS_DERIVATION`,
````

#### III.B.103 [11] (P1-01, P1-02)
````text
1. Researcher INSIGHT_DISCOVERY → 질문 제안
````

#### III.B.104 [11] (D03 11 §7)
````text
기존 흐름 대비 증분은 06 §8.3의 순차 비교로만 판단한다.
````

#### III.B.105 [11] (UD-04)
````text
자동 제출 권한은 기존 V4.3 명시 승인 규칙 우선.
````

#### III.B.106 [05] (D01: V4.3.1 구현 순서 표 제거(05 §7.1–7.4로 대체))
````text
| 단계 | 내용 | 선행 | 기간(추정) | 다음 단계 조건 |
|---|---|---|---|---|
| (i) 공통 Day-1 | 예산 입력·reservation 원장(01 §2), Zone A/B/C OS 사용자·권한, append-only ledger, prospective 수집 시작(가능 시장, Zone B), Appendix A 해시 확인 | 사용자 예산·계정 | 3–7일 | 권한 거부 테스트 통과 |
| (W0) WQ 준비 | GenomicWQB checkout pin·기존 테스트, README 대비 기능 확인, **no-submit 확인 또는 batch approval gate 패치(D-16)**, 계정별 checks·quota·정책 snapshot, check 상태 파싱·fallback 표시 확인, read-only smoke | (i) | 3–7일 | 승인 없는 submit 불가 확인 |
| (W1) WQ 신규 능력 | adapter(lineage·비용·보상 원장 미러링), WQ_TEMPLATE·WQ_FAILURE_DIAGNOSIS skill, 계정별 batch approval, baseline 흐름 기록 | W0 | 1–2주 | baseline 기록 → 승인 제출 가동 가능 |
| (W2) WQ 비교 | Treatment 1·2 순차 비교(06 §8.5) | W1 | 진행형 | — |
| (O0) Own 준비 | Legacy checkout·테스트 baseline, 데이터 inventory manifest(Crypto, KR 병행), 비용 Factsheet(비관치), aarch64 스모크 | (i) | 1–2주 | 캠페인 mandate 승인 |
| (O1) EVRL | Controller, 4 Role 템플릿·Prompt/Context Compiler 최소형(11 §11), EDA sub-loop, Card validator, 등록, 기존 runner adapter, Stage 0–3 + MVS, same-spec 진단, Dev verdict·lesson·Map 최소형, Sandbox Tier A, budget reservation | O0 | 3–5주 | Own ≥2 Cycle 완주(알파 성공 불요) |
| (iii) 보호 평가 | Zone B Stage 4 runner, cohort 사전등록·release 기록(03 §5.1, 04 §4). **첫 동결 후보가 생기기 전 완료** | O1 진행 중 | 1–2주 | cohort 정책 테스트 통과 |
| (v) 첫 Export 전 | Strategy Risk Fingerprint(03 §6.5), ExportRiskContract·외부 ack(05 §6), SHADOW_ONLY → LIVE_PILOT | 외부 인터페이스 확인 | 1–2주 | 외부 ack |
| (iv) 선택 | 수동 협업(개인 Git export·paired comparison, 07 §2), 이종 모델 생성·감사, Drive(필요 시) | 권리·ACL 합의 | 필요 시 | — |
| (vi) 측정 후 | prompt·skill·GA·배분 증분 비교, full-pipeline replay(정책 변경 시), Korea 활성, 순차 meta-research | 실제 연구 기록 | 진행형 | — |

- 첫 연구의 선행조건이 아닌 것: 협업 자동화·matcher, model adapter 세트, Drive, Zone B 전체 자동화(첫 후보 전 최소형만), Portfolio·Barra·OMS·실시간 risk·중앙 netting·학습형 router·대규모 학습.
- 첫날 필요한 것: 미래 데이터 수집·격리, WQ no-submit·권한 통제.
- 유망 후보가 일찍 나오면 동결·검증을 지연하지 않는다. 이때 (iii)·(v)의 최소형이 없으면 그 후보는 FREEZE_PENDING 또는 SHADOW_ONLY에 머문다.
````

#### III.B.107 [06] (UD-04 용어 통일)
````text
`CHECKS_UNVERIFIED`로 기록하고 적격 판정에 쓰지 않는다
````

#### III.B.108 [06] (UD-04)
````text
| ERROR·UNVERIFIED | 기술 문제로 분리, 재조회 후 판단.
````

#### III.B.109 [11] (UD-01, P1-02)
````text
contradiction·near-miss 슬롯
````

#### III.B.110 [11] (UD-01)
````text
map, near-miss, budget.
````

#### III.B.111 [11] (UD-01)
````text
peer score/strategy ranking, near-miss 결과
````


---

## Part II. V4.3 → V4.3.1

### A. 파일 단위 변경
| 파일 | 변경 | 근거 |
|---|---|---|
| 모든 정본 | 파일명 `_v4_3` → `_v4_3_1`, 상호 참조 갱신 | F12 |
| 09 | 전면 개정: 증거 층위(§0), Fixed/Exploratory Observation(§3.1–3.1b), Card status·provenance(§3.2), 슬롯 조정 입력 변경·모델 다양성(§3.3), Triage 유형별 비용 진단·EXACT_DUPLICATE(§3.4), same-spec 재정의(§3.5), full-pipeline replay 신설(§3.5b), root refinement cap(§3.6), scope 단위 판정·라벨(§4.2), market/procedural 분리(§4.5), 테이블군·검수 갱신. V4.3 원본은 `history/v4_3/09_...` | F01–F04, F07, F08, H03–H05 |
| 11 (신규) | 재감사 브리프 부록 B의 Role-Specific Prompt & Research Harness 제안 전문을 정본으로 이관하고 수정(§C) | H01–H06, V05 |
| Appendix A (신규) | V4.1 archive 위임 항목 원문 발췌 + 해시 + 효력 판정표 | F11 |
| README.md (신규) | 패키지 진입점(읽는 순서, 파일 목록) | F12 |
| V4.3.1_Freeze_Report.md (신규) | 결정 근거표, 구현 순서·검수, 잔여 위험, 동결 판정 | 브리프 §0 산출물 |
| archive_v4_1/ | V4.1 원본 8개 바이트 그대로 동봉 | F11 |

### A2. 문서 내 변경 목록 (00~08)
| # | 문서 | 유형 | 내용(앞부분) | 근거 |
|---|---|---|---|---|
| 1 | 00 | REPLACE | - 버전: **V4.3.1 Final Freeze** / 2026-12-15 / 구현 착수용 기준 명세(V4.3 후속 재감사 F01~F12·H01~H06·V01~V06 반영, 구현·수익성 미검증).… | F12 |
| 2 | 00 | REPLACE | - 읽는 순서: 본 문서 → `00A_decision_log_v4_3_1.md` → `09_research_cycle_and_learning_loop_v4_3_1.md`(실행 루프) → `11_pr… | F12, H01 |
| 3 | 00 | REPLACE | **현재 실행 정책은 canonical V4.3.1이 정본**이다. 충돌 시 V4.3.1 본문 > Appendix A §A.2 판정 > archive 원문·V4.2·V4.3 이전 본문 순으로 따른다… | F11, F12 |
| 4 | 00 | ADD | → V4.3.1: 증거 층위 구분(고정 전략 진단·full-pipeline replay·prospective), Exploratory EDA sub-loop, scope 단위 Map 판정, 유형별 … | F12 |
| 5 | 00 | REPLACE | **[V4.3.1] 우선순위.** P0 = (i) 공통 Day-1 통제(예산 예약, Zone 권한, append-only ledger, prospective 수집, WQ no-submit) + 준비… | F12, §4 우선순위 |
| 6 | 00 | REPLACE | **[V4.3.1]** V4.3.1은 V4.3에 대한 후속 재감사(F01~F12), Role·Prompt Harness 제안(H01~H06), VibeQuant 실패 방어 제안(V01~V06)을 독… | F11 |
| 7 | 00A | REPLACE | # 00-A. Decision Log & Fixed Premises — V4.3.1 Final Freeze (V4.2 기반, §6 V4.3 결정, §7 V4.3.1 결정) | F12 |
| 8 | 00A | REPLACE | - canonical 문서 00~11, Appendix A, 10 changelog 및 archive 보존 방식. V4.1·V4.2·V4.3과 충돌할 때 V4.3.1 규칙 우선. | F12 |
| 9 | 00A | REPLACE | ### 6.2 추가 설계 원칙 (V4.3) — 사용자 확정 전제(P1~P12)가 아니라 정본 설계 규칙이며 §5 변경관리 대상. P14·P16은 §7.2에서 범위 정정 | F12: 원칙 지위 명확화 |
| 10 | 00A | REPLACE | / P14 / **[V4.3.1 정정] 증거 층위 구분**: same-spec placebo는 저비용 고정 전략 진단이며 FDR 추정량·생성기 유효성 근거가 아니다. 생성·관측·선별·튜닝 절차의 오… | F01 |
| 11 | 00A | REPLACE | / P16 / **[V4.3.1 정정] Mechanism Fingerprint와 증거 status**: 구체적 메커니즘을 주장하는 Card는 판별 가능한 보조예측과 경쟁설명 ≥2를 가진다. 보조예측… | F07 |
| 12 | 00A | REPLACE | / D-01 / [V4.3.1 정정] WQ-first는 비용·보상 가설인 기본값이며 사용자 확정 순서·수익 보장이 아니다. 준비된 경로부터 가동, 다른 경로 완료를 기다리지 않는다. WQ는 기존 G… | F12, F05 |
| 13 | 00A | REPLACE | / D-06 / 주 모델 1 + 반복 샘플링은 **비용 기본값**이며 다른 모델 사용 금지가 아니다([V4.3.1] F08). 2nd provider는 최소한 Stage≥3 후보 감사에 쓰고, 이용… | F08 |
| 14 | 00A | REPLACE | / D-08 / [V4.3.1 정정] Drive는 실제 공유 필요가 생길 때 mount+cache benchmark 후 구성(Sprint 번호에 묶지 않음). 5TB 전체 복제 금지. 그 전에는 로… | F08 |
| 15 | 00A | REPLACE | / D-12 / **[V4.3.1] D-17로 대체**(예산 종류별 예약·throttle). 원 문구: "Budget throttle 80%(신규 생성 중단)/95%(read-only+보고)" / … | F10 |
| 16 | 00A | REPLACE | - (V4.3.1 철회: same-spec placebo는 진단으로 재정의) full-pipeline synthetic replay의 DGP가 실제 생성·선별 절차의 오발견 경향을 의미 있게 드러낸… | F01 |
| 17 | 00A | REPLACE | - (V4.3.1 수정) 기존 GenomicWQB 흐름에 knowledge-driven seeding, 이후 실패·peer 학습을 더하면 eligible/sim·eligible/$·신규 family… | F06 |
| 18 | 00A | ADD | ## 7. V4.3.1 결정 (V4.3 후속 재감사·Harness·VibeQuant 방어 제안의 독립 평가) 근거표 전체(상태·위치·근거·비용·검수·운영 의존)는 `V4.3.1_Freeze_Repo… | append |
| 19 | 01 | REPLACE | **[V4.3.1] 예산 예약과 종류별 throttle(D-17, F10).** 각 job은 실행 전 예산 종류별 상한(토큰은 max_output_tokens×호출 상한, compute는 시간·RS… | F10 |
| 20 | 01 | REPLACE | - **[V4.3.1] 증거 층위(P14).** 고정 전략 진단(same-spec placebo), full-pipeline synthetic replay, prospective 시장 증거의 역할을… | F01 |
| 21 | 01 | ADD | **[V4.3.1] Role·Task 권한과 성공 기준(P17, P20).** 4개 논리 Role의 입력·출력·호출 시점·도구 allowlist·권한·실패 처리·승인 경계는 11 §4.0이 정본이다… | H01, V05 |
| 22 | 01 | ADD | **[V4.3.1]** LIVE_PILOT·LIVE_CANDIDATE Export는 외부 시스템이 ExportRiskContract를 수용·ack한 뒤에만 승인한다(05 §6). 여러 pilot의 … | V04, V01 |
| 23 | 02 | REPLACE | **[V4.3.1 수정] Crypto 수익 경로 기본값.** 무조건부 Cost-to-Move(09 §3.1 P8)는 soft 진단이며, 조건부 이벤트·횡단면·carry·차익 후보는 09 §3.4의 … | F04 |
| 24 | 02 | REPLACE | 1분봉은 신호 관측·청산 시점 정밀화에 쓰고, sub-hour taker 방향성은 조건부 비용 진단에 근거가 있을 때 우선순위를 받는다(금지 아님). 비관 비용 Stage 3 primary 판정은 … | F04 |
| 25 | 03 | REPLACE | **[V4.3.1]** 유형별 비용 타당성 진단(soft, provenance 포함) 기록(09 §3.4). 객관적 비용 하한 위반만 hard. 검정력 부족 후보의 `PILOT_ELIGIBLE` 표… | F04, F07 |
| 26 | 03 | REPLACE | **[V4.3.1]** 보조예측은 status(TESTABLE 등)에 따라 판정하고 경제 효과와 메커니즘 증거를 분리. same-spec 진단은 적용 가능 시 기록(09 §3.5, 판정 근거 아님)… | F01, F07 |
| 27 | 03 | REPLACE | / MVS / Same-spec 고정 전략 진단(09 §3.5; 적용 불가 시 NOT_APPLICABLE, 판정 근거 아님) / 1 / 서술적 경고 / 낮음 / | F01 |
| 28 | 03 | REPLACE | / MVS / 보조예측 status 기록, TESTABLE이면 판정(09 §3.2) / 1 / 메커니즘 증거 / 낮음–중 / | F07 |
| 29 | 03 | ADD | / Trigger / [V4.3.1] 생성·선별·튜닝 정책을 캠페인 기본값으로 채택하거나 개선을 주장 → 소형 full-pipeline synthetic replay(09 §3.5b) / 정책 단위… | F01 |
| 30 | 03 | REPLACE | - 다중검정의 1차 통제는 policy·network 단위 cohort 사전등록과 Evidence budget이다(§5.1). same-spec 진단 통과율 차이는 통제 수단이 아니다(R-24). … | F01, V02 |
| 31 | 03 | ADD | ### 5.1 [V4.3.1] Cohort·Evidence 예산의 policy/network 단위 관리 (P18, V02) - Stage 4/5 cohort를 열기 전에 다음을 사전등록·동결한다: … | V02 |
| 32 | 03 | REPLACE | / Triage 정확 중복·비용 불명 / — / — / — / EXACT_DUPLICATE(저장 결과 재사용) / DEFERRED(COST_UNKNOWN); 객관적 비용 하한 위반은 BLOCKED_… | F03, F04 |
| 33 | 03 | REPLACE | (f) 외부 시스템 인터페이스 확인(05 §6); **[V4.3.1]** (g) Strategy Risk Fingerprint(§6.5); (h) ExportRiskContract(05 §6)를 외… | V03, V04, F07 |
| 34 | 03 | ADD | - **[V4.3.1]** LIVE_PILOT은 수익성 입증이 아니라 제한적 증거 수집이다. Shadow 통과는 실제 fill·슬리피지·마진 성과를 보장하지 않는다. kill rule은 자본 보전 … | V04 |
| 35 | 03 | ADD | ### 6.5 [V4.3.1] Strategy Risk Fingerprint (P19, V03; 첫 Export 전 필수) - 목적: 표현식 다양성·변형 수·평균 상관으로는 공통 경제 위험의 집중을… | V03, V04 |
| 36 | 03 | REPLACE | **[V4.3.1]** WQ 생성·탐색 절차는 `06 §8`이 정본이다(기존 GenomicWQB 재사용, D-16·D-18). WQ 상태에 CHECKS_PENDING·CHECKS_UNVERIFIED… | F05, F06, F09, V06 |
| 37 | 04 | ADD | **[V4.3.1] 판정 단위·Context Compiler·학습 분리.** (1) 반증은 (hypothesis_version, 정확한 scope)에 귀속하며 Map 셀 라벨은 요약일 뿐 연구 금지… | F03, H04, H05 |
| 38 | 04 | ADD | **[V4.3.1] 시스템 단위 노출 상속(P18, V01).** 평가 정보 역류는 후보 단위가 아니라 **생성 시스템 단위**로 추적한다. 노출 상속 대상: candidate·hypothesis … | V01 |
| 39 | 04 | ADD | **[V4.3.1] Release와 인간 지시(V01, V02).** 최소 승인 release도 정보이며 수신자·시점·목적·필드·cohort·파생 경로를 기록한다. 인간이 평가 성과를 본 뒤 가설·… | V01, V02 |
| 40 | 04 | ADD | [V4.3.1] 추가(V01·V02·V05): 봉인 데이터뿐 아니라 PASS bit·성공 ID·실패 요약·ranking·routing 변경·peer import·prompt trace 경로로 주입한… | V01, V02, V05 |
| 41 | 05 | ADD | **[V4.3.1] GenomicWQB 현황(사용자 제공 README, 소스 미감사).** README는 typed genome, 연속 적합도(Sharpe·Fitness·Turnover·Return… | F05 |
| 42 | 05 | REPLACE | **[V4.3.1] EVRL 최소 생성 범위(D-03):** `core/{contracts,budget,model_gateway,prompt_compiler}.py`, `research/{cycle… | H02, F12 |
| 43 | 05 | REPLACE | **[V4.3.1] MVP 스키마(D-03):** ResearchMandate, HypothesisCard(09 §3.2), EDARequest(09 §3.1b), Run(=Experiment), … | F12, H02, V03, V04 |
| 44 | 05 | REPLACE | Triage 종료 상태로 EXACT_DUPLICATE·DEFERRED(COST_UNKNOWN)·BLOCKED_EXECUTION을 둔다. [V4.3.1] LIVE_PILOT 전이는 외부 ExportR… | F03, F04, F12, V04 |
| 45 | 05 | ADD | **[V4.3.1] ExportRiskContract(P19, V04).** LIVE_PILOT·LIVE_CANDIDATE 목적 Export는 다음 계약을 포함하고 외부 시스템이 수용(test/ac… | V04 |
| 46 | 05 | REPLACE | **[V4.3.1] 최소 구현 순서(V4.3 Sprint 계획을 대체, 원문은 `history/v4_3/` 및 `10_changelog_v4_3_1.md` Part II §B).** WQ 경로와 O… | F05, F12, §4 우선순위 |
| 47 | 05 | ADD | **[V4.3.1] 추가 검수:** 09 §6; 11 §10·§13; 03 §5.1(같은 cohort의 승인 없는 후보 추가·재시도·policy change 거부, 사전등록 후보만 평가, 노출된 결… | F12 |
| 48 | 06 | ADD | **[V4.3.1]** 관측은 Fixed Monitoring과 Exploratory Observation(09 §3.1b) 두 경로로 들어오며, 각 Task Skill의 실제 프롬프트는 11 §5–… | F02, H01 |
| 49 | 06 | REPLACE | - **[V4.3.1] Fixed Monitoring + Exploratory Observation:** 위 세 연산을 고정 패널로 주기 실행하는 결정론 루틴(09 §3.1)과, Researcher… | F02 |
| 50 | 06 | REPLACE | (2) [V4.3.1] 비용 타당성은 전략 유형별 soft 진단이다(09 §3.4). 무조건부 변동 대비 비용으로 이벤트·횡단면·carry·차익 후보를 제거하지 않으며, 객관적 비용 하한 위반만 h… | F04 |
| 51 | 06 | REPLACE | **[V4.3.1] 프로세스 수준 평가(P14 정정).** Finding Alphas Ch.15의 batch 원칙(자동 탐색 결과는 batch 단위로 판단하고, noise 입력으로 같은 파이프라인을… | F01 |
| 52 | 06 | REPLACE | ## 8. [V4.3.1] WQ Commercial Attack Engine — 기존 GenomicWQB 재사용 + 신규 연구 능력 목적: 계정별 제출 적격 알파를 AI·sim 비용 대비 효율적으로… | F05, F06, F09, V06 |
| 53 | 07 | ADD | **[V4.3.1] (F08)** 주 모델 1개 반복 샘플링은 비용 기본값이지 다른 모델 사용 금지가 아니다. 기존 구독·동료 자원으로 이종 모델의 독립 생성·검토를 할 수 있으며 모델 ID는 sa… | F08, H02 |
| 54 | 07 | ADD | **[V4.3.1] 조기 경량 협업(F08)과 노출(V01).** 참여자 사용권·ACL·공유 평가 정책(§6)이 합의되면 Sprint 0~1부터 개인별 Git export(JSON/Markdown)… | F08, V01 |
| 55 | 07 | REPLACE | **[V4.3.1] 활성 시점(D-08 수정).** 실제 공유 필요가 생길 때 구성하며 Sprint 번호에 묶지 않는다. 그 전에는 로컬 Parquet 사본과 manifest로 운영한다. 구성 시 … | F08 |
| 56 | 08 | REPLACE | **[V4.3.1]** 패키지는 `README.md`, canonical 00·00A·01~11, `A_appendix_archive_v4_1_reference_v4_3_1.md`, `10_chan… | F11 |
| 57 | 08 | REPLACE | / WQ typed AST/genome/GA/research/reward/API, 실제 checkout pin. [V4.3.1] 사용자 제공 README 수령(05 §1, 06 §8.0). 소스·모… | F05 |
| 58 | 08 | REPLACE | / GenomicWQB / [V4.3.1] 사용자 제공 README 확인(소스 미감사): GA·typed genome·정향 변이·novelty·Thompson·병렬 sim·cache·auto-res… | F05 |
| 59 | 08 | REPLACE | / [V4.3.1] archive 부록 A 이관 / 완료(Appendix A). 원 파일·발췌 SHA-256 대조로 확인 / / [V4.3.1] GenomicWQB checkout pin·READM… | F05, F11, V04, H02 |
| 60 | 08 | REPLACE | 1. README 및 canonical 읽기(00 → 00A → 09 → 11 → 01~08 → Appendix A → 10). V4.1 archive는 배경과 참조 카탈로그이며 Appendix A… | F12 |
| 61 | 08 | REPLACE | 2. P1~P20 및 R-01~R-26 재논쟁 금지. (P13~P20은 설계 규칙이며 00A §5 변경관리로만 바꾼다.) | F12 |
| 62 | 08 | REPLACE | # 08. 인계 자료 체크리스트 / Bootstrap / 참고 레포 (V4.3.1) | F12 |
| 63 | 04 | REPLACE | Fixed Monitoring·Exploratory Observation(09 §3.1–3.1b)의 최근 관측 창도 | F02 |
| 64 | 07 | REPLACE | 금융에서 검증기는 noisy한 Stage 0–3이므로 [V4.3.1] 생성·선별 절차의 품질은 full-pipeline synthetic replay로 점검한다(P14, 09 §3.5b). same… | F01 |
| 65 | 07 | REPLACE | Triage 링크·EXACT_DUPLICATE 재사용·RANDOM 슬롯·CROWDED 라벨에 쓴다(09 §4.2). 라벨은 연구 금지가 아니다(R-25). | F03 |
| 66 | 07 | REPLACE | 상위 mechanism family 비중, 유사 링크·EXACT_DUPLICATE 비율, | F03 |

### B. 대체된 V4.3 원문 보존
#### B.1 [00] (F12)
````text
- 버전: V4.3 / 2026-12-15 / 구현 착수용 기준 명세(V4.2에 대한 독립 Due Diligence 반영, 구현·수익성 미검증). V4.2 대비 모든 변경은 `10_changelog_v4_3.md`에 위치·근거와 함께 기록한다.
````

#### B.2 [00] (F12, H01)
````text
- 읽는 순서: 본 문서 → `00A_decision_log_v4_3.md` → `09_research_cycle_and_learning_loop_v4_3.md`(실행 루프 정본) → `01`~`07` → `08_external_materials_and_bootstrap_v4_3.md` → `10_changelog_v4_3.md`.
````

#### B.3 [00] (F11, F12)
````text
**현재 실행 정책은 canonical V4.3이 정본**이다. 충돌 시 V4.3 우선(V4.2 원문은 변경 대조용).
````

#### B.4 [00] (F12, §4 우선순위)
````text
**[V4.3] 우선순위 재정의.** P0 = EVRL: Research Cycle Controller(09), Observation Scan v0, Hypothesis Card, Stage 0–3 + MVS + 비관 비용, Same-spec Placebo, 최소 Research Map/Lesson, Sandbox Tier A, Budget throttle, WQ Attack Engine v0(06 §8)와 batch approval, Legacy 보호, Prospective 수집 시작. P1 = 학습 갱신 전체(Near-miss·SUSPECT 전파·Reopen Audit), Stage 4 Zone B 실행, Export(SHADOW_ONLY·LIVE_PILOT), Korea 활성, commit-reveal 협업 pilot, skill 제안. P2/Deferred = 2nd provider 비교 실험, semantic matcher, Drive mount, Wiki, Portfolio, TSFM. 수익 경로 순서의 구현 기본값은 **WQ-first**(가장 짧은 실현 경로)이며, Own은 Crypto의 비용 감당 가능한 horizon(≥1h·횡단면·carry)과 Korea 데이터 실사를 병행한다(00A D-01, D-02).
````

#### B.5 [00] (F11)
````text
**[V4.3]** V4.3은 V4.2에 대한 독립 검토(`V4.3_Due_Diligence_Review.md`)에서 채택한 결정만 반영했다. 검토 시 archive_v4_1·README·Alpha_Research_Guideline은 수령하지 못했으므로, V4.2가 archive에 위임한 정의(C0~C6 카탈로그, Finite Regime Bank 5종, synthetic null/alternative suite, 사고 대응표, legacy mapping)를 `부록 A`로 원문 그대로 이관하는 것을 운영 조건으로 둔다(08 §1, §5).
````

#### B.6 [00A] (F12)
````text
# 00-A. Decision Log & Fixed Premises — V4.3 (V4.2 기반, §6에 V4.3 결정)
````

#### B.7 [00A] (F12)
````text
- canonical 문서 00~09(+10 changelog) 및 archive 보존 방식. V4.1·V4.2와 충돌할 때 V4.3 규칙 우선.
````

#### B.8 [00A] (F12: 원칙 지위 명확화)
````text
### 6.2 추가 확정 원칙
````

#### B.9 [00A] (F01)
````text
| P14 | **Process-level evidence**: 생성기·경로·모델·skill·메모리·협업의 효과는 same-spec placebo 대비 gap과 yield/$로만 주장한다. 개별 후보 성과나 모델 간 합의는 근거가 아니다. | Finding Alphas Ch.15 batch·noise 입력 yield test; Large Language Monkeys(검증기 없으면 선택 방법 정체) |
````

#### B.10 [00A] (F07)
````text
| P16 | **Mechanism Fingerprint**: Own Hypothesis Card는 보조예측 ≥1, 경쟁설명 ≥2(비메커니즘 1개 포함)를 가진다. 보조예측은 기각 사유가 아니라 시험 대상이다. | 서사+우연 PnL(AI Slop) 통제, R-05와 양립 |
````

#### B.11 [00A] (F12, F05)
````text
| D-01 | 수익 경로 순서 WQ-first(Sprint 1에서 WQ Engine v0 우선 완성), Own 병행 | 05 §7 병렬 서술 |
````

#### B.12 [00A] (F08)
````text
| D-06 | 주 모델 1 + 반복 샘플링. 2nd provider는 Stage≥3 후보 감사 전용. model adapter는 실제 사용 시 생성 | 07 §1 3 provider adapter 선행 |
````

#### B.13 [00A] (F08)
````text
| D-08 | Drive·rclone은 협업 활성(Sprint 2+) 시. 단독 단계는 로컬 사본 + manifest | §4 Drive 항목의 적용 시점 |
````

#### B.14 [00A] (F10)
````text
| D-12 | Budget throttle 80%(신규 생성 중단)/95%(read-only+보고) | 01 §2 규칙 부재 |
````

#### B.15 [00A] (F01)
````text
- same-spec placebo gap이 유효 생성기와 노이즈 생성기를 구별한다.
````

#### B.16 [00A] (F06)
````text
- WQ에서 LLM 템플릿 arm이 random-grammar arm 대비 eligible yield/$ 우위를 가진다.
````

#### B.17 [01] (F10)
````text
**[V4.3] Budget throttle(D-12):** 어느 예산이든 캠페인 한도의 80%에 도달하면 신규 Card·신규 WQ 템플릿 생성을 멈추고 진행 중인 Stage 2–3 run과 기존 템플릿의 WQ sim만 완료한다. 95%에서는 read-only로 전환하고 경로별 yield/$·placebo gap을 담은 보고를 Director에게 생성한다. 한도 증액은 인간 승인.
````

#### B.18 [01] (F01)
````text
- **[V4.3] 프로세스 수준 증거(P14):** 생성기·경로·모델·skill·메모리·협업이 연구 생산성을 높인다는 주장은 same-spec placebo 대비 gap과 yield/$로만 한다(09 §3.5, §4.3). 개별 후보 성과나 모델 간 합의는 그 근거가 아니다.
````

#### B.19 [02] (F04)
````text
**[V4.3] Crypto 수익 경로 기본값.** Cost-to-Move(09 §3.1 P8)로 horizon별 |r_h| 대비 비관 왕복비용을 먼저 확인한다.
````

#### B.20 [02] (F04)
````text
1분봉은 신호 관측·청산 시점 정밀화에 쓰고 sub-hour taker 방향성은 Cost-to-Move ratio가 충분할 때만 진행한다(금지 아님).
````

#### B.21 [03] (F04, F07)
````text
**[V4.3]** Cost-to-Move prior 기록(09 §3.4). 검정력 부족이더라도 보조예측 시험 가능·저비용이면 `PILOT_ELIGIBLE` 표시 가능(§6.3). |
````

#### B.22 [03] (F01, F07)
````text
**[V4.3]** 보조예측(Mechanism Fingerprint)을 primary와 별도 판정, same-spec placebo 백분위 기록(09 §3.5). |
````

#### B.23 [03] (F01)
````text
| MVS | Same-spec placebo 백분위(09 §3.5) | 1 | 오발견 | 낮음 |
````

#### B.24 [03] (F07)
````text
| MVS | 보조예측 판정(09 §3.2) | 1 | 메커니즘 증거 | 낮음–중 |
````

#### B.25 [03] (F01, V02)
````text
- 다중검정의 1차 통제는 cohort당 동결 후보 수(Evidence budget)와 프로세스 placebo gap이다. Dev p값·DSR은 descriptive로 유지한다(§5).
````

#### B.26 [03] (F03, F04)
````text
| Triage 중복·비용 불충분 | — | — | — | DUPLICATE / DEFERRED(COST) |
````

#### B.27 [03] (V03, V04, F07)
````text
(f) 외부 시스템 인터페이스 확인(05 §6).
````

#### B.28 [03] (F05, F06, F09, V06)
````text
**[V4.3]** WQ 생성·탐색·학습 절차는 `06 §8 WQ Commercial Attack Engine`이 정본이다. 제출 승인은 계정별 batch 목록으로 할 수 있으며(D-10) 자동 제출 기본 OFF는 유지한다. 생성기(LLM 템플릿 arm)의 가치는 같은 grammar의 random-grammar arm 대비 eligible yield/sim·yield/$로만 판단한다(P14). 상관 실패는 `CORR_BLOCKED` 상태와 상관 대상 ID로 기록한다.
````

#### B.29 [05] (H02, F12)
````text
**[V4.3] EVRL 최소 생성 범위(D-03):** `core/{contracts,budget,model_gateway}.py`, `research/{cycle,observation,hypothesis}/`, `evaluation/{sandbox,statistics}/`, `adapters/{crypto_legacy,genomic_wqb}/`, `silos/{crypto,worldquant}/`, `registry/ledger.py`, `policies/`, `tests/`. 나머지 폴더는 해당 기능 활성 시 생성한다.
````

#### B.30 [05] (F12, H02, V03, V04)
````text
**[V4.3] MVP 스키마(D-03):** ResearchMandate, HypothesisCard(09 §3.2; Hypothesis 계약 확장), Run(=Experiment), Verdict(=Evaluation 판정 필드), ExposureEvent, DataManifest + Observation·MapCell·Lesson. WQCheck/Reward는 WQ Engine v0와 함께 Sprint 1. Strategy·Simulation·Knowledge 전체 계약, ModelManifest 상세, SkillVersion, ResearchExport, StrategyExport는 해당 기능 활성 시 추가한다.
````

#### B.31 [05] (F03, F04, F12, V04)
````text
Triage 종료 상태로 DUPLICATE·DEFERRED(COST)를 둔다.
````

#### B.32 [05] (F05, F12, §4 우선순위)
````text
**[V4.3] Sprint 계획(V4.2 Sprint 0~3+를 대체, 원문은 `10_changelog_v4_3.md` §B에 보존).** 기간은 1인·주 20–25시간·코딩 AI 사용 가정의 범위 추정이며 실측이 아니다.
- **Sprint 0 — 실사(1–2주):** Legacy checkout·테스트 baseline·frozen guard, Crypto·Korea 데이터 inventory manifest(D-02), 비용 Factsheet(비관치 포함), WQ 계정별 checks·quota·정책 snapshot과 GenomicWQB checkout, 월 예산·모델 접근(구독 CLI 약관 포함), 외부 실행 시스템의 실행 가능 시장·Export 인터페이스 확인, aarch64 스모크, Binance prospective 수집 시작(Zone B 사용자), archive 부록 A 이관. 산출: manifest와 승인된 Campaign Envelope.
- **Sprint 1 — EVRL(3–5주):** SQLite 11 테이블(09 §5), Cycle Controller, Observation Scan v0, Hypothesis Card validator, Stage 0–3 + MVS + 비관 비용, Same-spec Placebo, Sandbox Tier A, Budget throttle, static router + cli_worker transcript 캡처(07 §1), WQ Attack Engine v0(06 §8: 템플릿·constrained GA·dedupe·checks snapshot·batch approval·random-grammar arm). Exit: Own ≥2 Cycle 완주(모든 Card에 verdict 또는 사유·lesson, placebo gap 산출), WQ 1 캠페인의 eligible yield/sim·yield/$와 LLM vs random-grammar 비교 1회. 알파 성공은 exit 조건이 아니며, 유망 후보가 나오면 동결·검증을 지연하지 않는다.
- **Sprint 2 — Learning & Pilot(4–6주):** Map 전이 규칙 전체·Near-miss·SUSPECT 전파·Reopen Audit, process stats 기반 슬롯 조정 1회, Stage 4 Zone B 실행, Export bundle(SHADOW_ONLY·LIVE_PILOT), Korea 활성(실사 통과 시), skill_proposal, 동일인 독립 세션 commit-reveal pilot(07 §2), 필요한 parity/Shadow. 성과보다 비용·재현·유효 후보 수·gap 추이를 확인.
- **Sprint 3+ — Scale:** 승인된 Export/LIVE_PILOT 실적과 실수령 WQ reward로 재투자, 공동 연구자 온보딩(07 §6 합의 후), Drive 공유(D-08), 2nd provider 비교·순차 meta research, 필요 시장 확장. Portfolio/attribution/TSFM은 유효 후보 누적 후 별도 투자 연구. 실운용 개발 제외.
````

#### B.33 [06] (F02)
````text
- **[V4.3] Market Observation Scan:** 위 세 연산을 고정 패널로 주기 실행하는 결정론 루틴(09 §3.1). 패널 선택 규칙과 evaluated/visible cells를 같은 방식으로 기록한다.
````

#### B.34 [06] (F04)
````text
(2) Cost-to-Move ratio < 1이면 `DEFERRED(COST)` + 변환 권고(09 §3.4).
````

#### B.35 [06] (F01)
````text
**[V4.3] 프로세스 수준 평가(P14).** 공격 엔진의 상시 계측은 same-spec placebo gap(09 §3.5)과 경로·모델별 yield/$(09 §4.3)다. Finding Alphas Ch.15의 batch 원칙을 따른다: 자동 탐색 결과는 batch 단위로 판단하고, noise 입력으로 같은 파이프라인을 돌렸을 때보다 yield가 뚜렷하게 높지 않으면 clean batch도 노이즈일 가능성이 높다고 본다. 위 순차 Meta-Research의 모든 비교는 이 지표로 한다.
````

#### B.36 [06] (F05, F06, F09, V06)
````text
## 8. [V4.3] WQ Commercial Attack Engine
목적: 계정별 제출 적격 알파를 AI·sim 비용 대비 효율적으로 생산하고 실수령 보상으로 연결한다. 평가는 03 §7(WQ Judge)이며 Own Judge를 적용하지 않는다. GenomicWQB의 실제 모듈·기능은 Sprint 0 checkout으로 확인하며, 아래는 그 위에 얹는 절차 정의다(특정 기능의 존재를 가정하지 않는다).

### 8.1 파이프라인
| # | 단계 | 내용 | 출력 |
|---|---|---|---|
| 1 | Field profiling | 계정·region·universe·delay별 필드 coverage(시간·종목), 갱신 주기, 플랫폼 데이터 범주. coverage 낮거나 갱신 희소한 필드는 우선순위 하향(FA Ch.15) | `wq_fields` |
| 2 | Template 생성(LLM arm) | Finding Alphas 아이디어 계열(가격·거래량, 펀더멘털, 애널리스트, 옵션, 이벤트, 모멘텀/반전, 계절성, lead-lag 등)과 공개 문헌 Pool A atom 사본(04 §2)을 입력으로 경제 가설 1문장 + typed template + 파라미터 slot·범위 생성. Generator Grammar 규칙(§5) 적용 | `wq_templates` |
| 3 | Random-grammar arm | 같은 grammar·같은 필드 집합에서 무작위 template 생성(대조군, P14) | `wq_templates(arm=random)` |
| 4 | Constrained GA/QD | mutation: 같은 type 내 operator 교체, window grid 이동, neutralization/decay 추가·제거, 같은 범주 내 field 치환. crossover: 같은 niche template 간. 제약: 깊이·노드 수 상한, 범주 ≤2, 단위 검사 | 후보 AST |
| 5 | Pre-sim dedupe | canonical AST hash. 파라미터만 다른 변형은 family로 묶고 batch당 family 변형 수 상한 | family ID |
| 6 | Sim budget | coarse-to-fine: 1라운드 family당 1변형, 사전 지정 지표 상위 family만 2라운드 이웃 변형(FA Ch.15). arm 간 예산 비율 사전등록(기본 LLM 80 : random 20) | sim 요청 |
| 7 | Checks snapshot | 공식 계정별 check 결과·설정·timestamp·response ID 저장. 누락·오류는 pass 아님 | `wq_checks` |
| 8 | Self-correlation | 플랫폼 상관 check가 정본. 로컬 사전 점검은 플랫폼이 제공하는 데이터 범위 안에서만(운영 확인) | `CORR_BLOCKED` 등 |
| 9 | Archive(MAP-Elites) | niche = (데이터 범주, operator family, turnover bucket, region/universe/delay). elite = 적격이며 자기 풀 상관이 가장 낮은 알파. niche별 보존 | `wq_archive` |
| 10 | Submission | SUBMITTABLE 목록 → 계정별 batch approval → SUBMITTED. 자동 제출 OFF | 상태 전이 |
| 11 | Reward | 실수령 보상(날짜·금액). 예상치는 별도 필드 | Treasury |

### 8.2 Check 실패 → 다음 생성 (결정론 학습 규칙)
| 실패 | 다음 행동 |
|---|---|
| Turnover 초과 | decay/smoothing·보유기간 확장 mutation 우선 |
| Sharpe/Fitness 미달 | 같은 family 이웃 1라운드 후에도 미달이면 family 휴면 |
| Correlation 실패 | 다른 niche로 이동(데이터 범주·operator family 변경), 같은 niche 내 반복 금지 |
| Weight/Sub-universe 실패 | neutralization·universe 설정 mutation |
| 같은 check 연속 N회 실패(기본 5) | family `DORMANT`, mutation 클래스 변경 시에만 재개 |

### 8.3 지표와 batch 규칙
- 주 지표: eligible yield per 100 sims, eligible per $AI, 실수령 reward per $(가능할 때), niche 커버리지, CORR_BLOCKED 비율.
- **arm 비교**: LLM arm이 사전등록 sim 수 이상에서 random-grammar arm 대비 eligible yield/$ 우위가 없으면 LLM은 template seeding(초기 다양성)에만 쓰고 대량 생성은 GA로 전환한다.
- 개별 알파를 추가 기간 성과로 골라 채택하지 않는다(R-18). 채택은 플랫폼 공식 check와 계정별 승인으로만 한다.
- 같은 플랫폼 평가 구간에 대한 반복 시도도 적응적이므로 family별 시도 수를 기록한다.

### 8.4 정지·예산
- WQ 캠페인도 01 §2 4대 예산과 throttle을 따른다. 플랫폼 sim quota는 별도 hard limit.
- 계정별 적격성·상관은 독립이며 공유 알파가 모든 계정에서 제출 가능하다고 가정하지 않는다(03 §7).
````

#### B.37 [07] (F08)
````text
**[V4.3] 활성 시점(D-08).** 단독 연구 단계(Sprint 0–1)는 로컬 Parquet 사본과 manifest로 운영하며 Drive 구성은 필수가 아니다. 공동 연구자와 데이터 공유가 시작될 때(Sprint 2+) 아래 구성과 benchmark를 수행한다. 아래 내용은 그 시점의 정본이다.
````

#### B.38 [08] (F11)
````text
**[V4.3]** 패키지는 canonical 00·00A·01~09, `10_changelog_v4_3.md`, `V4.3_Due_Diligence_Review.md`, archive 8개 원문으로 구성한다. V4.3 검토자는 archive_v4_1·README·Alpha_Research_Guideline을 수령하지 못했다. V4.2가 archive에 위임한 정의(03 §1의 C0~C6 카탈로그, Finite Regime Bank 외생 baseline 5종, archive 03 §3 synthetic null/alternative suite와 여섯 시행 지표 정의, archive 04 §5.3 사고 대응표, archive 05 §1.1–1.2 legacy mapping)를 `부록 A`로 원문 그대로 이관해야 정본이 자기완결적이 된다.
````

#### B.39 [08] (F05)
````text
| WQ typed AST/genome/GA/research/reward/API, 실제 checkout pin |
````

#### B.40 [08] (F05)
````text
| GenomicWQB | fetch 서비스 요청 한도로 미확인 | 기능 추정 금지, Sprint 0 checkout으로 확인 |
````

#### B.41 [08] (F05, F11, V04, H02)
````text
| [V4.3] archive 부록 A 이관 | 정본 자기완결성(§1) |
````

#### B.42 [08] (F12)
````text
1. README 및 canonical 읽기(00 → 00A → 09 → 01~08 → 10). V4.1 archive는 배경과 참조 카탈로그; V4.3의 superseding rules 우선.
````

#### B.43 [08] (F12)
````text
2. P1~P16 및 R-01~R-20 재논쟁 금지.
````

#### B.44 [08] (F12)
````text
# 08. 인계 자료 체크리스트 / Bootstrap / 참고 레포 (V4.3)
````

#### B.45 [04] (F02)
````text
Observation Scan(09 §3.1)의 최근 관측 창도
````

#### B.46 [07] (F01)
````text
금융에서 검증기는 noisy한 Stage 0–3이므로 placebo gap으로 검증기 품질을 계측한다(P14).
````

#### B.47 [07] (F03)
````text
Triage dedupe·RANDOM 슬롯·SATURATED 판정에 쓴다(09 §4.2).
````

#### B.48 [07] (F03)
````text
상위 mechanism family 비중, DUPLICATE 비율,
````


### C. 11 정본 이관 시 원 제안 대비 변경
| 위치 | 변경 | 근거 |
|---|---|---|
| 제목·상태 | "변경 제안" → 정본, 13개 Task Skill·프롬프트 문구 보존 명시 | F12 |
| 근거 | V4.3.1 검토자가 VibeQuant 게시글 원문을 받지 못했음을 명시 | 근거 구분 |
| 목적 | 우선순위(09 실행 순서, 03 판정, 04 노출) 명시 | F12 |
| §1 항목 7 | 역할별 성공 기준·append-only | V05 |
| §2.1 | job status ↔ lifecycle 매핑 표 | F12, H04 |
| §4.0 | Role 계약 요약 표(호출 시점·입출력·도구·권한·실패·승인) | H01 |
| §5.4 | 보조예측 status를 "제안"에서 채택으로 | F07 |
| §6 | EDA 상한을 09 §3.1b 값으로, root refinement cap 연결 | H03 |
| §7 | GenomicWQB 자체 Gemini 프롬프트와의 관계(추가 seeding) | F05, F06 |
| §8 | provenance 검사 문단 | H04, V01 |
| §11 | "제안" 문구를 반영 완료로 | F12 |
| §12 (신규) | VibeQuant/Bellman식 에이전트 매핑 | H01 |
| §13 (신규) | 최소 검수 추가·prompt 효과 비교 시점 | H06, V05 |

---

## Part I. V4.2 → V4.3 (V4.3 changelog 원문)

- 작성일: 2026-12-15. 근거 Finding ID는 `V4.3_Due_Diligence_Review.md` Deliverable 2.
- 원칙: V4.2 본문은 삭제하지 않았다. 추가는 `[V4.3]` 표기로 원 위치에 삽입했고, **대체(replace)** 한 문장은 §B에 원문을 보존했다. 사용자 확정 전제(P1~P12)와 R-01~R-12는 변경하지 않았다.

### A. 변경 목록
| # | 문서 §위치 | 유형 | 내용 | 근거 |
|---|---|---|---|---|
| 1 | 09 (신설) | Add | Research Cycle·Card 스키마·Observation Scan·슬롯·Triage·Placebo·Lesson·Research Map·Process stats·MVP 테이블·acceptance | F-A01, A02, A03, A04, A05, A07, F-K02, K03, K05 |
| 2 | 00 버전·읽는 순서·정본 문장 | Replace | V4.3 정본, 09·10 추가 | — |
| 3 | 00 §4 | Add | V4.3 이력 | — |
| 4 | 00 §5 | Add | P0/P1/P2 재정의, WQ-first | F-I01, F-I09 |
| 5 | 00 §6 | Add | archive 부록 A 이관 조건 | F-I08 |
| 6 | 00A 제목, §4 첫 항목 | Replace | V4.3 우선 | — |
| 7 | 00A §6 | Add | P13–P16, D-01–D-12, R-13–R-20, 보류, 검증 가정, 재논쟁 방지 | Deliverable 5 |
| 8 | 01 §2 | Add | Budget throttle | F-I07 |
| 9 | 01 §3 | Add | 프로세스 수준 증거(P14) | F-A04 |
| 10 | 01 §6 | Add | LIVE_PILOT 승인, WQ batch approval | F-D04, F-W06 |
| 11 | 02 머리말, §1 Profile 참조, L1 표 셀 | Replace | 참조 오류(03 §3→§2.1/§4) 정정, 2×2·RPT 적용 조건 | F-D11 |
| 12 | 02 §2 KR 행 | Add | 실사 Sprint 0 병행 | F-I09 |
| 13 | 02 §3 | Add | Crypto 수익 경로 기본값(Cost-to-Move, ≥1h·A3·carry) | F-A09, F-I09 |
| 14 | 03 §2 Stage 0·1·2·3·6 셀 | Add | Cost-to-Move, 보조예측·placebo, Trigger, 비관 비용, LIVE_PILOT | F-A03, A04, A09, F-D02, D03, D04 |
| 15 | 03 §2.1 | Add | MVS + Trigger 표, R-18, 다중검정 1차 통제 | F-D02, D08, D09 |
| 16 | 03 §3.1 | Add | 비관 비용 primary, c*=margin | F-D03 |
| 17 | 03 §6 | Add heading | §6.1 제목 부여(본문 불변) | — |
| 18 | 03 §6.2 | Add | Lifecycle·decision 매핑 정본 | F-D10 |
| 19 | 03 §6.3 | Add | Evidence Ladder, LIVE_PILOT 요건, LIVE_CANDIDATE 조건 | F-D04, F-D05 |
| 20 | 03 §6.4 | Add | Sizing Overlay | F-D06 |
| 21 | 03 §7 | Add | WQ 엔진 참조, batch approval, random-grammar, CORR_BLOCKED | F-W01, W02, W06 |
| 22 | 04 §2 | Add | Learning state, SUSPECT 전파, Reopen, Pool A 공개문헌 사본의 WQ 사용 | F-K02, K03 |
| 23 | 04 §3 | Add | 노출 기록 단위 단순화 | F-D12 |
| 24 | 04 §5 | Add | 추가 acceptance | — |
| 25 | 05 §1 | Add | aarch64 스모크 | F-I04 |
| 26 | 05 §2 repo `research/` 행 | Replace | cycle·observation 추가 | F-A01, A02 |
| 27 | 05 §2 | Add | EVRL 최소 생성 범위 | F-I01 |
| 28 | 05 §3 | Add | MVP 스키마 | F-I02 |
| 29 | 05 §4 Own 상태 줄 | Replace | 03 §6.2 기반 상태열 | F-D10 |
| 30 | 05 §5 | Add | Sandbox 최소 구현 | F-I05 |
| 31 | 05 §6 Export 용도 | Replace | LIVE_PILOT 추가 | F-D04 |
| 32 | 05 §7 Sprint | Replace | V4.3 Sprint 0–3+ (EVRL) | F-I01, D-01–D-03 |
| 33 | 05 §7 검수 | Add | 09 §6 acceptance | — |
| 34 | 06 §1 | Add | 09 연결, 생성 방식 적용 조건 | F-A15 |
| 35 | 06 §2.3 | Add | B11–B14 | F-A11, F-D07 |
| 36 | 06 §2.4 | Add | 40/25/20/15 비율의 위치 한정 | F-A14 |
| 37 | 06 §3.1 표 R02·R05·R06 활성 시점 | Replace | Sprint 1(슬롯) | F-A08 |
| 38 | 06 §3.1 표 아래 | Add | 슬롯 규칙 주석 | F-A07 |
| 39 | 06 §4.1 | Add | Observation Scan | F-A02 |
| 40 | 06 §5 | Add | 지연 경쟁 gate, Cost-to-Move, Generator Grammar | F-A10, A12 |
| 41 | 06 §6 | Add | 프로세스 수준 평가 | F-A04 |
| 42 | 06 §8 | Add | WQ Commercial Attack Engine | F-W01–W04 |
| 43 | 07 §1 | Add | EVRL 라우팅, cli_worker, R-13 | F-M01, M02 |
| 44 | 07 §2 | Add | commit-reveal, 공유 Map, 집중도 감시 | F-C01, C02 |
| 45 | 07 §3 예시 `policy_version`, `evidence_status` | Replace | v4.3, REFUTED_IN_SCOPE | F-D10 |
| 46 | 07 §4 | Add | Matcher MVP | F-C03 |
| 47 | 07 §5 | Add | Drive 활성 시점 | F-I06 |
| 48 | 08 제목, §6 항목 1·2·4 | Replace | V4.3 읽기 순서, P1~P16·R-01~R-20, EVRL | — |
| 49 | 08 §1 | Add | 패키지 구성, archive 미수령·부록 A | F-I08 |
| 50 | 08 §4 | Add | 외부 레포 README 재확인 표 | 0.2 |
| 51 | 08 §5 | Add | 운영 조건 6행 | F-I10, F-M02, F-D03, F-I04, F-I08 |

### B. 대체된 V4.2 원문 보존
### 00 버전
```
- 버전: V4.2 / 2026-12-15 / 구현 착수용 기준 명세(설계 감사 결과, 구현·수익성 미검증)
```

### 00 읽는 순서
```
- 읽는 순서: 본 문서 → `00A_decision_log_v4_2.md` → `01`~`07` → `08_external_materials_and_bootstrap.md`.
```

### 00 정본 문장
```
**현재 실행 정책은 canonical V4.2가 정본**이다. 충돌 시 V4.2 우선.
```

### 00A 제목
```
# 00-A. Decision Log & Fixed Premises — V4.2
```

### 00A §4 첫 항목
```
- canonical 문서 00~08 및 archive 보존 방식. V4.1과 충돌할 때 V4.2 규칙 우선.
```

### 02 머리말
```
성과 Gate 및 Sprint 시점은 V4.2 03/05 우선.
```

### 02 §1 Profile
```
이에 맞춰 필수 통계 진단(`03 §3`)이 자동 매핑된다.
```

### 02 L1 셀
```
| 시계열 HAC / 날짜별 횡단면 HAC / Event-Date Cluster Bootstrap, 2×2 상호작용, RPT |
```

### 05 §2 repo
```
  research/{discovery,hypothesis,diagnosis,knowledge,allocation}/
```

### 05 §4 Own
```
Own: PROPOSED→TRIAGED→REGISTERED/LOCKED→IMPLEMENTED→RUNNING→DIAGNOSED→REJECT/DEFER/DERIVED/REFINED/FROZEN→HISTORICAL_GATE→SHADOW→EXPORT_ELIGIBLE→EXPORTED.
```

### 05 §6 Export 용도
```
Export 용도 `RESEARCH_REPLICATION | SHADOW_ONLY | LIVE_CANDIDATE` 구분.
```

### 05 §7 Sprint
```
- Sprint 0: 동결 checkout/테스트, 권한·데이터·노출·비용·AI 예산·Drive benchmark 실사, prospective collection 시작(가능 시장), corpus 원천 확보/최소 atom 컴파일, WQ 정책 snapshot. 캠페인 기준/비용/예산 승인. 기존 연구 훼손 없이 실행 가능한 최소 기반.
- Sprint 1: Own 자율 연구 1회 완주(관측→가설→검증→기각/파생), WQ 탐색 1회 완주(병렬 가능), common contracts/ledger/cost/sandbox/cheap Judge, static router, 초기 export schema. 반드시 알파 성공을 exit criterion으로 삼지 않음. 유망 후보가 먼저 나오면 동결/검증을 지연하지 않음.
- Sprint 2: 공동 연구 pilot(동일인 독립 세션 또는 2~3명), model adapters, continuous export/import, conflict/replication, wiki/skill, Korea 준비 시 activation, 필요한 parity/Shadow. 성과보다 비용·재현·유효 후보 수를 확인.
- Sprint 3+: 실제 승인된 전략 Export/실수령 WQ reward, 연구비 재투자, 순차 meta research, 필요 시장 확장. Portfolio/attribution research/TSFM 등은 유효 후보 누적 후 별도 투자 연구, 실운용 개발은 제외.
```

### 06 §3.1 R02/R05/R06 활성 시점
```
R02: Sprint 2 / R05: Sprint 2 / R06: Sprint 2
```

### 07 §3 예시
```
  policy_version: v4.2
  ...
  evidence_status: INCONCLUSIVE
  decision: REJECT
```

### 08 제목
```
# 08. 인계 자료 체크리스트 / Bootstrap / 참고 레포
```

### 08 §6
```
1. README 및 canonical 읽기. V4.1 archive는 배경과 참조 카탈로그; V4.2의 superseding rules 우선.
2. P1~P12 및 R-01~12 재논쟁 금지. ...
4. 가장 저비용인 자율 연구 캠페인 및 WQ 탐색을 완주. 설계 문서의 모든 후기 기능을 미리 구현하지 않는다.
```

### C. 생성 순서(구현자용)
1. 00 → 00A → 09 → 01~08 순으로 읽는다.
2. 부록 A(archive 이관)를 만든 뒤 03 §1·§6의 C0~C6·Finite Regime Bank 참조를 부록으로 연결한다.
3. 05 §7 Sprint 0 산출물(manifest·Factsheet·WQ snapshot·예산)을 `policies/`에 버전으로 둔다.
