# 09. Research Cycle & Learning Loop — 실행 루프 정본 (V4.3 신설, V4.3.1 개정)

## 0. 지위와 범위
- 본 문서는 06(공격 카탈로그), 03(Own Judge), 04(지식·노출), 05(상태머신·인프라), 11(Role·Prompt·Harness)을 **하나의 실행 순서와 입출력 규칙**으로 묶는 정본이다. 실행 순서·입출력·학습 갱신 규칙은 본 문서가, 프롬프트·Role 계약·Context 구성은 11이, 검정·비용·승격·노출 기준은 01/03/04가 우선한다.
- 대상은 Own 연구(Zone A)다. WQ 사이클은 `06 §8`과 `11 §7`.
- 본 문서의 모든 수치(K, 슬롯 수, EDA 횟수, refinement 상한, 임계값)는 **운영 기본값(미실측)** 이다. Campaign Mandate에서 시작 전에 사전등록으로 바꿀 수 있고, 캠페인 실행 중에는 바꾸지 않는다.
- LLM은 질문·EDA 요청·Card 작성, 코드 구현, 리뷰, Lesson 문장화만 수행한다. **슬롯 배분, EDA 실행 승인, Triage 순위, Map 셀 요약, 프로세스 통계, 상태 전이는 결정론적 코드가 계산**한다(R-20). 모델이 출력한 ID·hash·상태·성공 여부는 신뢰하지 않는다(11 §2).
- **[V4.3.1] 증거의 세 층위를 구분한다(P14).** ① 고정 전략 진단(same-spec placebo, §3.5)은 저비용 진단이다. ② Full-pipeline synthetic replay(§3.5b)는 생성·관측·선별·튜닝까지 포함한 절차의 오발견 경향을 합성 데이터에서 점검한다. ③ 시장 증거는 동결 이후 prospective 관측뿐이다(P5). ①·②는 어떤 후보의 승격·확대·기각 근거도 아니다.

## 1. 단위
- `Campaign`(01 §2 Mandate) ⊃ `Cycle`(1회 반복) ⊃ `Observation/EDA sub-loop` ⊃ `Card batch` ⊃ `Run`(attempt 포함).
- Cycle 종료: batch의 모든 Card가 verdict, `DEFERRED`, `BLOCKED_*`, `EXACT_DUPLICATE` 중 하나에 도달하고 UPDATE(§4.2)가 끝난 시점.
- Campaign 종료: 예산 hard limit(01 §2), mandate 만료, 사전등록 stop condition. 연속 경제적 실패 자체는 종료 사유가 아니다(R-04).
- **[V4.3.1]** 2개 연속 Cycle에서 Stage 2 생존 Card가 0이고 same-spec 진단 통과율이 placebo와 구별되지 않으면 Director에게 **서술적 경고**만 보낸다. 자동 중단·자동 배분 변경·후보 판정에 쓰지 않는다.

## 2. 사이클 단계
| # | 단계 | 입력 | 처리 주체 (11 Task Skill) | 출력(레코드) | Card 상태 |
|---|---|---|---|---|---|
| 1 | ORIENT | Research Map 요약, Near-miss 큐, open contradictions, 직전 Observation, 예산 예약 잔량, process stats | 결정론 Controller | `cycle_plan`(슬롯·질문 수·EDA 상한·context pack ID) | — |
| 2 | OBSERVE-FIXED | 허용 구간, `policies/observation_panels.yaml` | 결정론 Fixed Monitoring(§3.1) | `observations`, `eda_queries`, `exposures` | — |
| 3 | OBSERVE-EXPLORE | notable observations, 허용 atom·lesson | Researcher `INSIGHT_DISCOVERY` → `EDA_PLAN` → Controller 검증 → 승인 runner → `EDA_INTERPRET` (§3.1b) | `eda_requests`(거부 포함), `observations`, `exposures` | — |
| 4 | GENERATE | 슬롯별 context pack(11 §8) | Researcher `HYPOTHESIS_CARD` / `ACADEMIC_EXTENSION` / `NEAR_MISS_DERIVATION` / `CONTRADICTION_RESEARCH` | `cards`(§3.2) | PROPOSED |
| 5 | TRIAGE | cards, ledger, Map, Factsheet, capabilities | 결정론 + 저비용 Reviewer 코멘트 | 게이트·비용 진단·중복·우선순위 | TRIAGED / BLOCKED_* / EXACT_DUPLICATE / DEFERRED |
| 6 | REGISTER | 03 §2 사전등록 필드 | Controller | lock 레코드, spec_hash, root_id | REGISTERED |
| 7 | IMPLEMENT | spec, capabilities, fixtures | Engineer `IMPLEMENT_AND_DEBUG` in Sandbox Tier A | code hash, ImplementationReport | IMPLEMENTED |
| 8 | TEST | Stage 0–3, MVS(03 §2.1), same-spec 진단(§3.5) | 결정론 Judge; Stage ≥3 또는 표본 추출 Card는 Reviewer `FALSIFICATION_AUDIT` | `runs`, `trials`, `verdicts` | RUNNING → DIAGNOSED |
| 9 | AUTOPSY | verdict, trades | Reviewer `SYMMETRIC_AUTOPSY`(구현자와 다른 context) | `lessons`(§4.1) | — |
| 10 | UPDATE | verdicts, lessons | 결정론 규칙(§4.2–4.3); 캠페인 종료 시 `PROCEDURAL_RETROSPECTIVE`(batch) | `map_cells` 이력, `scope_verdicts`, process stats, `skill_proposals` | — |

- 상태·판정 매핑은 `03 §6.2`, 작업(job) 결과 상태(OK/NEED_INPUT/BLOCKED/INCONCLUSIVE/TECHNICAL_FAILURE)와 Card 상태의 구분은 `11 §2.1`이 정본이다.

## 3. 세부 규칙

### 3.1 Fixed Monitoring (결정론, LLM 없음)
목적: 상시 교차자산 관측 재료를 공급한다(실무자의 일상 관찰에 해당, 퀀트선만 Q15). 관측은 증거가 아니라 질문·Card의 재료다. 패널 밖 관계는 §3.1b로 탐색한다.

- 패널 정의는 `policies/observation_panels.yaml`(버전 관리): `name, instruments, transform, window, statistic, notable_rule`.
- **Crypto 초기 패널(기본값, 데이터 보유 범위 내에서만 활성)**

| ID | 패널 | 통계 |
|---|---|---|
| P1 | 세션·시계 분해 | 시간대(UTC)별·요일별·funding 정산 전후 수익/변동성. 정산 시각은 Factsheet 확인값 |
| P2 | 횡단면 분산 | 메이저 대비 알트 베타 잔차의 분산·순위 변화 |
| P3 | 상관·베타 붕괴 | 알트 vs BTC/ETH rolling 상관·베타의 변화 z |
| P4 | Missing Response | BTC 대형 변동 구간에서 β 기대 대비 반응 부족 종목 |
| P5 | Funding/Basis/OI 극단 | 데이터 보유 시 |
| P6 | 청산 proxy | range·거래량 급증 + 이후 반전 |
| P7 | 변동성 레짐 전이 | realized vol 분위 전이 |
| P8 | 무조건부 Cost-to-Move | horizon h ∈ {5m,15m,1h,4h,1d}의 \|r_h\| 중앙값·p75 ÷ 비관 왕복비용 (**soft 진단**, §3.4) |
| P9 | Lead-lag | 메이저–대형 알트 교차상관(lag별) |
| P10 | 상장·상폐 이벤트 | PIT 데이터 보유 시 |

- **Korea 패널(Korea ACTIVE 시)**: overnight/intraday 분해, 09:00 USDKRW 갭 조건부 intraday 수익, 세션 시계 창(06 B14), KTB–KOSPI–USD rolling 상관 붕괴, 나스닥 베타 대비 갭, 레버리지 ETF 종가 수급 proxy.
- 데이터 구간: mandate가 허용한 `DISCOVERY`/`ADAPTIVE_DEV` 구간 + 최근 관측 창(동일 mechanism family의 동결 후보 prospective cohort로 지정되지 않은 최근 W일). 노출은 04 §3 단위.
- `notable_rule`: 패널별 \|z\| 상위 k개(기본 k=3). **notable 선택도 탐색 결과다.** 선택 규칙을 `eda_queries.selection_rule`에, `evaluated_cells = 패널×종목×창`, `visible_cells = notable 수`를 기록한다(06 §4.1).

### 3.1b Exploratory Observation — bounded EDA sub-loop (V4.3.1, F02·H03)
기존 Discovery Cross-EDA 권한(06 §4)을 재사용한다. 별도 엔진을 만들지 않는다.

- **EDARequest** (Researcher `EDA_PLAN` 출력, Controller가 시스템 필드 보충):
```yaml
eda_request_id: controller_assigned
question_id: ...
observation_refs: [...]
research_question: ...
dataset_ids: [...]            # mandate 허용 목록 안에서만
window: {start, end, zone_label: DISCOVERY|ADAPTIVE_DEV|RECENT_OBS}
time_alignment: {event_time, available_time, decision_time, label_horizon}
operation: extract_state|scan_response|compare_relationship   # 06 §4.1 세 연산만
variables: [...]
conditions: [...]
control_or_baseline: ...      # 상호작용 주장이면 2×2 + 4종 비교
statistic: ...                # 승인된 통계량 라이브러리 항목
expected_direction: ...
competing_result: ...         # 경쟁 해석이 참이면 보일 결과
expected_evaluated_cells: n
information_value: ...        # 결과에 따라 무엇이 달라지는가
adaptive_flag: true           # 탐색적 분기임을 명시
```
- **Controller 검증**: zone, window ∈ mandate, dataset entitlement, operation·statistic ∈ 허용 목록, 예상 셀 수 ≤ 남은 Search 예산 예약, 스키마. 실패하면 거부하고 사유를 기록한다. 임의 Python/SQL은 EDARequest로 실행하지 않는다(필요하면 Engineer task로 sandbox에서 별도 검증).
- **루프**: `EDA_PLAN → EXECUTE(승인 runner) → EDA_INTERPRET → {PROPOSE_CARD | REQUEST_ONE_EDA | DATA_GAP | STOP_SCOPE}`.
- **상한(기본값)**: 질문당 EDA 최대 3회, `EDA_INTERPRET` 1회당 다음 요청 최대 1개, Cycle당 질문 수·총 셀 수·실행 시간은 mandate 값. 상한 도달 시 STOP_SCOPE 또는 DATA_GAP으로 종료. 캠페인 중 증액 금지.
- **기록**: 승인·거부·실패한 모든 요청을 `eda_requests`/`eda_queries`에 남기고(셀 수 포함) 노출을 기록한다. 같은 질문의 임계값만 바꾼 재요청도 별도 시도다.
- **지위**: EDA 결과는 적응적 탐색 증거이며 등록된 평가가 아니다. 등록 이전의 탐색과 등록 이후의 변경은 분리한다(등록 후 같은 Card에 대한 EDA는 refinement로 계수, §3.6). EDA 단계에서는 Zone B·prospective cohort 데이터에 접근하지 않는다.

### 3.2 Hypothesis Card (Own) — 필수 스키마
```yaml
card_id: controller_assigned
version: 1
root_id: controller_assigned   # 가설 계보 root (§3.6)
parents: []                    # 파생 시 부모 card/lesson
campaign_id / cycle_id / slot / sample_id / model_manifest_id / context_snapshot_id: controller_assigned
operators: [O03, B10]          # 06 §2.3, §3.2 태그
map_cell: {silo, mechanism_family, data_category, horizon_bucket, representation}
silo: CR
profiles: [A1]
entry_mode: DATA_DRIVEN|KNOWLEDGE_DRIVEN|CONSTRAINT_DRIVEN
lane: L1
representation: TargetPositionPolicy|OrderEventPolicy|MultiLegPolicy
mechanism_claim: SPECIFIC|UNRESOLVED
mechanism: {actor: [], constraint: [], trigger: [], behavior: [], transmission: [], failure_conditions: []}  # UNRESOLVED면 빈 값 허용
return_source: {type, compensation_for: [], why_edge_may_persist: []}                                    # UNRESOLVED면 unknown 허용
proxy_binding: [{variable, binding: DIRECT|INDIRECT_PROXY|STRETCH}]
primary_estimand: {target, horizon, direction, null, metric}
minimal_trade_representation: ...   # 항상 필수
auxiliary_predictions:
  - {observable, expected, distinguishes_from: CE2,
     status: TESTABLE|PROXY_ONLY|DATA_REQUIRED|MECHANISM_UNRESOLVED, basis: ...}
competing_explanations:        # SPECIFIC: ≥2 (비메커니즘 1개 포함) / UNRESOLVED: ≥1 비메커니즘(통계·데이터 artifact 등)
  - {id: CE1, text}
falsification: ...             # 항상 필수
cost_feasibility:              # §3.4. 수치마다 provenance
  method: UNCONDITIONAL|EVENT_STUDY|RANK_SPREAD|NET_CARRY|EXECUTABLE_GAP
  items: [{name, value, unit, provenance: MEASURED|ASSUMPTION|UNKNOWN, source, period}]
data_requirements: [{dataset, fields, availability_status}]
activation_regime: ALWAYS_ON|CONDITIONAL_STRESS|EVENT_WINDOW
complexity: C0
novelty_claim: {new_measurement|new_action|new_information|new_proxy|cost_change: ..., related_cells: []}
budget_estimate: {compute, tokens, search_cells}
```
- **보조예측(Mechanism Fingerprint)**: 메커니즘이 참이면 수익률 외에 관측되어야 하고 경쟁설명 중 최소 하나와 다른 결과를 내는 2차 함의. 예: "강제청산 반전"이면 반전이 OI 급감·고레버리지 종목에 집중되어야 하고, 단순 평균회귀라면 그런 집중이 없어야 한다.
- **[V4.3.1] 메커니즘을 발명하지 않는다(F07).** 판별 가능한 예측을 만들 자료가 없으면 `mechanism_claim: UNRESOLVED` 또는 status `DATA_REQUIRED`로 둔다. UNRESOLVED는 탐색을 막지 않는다. 다만 보조예측이 시험되지 않은 Card는 메커니즘 증거가 없는 것이며, 경제적 효과(순수익)와 메커니즘 증거는 별도로 판정한다. `PILOT_ELIGIBLE`(03 §6.3)은 실제 보조예측 통과를 요구하며 미검증 상태로 대체할 수 없다.
- Validator는 status·basis·provenance 누락, 최소 거래 표현·falsifier 누락을 거부한다(`INVALID_CARD`; 생성 시도로 계수, N_hypothesis 비계수). UNRESOLVED 자체는 거부 사유가 아니다.
- 06 §1의 "이야기나 단순성만으로 기각 금지"는 유지된다.

### 3.3 슬롯 배분 (Cycle당 기본 K=12)
| 슬롯 | 경로 | 기본 수 | context pack | 대상 없을 때 |
|---|---|---|---|---|
| R01 | Observation-driven (Fixed + Exploratory) | 3 | notable observations, EDA 해석 | R03 |
| R02/R03 | Mechanism / Constraint-first | 3 | Pool A/C atoms, Factsheet | — |
| R04 | Analogy & Academic | 2 | 타 사일로·타 시장 Pool A, Academic 4축 | R03 |
| R06 | Failure / Near-miss | 2 | Near-miss 큐 상위, Autopsy lesson | R01 |
| R05 | Contradiction | 1 | open contradictions, 상관 붕괴 notable | R03 |
| RANDOM | Underexplored cell | 1 | 데이터가 있는 UNEXPLORED 셀 무작위 1개 | — |

- 슬롯 내 다양성: 독립 샘플마다 context pack의 무작위 부분집합(seed 기록). 비용 기본값은 주 모델 1개의 반복 샘플이지만, **이용 가능한 다른 모델이나 동료의 독립 생성도 같은 슬롯에서 쓸 수 있다**(F08, 07 §1). 모델 ID는 sample 단위로 기록한다.
- **적응 규칙(V4.3.1 수정)**: Cycle 내에서는 바꾸지 않는다. Campaign 종료 후 경로별 ±1 슬롯까지만, 사전등록한 규칙으로 조정한다. 입력 지표는 Stage 2 생존 Card 수/비용, 유효 Card 비율, 유사 링크 비율(§4.2)이며 same-spec 진단 통과율은 보조 참고다. arm당 Card < 30이면 조정하지 않는다. RANDOM은 1로 고정, 나머지 경로는 최소 1. 이 조정은 Dev 안의 탐색 배분이며 어떤 경로의 유효성 증거로 보고하지 않는다.

### 3.4 Triage (순서 고정)
1. 스키마 검증(§3.2).
2. **Hard gate**(객관적 불가만, 06 §5): PIT·데이터 가용성, 권한·entitlement, 실행 capability(SimulatorCapabilities, 외부 실행 시스템 지원 시장), 지연 경쟁 edge → `BLOCKED_EXECUTION`(R-19), **객관적 비용 하한 위반**(Factsheet가 확인한 최소 수수료·스프레드보다 낮은 비용을 전제, 사용 불가한 리베이트·maker 체결 전제 등) → `BLOCKED_EXECUTION`. 데이터 부족은 `BLOCKED_DATA`, 검정력 부족은 Triage에서 판정하지 않는다.
3. **비용 타당성 진단(soft, F04)** — representation별 방법:

| 유형 | 방법 | 데이터 |
|---|---|---|
| 상시 방향성(A1/A4 ALWAYS_ON) | 무조건부 \|r_h\| ÷ 비관 왕복비용(P8) | Discovery/Dev |
| 조건부 이벤트(EVENT_WINDOW, CONDITIONAL_STRESS) | 저비용 event study: 트리거 이후 조건부 \|r_h\| 분포 ÷ 비용 | Discovery/Dev, EDA로 계수 |
| 횡단면(A3) | 예상 rank spread × 회전율 대비 비용 | Discovery/Dev |
| Carry(A2 MultiLeg) | 보유기간 순 carry − hedge·financing·roll 비용. 무관한 가격 변동 비율은 적용하지 않음 | Factsheet + Dev |
| Arbitrage(L3) | 동시 실행 가능 bid/ask 괴리 − legging·margin·수수료 | 호가 데이터 없으면 `BLOCKED_DATA` |

   - 결과는 우선순위 입력이다. 조건부 edge가 불명이면 bounded probe(EDA 1회 또는 Stage 1 저비용 실행) 또는 `DEFERRED(COST_UNKNOWN)`. 수치에는 provenance(MEASURED/ASSUMPTION/UNKNOWN, 기간, 단위)를 붙이며, LLM이 추정한 gross edge는 ASSUMPTION이다.
   - Stage 3 primary 판정은 여전히 비관 비용이다(03 §3.1). 비용을 누락한 후보는 어떤 경로로도 Stage 3을 통과하지 못한다.
4. **EXACT_DUPLICATE(F03)**: canonical executable spec hash가 같고 평가 계약(데이터 버전·기간·비용·정책, 관련 시 seed)이 같으며 `replication: false`이면 저장 결과를 재사용한다(cache hit). 생성 시도와 노출은 기록한다. 같은 셀·같은 메커니즘·유사 행동은 **링크와 soft priority 감점**일 뿐 중복 판정이 아니다. 독립 구현, 다른 proxy·거래 행동·정보, 의도적 replication은 감점하지 않는다.
5. 우선순위 점수(각 0–2 정수 합): 비용 타당성, 보조예측 시험 가능성, novelty(새 측정·행동·정보), 데이터 준비도, 정보가치(near-miss·contradiction 해소). 유사 링크가 많은 CROWDED 셀은 −1. 동점은 무작위. 상위 M개 실행(기본 M=6).
6. **Random Audit**: 컷오프 아래 Card 1개 균등 추출 실행, 선택확률 기록. **Disagreement Audit**: Reviewer가 강한 우선을 주장했으나 점수가 낮은 Card 1개.
- Reviewer(저비용 모델)는 Code-to-Claim 실현 가능성과 경쟁설명 누락만 코멘트하고 점수를 쓰지 않는다.

### 3.5 Same-spec Placebo — 고정 전략 진단 (V4.3.1 재정의, F01)
- **무엇인가**: 이미 선택·구현된 전략이 낸 포지션을 고정한 채, 그 포지션과 미래 수익의 정렬이 우연 대비 강한지 보는 조건부 진단이다. 가설 생성·EDA·선별·튜닝의 선택 편향은 재현하지 않는다. 실데이터에 튜닝된 전략은 정렬 자체가 과적합되어 있어 이 진단을 쉽게 통과한다. 따라서 **FDR 추정량이 아니며 생성기 유효성의 증거도 아니다.** 실제·placebo 통과율 차이가 양수여도 생성기가 유효하다는 뜻이 아니고, 음수여도 무가치하다는 뜻이 아니다.
- **적용 가능성 검사**(불충족 시 `NOT_APPLICABLE`):
  - 교환가능성: 포지션이 대상 수익의 실현 경로에 내생적으로 의존하면(손절·trailing·PnL 기반 사이징·재고) 수익 이동 placebo는 무효다.
  - 동기성: 횡단면 라벨 순열은 날짜 내 공통 요인을 보존하므로 비중립 포트폴리오는 해석을 표시한다.
  - 비용 재현: path-dependent 비용, multi-leg(다리 간 동기화)는 다리를 함께 이동하지 않으면 무효다.
- **방법(적용 가능 시)**: 시계열은 미래수익 circular shift(offset ≥ lookback+horizon, 계절성 주장 시 1일 배수 제외), 횡단면은 날짜 내 라벨 순열, 방향성 일반은 block 부호 무작위화. 기본 draw S=50.
- **기록**: 같은 후보 분모, draw 분포(평균·분위), 후보·가설군 의존성, 불확실성. Card 수준에서는 MVS 진단 값으로 verdict에 첨부한다.
- **사용**: 서술적 경고만. 자동 승격·확대·기각·배분 결정에 쓰지 않는다.

### 3.5b Full-pipeline Synthetic Replay (V4.3.1 신설, F01)
- **목적**: 생성·관측·EDA·선별·튜닝·동결 선택을 포함한 **절차 전체**가 신호 없는 데이터에서 얼마나 자주 "동결 후보"를 만들어 내는지(오발견 경향), 심은 신호를 얼마나 찾는지(검정력)를 합성 데이터에서 점검한다.
- **DGP**: Appendix A §A.3.6의 V4.1 03 §3.3 synthetic suite와 §A.3.10의 06 §6 긍정 구조·함정을 재사용한다. Null DGP는 변동성 군집·fat tail·공통 요인·구조 변화 등 시간·횡단면 구조를 보존해야 하며, DGP가 의미 있는 귀무가설인지 사전에 검토·기록한다. 양성 fixture(약한 선형·비선형·비대칭·조건부 알파)로 검정력을 함께 본다.
- **절차**: 합성 데이터 → Fixed/Exploratory Observation → Card → Triage → Stage 0–3(refinement 포함) → 사전등록 선택 규칙으로 동결 후보 → 합성 hold-out 구간 평가. 실제 캠페인과 같은 정책·축소 예산을 쓴다. 합성 데이터에는 실제 자산명·날짜를 붙이지 않는다(LLM 사전학습 기억의 개입 차단).
- **트리거**: 새 생성·선별·튜닝 정책을 캠페인 기본값으로 채택하거나 그 개선을 주장하려 할 때, 또는 진단 경고가 반복될 때. 기본 1–2회의 작은 대표 replay. 모든 캠페인에 강제하지 않는다. 비용은 Model·Compute 예산에 예약한다.
- **한계**: 실제 시장 FDR을 보장하지 않는다. DGP 오지정 가능성이 있다.

| 증거 층위 | 답하는 질문 | 쓰임 | 쓰지 않는 곳 |
|---|---|---|---|
| 고정 전략 진단(§3.5) | 이 포지션의 정렬이 우연 대비 강한가 | Card 진단, 경고 | 승격·기각·배분 |
| Full-pipeline replay(§3.5b) | 이 절차가 노이즈에서 후보를 얼마나 만드나, 신호를 찾나 | 생성·선별 정책 채택 판단 | 개별 후보 판정 |
| Prospective 시장 증거(03 §6.3, 04 §4) | 동결 후 실제 시장에서 유지되는가 | Stage 5, Export | — |

### 3.6 Refinement·변형 예산 (V4.3.1 수정, H03·D-13)
- **refinement 상한은 hypothesis root 단위**다. 기본값: root당 캠페인 내 Stage 1–2 refinement 2회(V4.1 Campaign Envelope 값을 복원; V4.3의 "Card version당 4회"를 대체).
- Card를 새 version으로 재생성해도 같은 root의 refinement로 계수한다. version 재생성으로 상한을 우회할 수 없다.
- Lesson에서 파생한 새 root는 `novelty_claim`에 새 정보(새 측정·행동·데이터·비용 변화)를 명시하고 Triage를 다시 거쳐야 하며, 캠페인 Search 예산에서 차감하고 parent 계보로 trial family에 연결된다.
- 등록 이후 같은 Card에 대한 EDA는 refinement로, 등록 이전 EDA는 discovery(Search 예산)로 계수한다.
- 모든 시도는 trials(N_raw/N_unique/N_hypothesis)에 남는다.

## 4. Learning Loop

### 4.1 Autopsy & Lesson
- Stage ≥2 도달 Card: 03 §6 Symmetric Autopsy 필수. Stage 0–1 종료 Card: 구조화된 짧은 Lesson.
```yaml
lesson_id: controller_assigned
learning_kind: MARKET|PROCEDURAL   # V4.3.1, H05
source_runs: [...]
type: CLOSED_SCOPE|NEAR_MISS|MECHANISM_EVIDENCE|CONTRADICTION|IMPL_DEFECT|DATA_GAP
hypothesis_version: ...
scope: {instruments_or_universe, horizon, data_window, data_version, cost_basis, representation, conditions}
failed_prediction: primary|auxiliary|both|none
failure_tags: [COST, ...]
supported_competing_explanation: CE1|null
next_test: ...
claim_type: dev_observation
status: ACTIVE|SUSPECT|SUPERSEDED|EXPIRED
expiry: {data_extension_months, cost_factsheet_change, structural_event}
```
- Verdict → Lesson:

| 판정 | Lesson |
|---|---|
| VALID, 적정 검정력, REFUTED_IN_SCOPE | CLOSED_SCOPE(해당 hypothesis version과 정확한 scope에만) |
| Stage 1 primary 통과 + Stage 3 COST/CAPACITY 실패 | NEAR_MISS |
| 보조예측 통과 + primary(순수익) 실패 | MECHANISM_EVIDENCE (+ NEAR_MISS 가능) |
| 동일 가설 다른 결과(자기 또는 peer) | CONTRADICTION |
| INVALID(코드·데이터 결함) | IMPL_DEFECT(PROCEDURAL) 또는 DATA_GAP |
| INCONCLUSIVE + UNDERPOWERED | Lesson 없음, scope는 OPEN |
| BLOCKED_DATA | DATA_GAP |

### 4.2 Research Map (결정론, V4.3.1 수정, F03)
- **판정은 셀이 아니라 (hypothesis_version, scope)에 귀속한다.** scope는 정확한 튜플(종목/유니버스, horizon, 데이터 창·버전, 비용 기준, representation, 조건)이다. 반증된 scope의 합집합이나 교차 조합으로 확장하지 않는다. 결과는 `scope_verdicts`에 저장한다.
- 셀 키: `silo × mechanism_family × data_category × horizon_bucket × representation`(Finding Alphas Triple-Axis Plan의 확장 좌표). `mechanism_family`는 `policies/mechanism_families.yaml` 통제 어휘.
- **셀 라벨은 여러 scope verdict의 요약이며 연구 금지 상태가 아니다.** 라벨은 우선순위 조정에만 쓴다.

| 라벨 | 조건 | 효과 |
|---|---|---|
| UNEXPLORED | 실행 Card 없음 | RANDOM 슬롯 후보 |
| OPEN | Card 실행됨, 결론 없음(검정력 부족 포함) | — |
| HAS_CLOSED_SCOPES | 적정 검정력의 CLOSED_SCOPE ≥1 | 같은 scope·같은 spec만 EXACT_DUPLICATE 재사용. 새 측정·행동·정보 Card는 정상 진행 |
| NEAR_MISS | Stage 1 통과 + Stage 3 COST/CAPACITY | R06 공급 |
| ACTIVE_CANDIDATE | Stage 3 통과 후보 존재 | — |
| CROWDED | 최근 Cycle 유사 링크 비율 > 임계(기본 50%) | 우선순위 −1. R05·R06·RANDOM·replication·독립 구현에는 미적용 |
| BLOCKED | 데이터·실행 불가 | BLOCKED_DATA는 data_opportunities로 |

- Closed scope의 reopen: 데이터 버전 확장(기본 ≥6개월 신규), 비용 Factsheet 변경, 구조 변화 이벤트(O12) 등록, Reopen Audit 불일치.
- **SUSPECT 전파**: 근거 run이 INVALID로 재판정되면 그 run을 제외하고 scope verdict·셀 라벨·lesson·atom `transfer_status`·하위 파생 Card를 재계산하고 `SUSPECT`를 표시한다. peer supersedes event도 같다.
- Fresh 모드 context에는 Map의 성과 요약을 넣지 않을 수 있다. 중복·링크 판정은 생성 이후 Triage에서 별도 수행한다(H04).
- 상태 이력은 append-only. LLM은 라벨·verdict를 쓰지 않는다.

### 4.3 Process Statistics
- 단위: `(route, operator, model_manifest, skill_version, context_mode)`, 캠페인별.
- 지표: 생성 Card 수, 유효 Card 비율, Triage 통과율, EDA 요청·거부·셀 수, Stage 1·2·3 통과율, same-spec 진단 통과율(real/placebo, **서술 지표**), 유사 링크·EXACT_DUPLICATE 비율, 비용(tokens·$·compute), 구현 결함률.
- arm당 Card < 30이면 `INSUFFICIENT`.
- 용도: §3.3 배분 조정(Dev 내), 순차 Meta-Research(06 §6, 07 §4), Director 보고. 개별 후보 판정과 증거 보고에는 쓰지 않는다. **Stage 4/5·prospective·Zone B 결과는 이 통계에 들어오지 않는다**(P18).

### 4.4 GENERATE의 기억 사용 (04 Memory Dial, 11 §8 Context Compiler)
- 슬롯별 context pack(토큰 상한 내): 관련 셀 요약, notable observations·EDA 해석, 관련 atom(FTS5), "같은 scope 반복 금지" 목록(CLOSED_SCOPE의 정확한 scope), Near-miss 항목.
- Fresh 모드는 peer 결과·이전 성과와 **그 성과에서 파생된 우선순위·Map 요약·skill**(provenance로 판별)을 제외한다. 이미 노출된 사람·모델을 다시 독립화했다고 주장하지 않는다.
- context pack ID와 실제 입력 hash는 Card의 `context_snapshot_id`로 남는다.

### 4.5 Market learning과 Procedural learning의 분리 (V4.3.1, H05)
- **Market learning**: Dev 관측·lesson·scope verdict·atom 상태. 다음 Card의 재료가 된다. 적응적 탐색으로 기록한다.
- **Procedural learning**: 스키마 오류, 시계·단위 오류, tool 오용, 인계 누락, 코드-명세 불일치, 토큰·지연 비용. 같은 `IMPL_DEFECT` 태그 3회 이상(기본값) 또는 캠페인 종료 `PROCEDURAL_RETROSPECTIVE` → `skill_proposals` → 고정 fixture 비교 → 인간 승인 → **다음 캠페인부터** version pin → rollback 가능.
- 금지: Stage 4/5·prospective·Zone B 결과, Shadow·LIVE 진출 여부를 prompt·skill·router 개선 입력으로 쓰는 것. Dev 성과 기반 개선은 허용하되 적응적 탐색으로 기록하고, 개선 효과는 별도 증거(fixture·replay·동결 이후 미래)로 확인한다. skill은 검정·비용·holdout·위험·승격 정책을 바꿀 수 없다(04 §2).

### 4.6 Reopen Audit
- 캠페인당 1슬롯: 무작위 closed scope의 최우수 과거 Card를 **독립 구현**(다른 모델 또는 Fresh 컨텍스트)으로 재실행. 결과가 다르면 CONTRADICTION lesson을 만들고 원 run을 감사한다.

### 4.7 왜 1,001번째 연구가 나아질 수 있는가 (정보 흐름)
1. EXACT_DUPLICATE 재사용과 정확한 scope 단위의 closed 기록이 같은 실험의 재실행을 줄인다. 같은 셀이라도 새 측정·행동·정보는 막지 않는다.
2. NEAR_MISS는 신호는 확인됐으나 수익화되지 않은 후보를 R06의 출발점으로 공급한다.
3. MECHANISM_EVIDENCE는 다른 시장·표현으로의 이전(R04) 후보를 만든다.
4. Stage 2 생존/비용과 중복률이 캠페인 간 슬롯 배분을 조정한다(Dev 내 배분, 증거 아님).
5. Procedural learning이 구현 오류율을 낮춘다.
6. SUSPECT 전파·Reopen Audit가 잘못된 지식의 재강화를 줄인다.
7. 생성·선별 정책을 바꿀 때는 full-pipeline replay로 오발견 경향을 점검한다.
- 효과 크기는 미검증이다.

## 5. 레코드 (MVP SQLite, 11개 테이블군)
`mandates, cycle_plans, observations(+eda_requests, eda_queries), cards, runs(attempts), trials, verdicts(+scope_verdicts), exposures(+artifact_refs), lessons, map_cells(+history), budgets(+reservations, prompt_jobs)`. process stats는 view. 나머지 05 §3 record는 해당 기능 활성 시 추가한다.

## 6. Acceptance Tests (정의된 테스트 집합, 완전성 증명 아님)
- 같은 입력·seed에서 Controller의 `cycle_plan`이 동일하다.
- Card validator가 status·provenance·falsifier·최소 거래 표현 누락을 거부하고, UNRESOLVED Card는 통과시킨다.
- **[F02]** 패널에 없는 새 관측 쿼리가 정상 실행된다. 허용 기간 밖 쿼리는 거부된다. EDA 상한 도달 시 루프가 종료된다. 거부·실패 쿼리도 trial·exposure로 기록된다.
- **[F01]** 노이즈 데이터에서 많은 후보 중 winner를 튜닝·선택하면 same-spec placebo는 유의하게 나오지만 full-pipeline null replay는 그 선택 절차를 포함해 오발견을 드러냄을 보이는 fixture. 진단 통과율 차이만으로는 어떤 promotion도 일어나지 않는다. 내생 포지션 전략에서 `NOT_APPLICABLE`이 반환된다.
- **[F03]** 같은 셀에서 A·B가 REFUTED된 뒤 새 측정 방식 C가 정상 실행된다. EXACT_DUPLICATE는 cache hit로 처리되고 시도·노출이 기록된다. 독립 구현 replication은 허용된다. INVALID 재판정 시 SUSPECT가 전파된다.
- **[F04]** 전체 변동이 작아도 특정 이벤트 edge가 큰 합성 예시가 탐색으로 진행된다. carry Card에 무조건부 가격 변동 비율이 적용되지 않는다. 비용 항목이 누락된 후보는 Stage 3을 통과하지 못한다.
- **[H03]** Card version 재생성으로 root refinement 상한을 넘는 시도가 거부된다.
- Budget 예약·throttle(01 §2)이 예산 종류별로 동작한다.
