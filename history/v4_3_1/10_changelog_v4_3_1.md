# 10. Changelog — V4.2 → V4.3 → V4.3.1

- 작성일: 2026-12-15. V4.3.1 근거(F01~F12, H01~H06, V01~V06의 채택·수정·기각)는 `V4.3.1_Freeze_Report.md` §1과 `00A` §7.
- 원칙: 이전 본문은 삭제하지 않는다. 추가는 `[V4.3.1]` 표기로 원 위치에 넣고, 대체한 문장은 Part II §B에 원문을 보존한다. 문서 전체를 다시 쓴 09는 V4.3 원본 파일을 `history/v4_3/`에 바이트 그대로 둔다. 사용자 확정 전제 P1~P12는 바뀌지 않았다.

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
