# 09. Research Cycle & Learning Loop — 실행 루프 정본 (V4.3 신설)

## 0. 지위와 범위
- 본 문서는 06(공격 카탈로그), 03(Own Judge), 04(지식·노출), 05(상태머신·인프라)를 **하나의 실행 순서와 입출력 규칙**으로 묶는 정본이다. 실행 순서·입출력·학습 갱신 규칙은 본 문서가 우선하고, 검정·비용·승격·노출 기준은 01/03/04가 우선한다.
- 대상은 Own 연구(Zone A)다. WQ 사이클은 `06 §8`.
- 본 문서의 모든 수치(K, 슬롯 수, 임계값 등)는 **운영 기본값(미실측)** 이다. Campaign Mandate에서 시작 전에 사전등록으로 바꿀 수 있고, 캠페인 실행 중에는 바꾸지 않는다.
- LLM은 Card 작성·코드 구현·리뷰·Lesson 문장화만 수행한다. **슬롯 배분, Triage 순위, Map 셀 상태, 프로세스 통계는 결정론적 코드가 계산**한다(R-20).

## 1. 단위
- `Campaign`(01 §2 Mandate) ⊃ `Cycle`(1회 반복) ⊃ `Card batch` ⊃ `Run`(attempt 포함).
- Cycle 종료: batch의 모든 Card가 verdict, `DEFERRED`, `BLOCKED_*`, `DUPLICATE` 중 하나에 도달하고 UPDATE(§4.2)가 끝난 시점.
- Campaign 종료: 예산 hard limit, mandate 만료, 사전등록 stop condition. 연속 경제적 실패 자체는 종료 사유가 아니다(R-04). 단, **2개 연속 Cycle에서 process yield gap(§3.5) ≤ 0** 이면 Director 보고를 자동 생성한다(중단은 인간 결정).

## 2. 사이클 단계
| # | 단계 | 입력 | 처리 주체 | 출력(레코드) | 상태 |
|---|---|---|---|---|---|
| 1 | ORIENT | Research Map, Near-miss 큐, open contradictions, 직전 Observation, 예산 잔량, process stats | 결정론 Controller | `cycle_plan`(슬롯 배분, 슬롯별 context pack ID) | — |
| 2 | OBSERVE | 허용 데이터 구간, `policies/observation_panels.yaml` | 결정론 Scan(§3.1) | `observations`, `eda_queries`, `exposures` | — |
| 3 | GENERATE | 슬롯별 context pack | Researcher(LLM) × 슬롯별 독립 샘플 | `cards`(§3.2) | PROPOSED |
| 4 | TRIAGE | cards, ledger, Map, Factsheet, capabilities | 결정론 + 저비용 Reviewer 코멘트 | 우선순위·게이트 결과 | TRIAGED / BLOCKED_* / DUPLICATE / DEFERRED(COST) |
| 5 | REGISTER | 03 §2 사전등록 필드 | Controller | lock 레코드, spec_hash | REGISTERED |
| 6 | IMPLEMENT | spec | Engineer(LLM) in Sandbox Tier A, Code-to-Claim 검사 | code hash | IMPLEMENTED |
| 7 | TEST | Stage 0–3, MVS(03 §2.1), placebo(§3.5) | 결정론 Judge | `runs`, `trials`, `verdicts` | RUNNING → DIAGNOSED |
| 8 | AUTOPSY | verdict, trades | Reviewer(LLM, 구현자와 다른 컨텍스트) + 결정론 표 | `lessons`(§4.1) | — |
| 9 | UPDATE | verdicts, lessons | 결정론 규칙(§4.2–4.3) | `map_cells` 이력, process stats | — |

상태·판정 매핑은 `03 §6.2`가 정본이다.

## 3. 세부 규칙

### 3.1 Market Observation Scan (결정론, LLM 없음)
목적: AI가 "질문을 만드는 재료"를 상시 공급받게 한다. 실무자의 일상적 교차자산 관찰(퀀트선만 Q15)을 기계적 패널로 대체한다. 관측은 증거가 아니라 Card 작성 재료다.

- 패널 정의는 `policies/observation_panels.yaml`(버전 관리): `name, instruments, transform, window, statistic, notable_rule`.
- **Crypto 초기 패널(기본값, 데이터 보유 범위 내에서만 활성)**

| ID | 패널 | 통계 |
|---|---|---|
| P1 | 세션·시계 분해 | 시간대(UTC)별·요일별·funding 정산 전후 수익/변동성. 정산 시각은 Factsheet 확인값 사용 |
| P2 | 횡단면 분산 | 메이저 대비 알트 베타 잔차의 분산·순위 변화 |
| P3 | 상관·베타 붕괴 | 알트 vs BTC/ETH rolling 상관·베타의 변화 z |
| P4 | Missing Response | BTC 대형 변동 구간에서 β 기대 대비 반응 부족 종목 |
| P5 | Funding/Basis/OI 극단 | 데이터 보유 시 |
| P6 | 청산 proxy | range·거래량 급증 + 이후 반전 |
| P7 | 변동성 레짐 전이 | realized vol 분위 전이 |
| P8 | **Cost-to-Move** | horizon h ∈ {5m,15m,1h,4h,1d}의 |r_h| 중앙값·p75 ÷ 비관 왕복비용 |
| P9 | Lead-lag | 메이저–대형 알트 교차상관(lag별) |
| P10 | 상장·상폐 이벤트 | PIT 데이터 보유 시 |

- **Korea 패널(Korea ACTIVE 시)**: overnight/intraday 분해, 09:00 USDKRW 갭 조건부 intraday 수익, 세션 시계 창(06 B14), KTB–KOSPI–USD rolling 상관 붕괴, 나스닥 베타 대비 갭, 레버리지 ETF 종가 수급 proxy.
- 데이터 구간: mandate가 허용한 `DISCOVERY`/`ADAPTIVE_DEV` 구간 + **최근 관측 창**(동일 mechanism family의 동결 후보 prospective cohort로 지정되지 않은 최근 W일). 노출은 04 §3 단위로 기록한다.
- `notable_rule`: 패널별 |z| 상위 k개(기본 k=3). 이 선택 규칙 자체를 `eda_queries.selection_rule`에 기록하고, `evaluated_cells = 패널×종목×창`, `visible_cells = notable 개수`를 남긴다(06 §4.1).
- 출력은 숫자와 notable 플래그뿐이다. 해석과 경쟁설명은 GENERATE 단계의 Card에서 작성한다.

### 3.2 Hypothesis Card (Own) — 필수 스키마
```yaml
card_id: C-<campaign>-<cycle>-<n>
version: 1
parents: []                    # 파생 시 부모 card/lesson
campaign_id: ...
cycle_id: ...
slot: R01|R02|R03|R04|R05|R06|RANDOM
operators: [O03, B10]          # 06 §2.3, §3.2 태그
model_manifest_id: ...
sample_id: ...                 # 반복 샘플 식별
context_snapshot_id: ...       # 실제 투입한 atom/observation/lesson ID
map_cell: {silo, mechanism_family, data_category, horizon_bucket, representation}
silo: CR
profiles: [A1]
entry_mode: DATA_DRIVEN|KNOWLEDGE_DRIVEN|CONSTRAINT_DRIVEN
lane: L1
representation: TargetPositionPolicy|OrderEventPolicy|MultiLegPolicy
mechanism: {actor: [], constraint: [], trigger: [], behavior: [], transmission: [], failure_conditions: []}
return_source: {type, compensation_for: [], why_edge_may_persist: []}
proxy_binding: [{variable, binding: DIRECT|INDIRECT_PROXY|STRETCH}]
primary_estimand: {target, horizon, direction, null, metric}
auxiliary_predictions:         # 최소 1개 (P16)
  - {observable, expected, distinguishes_from: CE2}
competing_explanations:        # 최소 2개, 그중 1개는 비메커니즘(위험프리미엄·미시구조·데이터 artifact)
  - {id: CE1, text}
  - {id: CE2, text}
falsification: ...
cost_to_move: {expected_gross_edge_bp_per_trade, trades_per_day, pessimistic_roundtrip_bp, ratio}
data_requirements: [{dataset, fields, availability_status}]
activation_regime: ALWAYS_ON|CONDITIONAL_STRESS|EVENT_WINDOW
complexity: C0
novelty_claim: {differs_from_cells: [], new_information: ...}
budget_estimate: {compute, tokens}
```
- **보조예측(Mechanism Fingerprint)**: 수익률 외에 메커니즘이 참이면 관측되어야 하고 경쟁설명 중 최소 하나와 다른 결과를 내는 2차 함의. 예: "강제청산 반전"이면 반전이 OI 급감·고레버리지 종목에 집중되어야 하고, 단순 평균회귀(CE)라면 그런 집중이 없어야 한다.
- 스키마 검증 실패 Card는 `INVALID_CARD`로 기록한다. 생성 시도로는 계수하되 가설 시행(N_hypothesis)으로는 계수하지 않는다.
- 06 §1의 "이야기나 단순성만으로 기각 금지"는 유지된다. 보조예측은 기각 사유가 아니라 **증거 수준을 높이는 시험 대상**이다(§3.4 우선순위, 03 §2 Stage 1).

### 3.3 슬롯 배분 (Cycle당 기본 K=12)
| 슬롯 | 경로 | 기본 수 | context pack | 대상 없을 때 |
|---|---|---|---|---|
| R01 | Observation-driven (Empirical-first) | 3 | notable observations | R03 |
| R02/R03 | Mechanism / Constraint-first | 3 | Pool A/C atoms, Factsheet | — |
| R04 | Analogy & Academic | 2 | 타 사일로·타 시장 Pool A, Academic 4축 | R03 |
| R06 | Failure / Near-miss | 2 | Near-miss 큐 상위, Autopsy lesson | R01 |
| R05 | Contradiction | 1 | open contradictions, 상관 붕괴 notable | R03 |
| RANDOM | Underexplored cell | 1 | 데이터가 있는 UNEXPLORED 셀 무작위 1개 | — |

- 슬롯 내 다양성: 같은 주 모델의 독립 샘플마다 context pack의 무작위 부분집합을 쓴다(seed 기록). 이것이 EVRL의 기본 다양성 원천이다(07 §1).
- **적응 규칙**: Cycle 내에서는 바꾸지 않는다. Campaign 종료 후 §4.3 process stats로 경로별 ±1 슬롯까지만 조정한다. RANDOM은 1로 고정, 나머지 경로는 최소 1. 조정 규칙은 mandate에 사전등록한다(라우팅 자체의 적응적 과적합 방지).

### 3.4 Triage (순서 고정)
1. 스키마 검증.
2. Hard gate(06 §1, §5): PIT·데이터 가용성, 권한·entitlement, 실행 capability(SimulatorCapabilities, 외부 실행 시스템 지원 시장), **지연 경쟁 edge → `BLOCKED_EXECUTION`**, **Cost-to-Move**: representation이 허용하는 모든 horizon에서 ratio < 1이면 `DEFERRED(COST)` + 권고 변환(horizon 확장·저회전·횡단면화) 기록. 기각이 아니다.
3. Dedupe: canonical spec/tag hash를 ledger·Map과 대조. 같은 셀·같은 scope·새 정보 없음 → `DUPLICATE`(실행 안 함, 기록). 의도적 재현은 `replication: true`로 별도 표시.
4. 우선순위 점수(각 0–2 정수 합): cost headroom, 보조예측의 시험 가능성(보유 데이터로), novelty(UNEXPLORED/OPEN 셀), 데이터 준비도, 정보가치(near-miss·contradiction 해소). 동점은 무작위. 상위 M개 실행(기본 M=6, compute 예산에 따름).
5. **Random Audit**: 컷오프 아래 Card 중 1개를 균등 추출해 실행, 선택확률 기록. **Disagreement Audit**: Reviewer 코멘트가 강한 우선을 주장했으나 점수가 낮은 Card가 있으면 1개 실행.
- Reviewer(저비용 모델)는 Code-to-Claim 실현 가능성과 경쟁설명 누락만 코멘트하고 점수를 쓰지 않는다.

### 3.5 Same-spec Placebo (프로세스 수준 오발견률)
- Stage 1에 진입한 모든 Card에 대해 **같은 구현 코드가 산출한 포지션**을 placebo 수익률과 결합해 동일 Stage 1 통계를 계산한다. LLM 추가 비용은 없다.
- 기본 placebo(표현별):
  - 시계열(A1/A4): 미래수익 시계열의 **circular shift**(offset ≥ lookback+horizon, 무작위). 시간대 계절성을 주장하는 Card는 offset을 1일의 배수가 아닌 값으로 제한한다.
  - 횡단면(A3): 날짜 내 **자산 라벨 순열**.
  - 방향성 일반: **block 부호 무작위화**(block ≥ horizon; 변동성 군집 보존).
- 기본 draw 수 S=50(포지션 재계산 없이 PnL만 재계산하므로 저비용).
- Card 수준 산출: 실제 통계의 placebo 분포 내 백분위 → verdict에 기록(판정 기준은 03 §2.1 사전등록값).
- 프로세스 수준 산출: `g = pass_rate(real) − pass_rate(placebo 1 draw/Card)`를 경로·모델·skill·context mode별로 계산(§4.3).
- 해석: g ≤ 0이면 생성기+파이프라인이 노이즈와 구별되지 않는다. 고비용 생성 확대의 근거로 쓸 수 없다.
- 한계: circular shift는 일부 장기 자기상관 구조를 보존한다. placebo 통과는 "노이즈 대비 우위 없음"의 증거일 뿐, 실데이터 통과가 경제적 실재의 증거는 아니다.

### 3.6 변형 예산
- Card version당 Stage 1–2 refinement 최대 R회(기본 4). 모든 refinement는 trials(N_raw/N_unique)로 계수한다.
- 초과 시 새 version(새 Card, parent 기록)으로 Triage를 다시 거친다.

## 4. Learning Loop

### 4.1 Autopsy & Lesson
- Stage ≥2 도달 Card: 03 §6 Symmetric Autopsy 필수. Stage 0–1 종료 Card: 구조화된 짧은 Lesson.
```yaml
lesson_id: L-...
source_runs: [...]
type: CLOSED_SCOPE|NEAR_MISS|MECHANISM_EVIDENCE|CONTRADICTION|IMPL_DEFECT|DATA_GAP
scope: {silo, instruments, horizon, cost_basis, data_version, period}
failed_prediction: primary|auxiliary|both|none
failure_tags: [COST, ...]
supported_competing_explanation: CE1|null
next_test: ...                 # 무엇이 결론을 바꾸는가
claim_type: dev_observation    # 04 §2 구분 유지
status: ACTIVE|SUSPECT|SUPERSEDED|EXPIRED
expiry: {data_extension_months, cost_factsheet_change, structural_event}
```
- Verdict → Lesson 유형 매핑:

| 판정 | Lesson |
|---|---|
| VALID, REFUTED_IN_SCOPE, 보조예측도 실패 | CLOSED_SCOPE |
| Stage 1 primary 통과 + Stage 3 COST/CAPACITY 실패 | NEAR_MISS |
| 보조예측 통과 + primary(순수익) 실패 | MECHANISM_EVIDENCE (+ NEAR_MISS 가능) |
| 동일 가설 다른 결과(자기 또는 peer) | CONTRADICTION |
| INVALID(코드·데이터 결함) | IMPL_DEFECT 또는 DATA_GAP |
| INCONCLUSIVE + UNDERPOWERED | Lesson 없음, Map은 OPEN 유지 |

### 4.2 Research Map (결정론)
- 셀 키: `silo × mechanism_family × data_category × horizon_bucket × representation`. Finding Alphas의 Triple-Axis Plan(Ideas&Datasets × Regions&Universes × Performance)을 확장한 좌표다. `mechanism_family`는 `policies/mechanism_families.yaml`의 통제 어휘를 쓰고, 신규 family는 승인된 제안으로만 추가한다.
- 셀 상태: `UNEXPLORED → OPEN → NEAR_MISS | ACTIVE_CANDIDATE | CLOSED_IN_SCOPE | SATURATED | BLOCKED`.
- 전이 규칙:

| 조건 | 전이 |
|---|---|
| 셀에서 Card 1개 이상 실행 | UNEXPLORED → OPEN |
| 서로 다른 메커니즘 인스턴스 Card 2개 이상이 적정 검정력으로 REFUTED_IN_SCOPE, NEAR_MISS 없음 | → CLOSED_IN_SCOPE (scope = 합집합) |
| Stage 1 통과 + Stage 3 COST/CAPACITY | → NEAR_MISS |
| Stage 3 통과 | → ACTIVE_CANDIDATE |
| 최근 Cycle의 해당 셀 DUPLICATE 비율 > 임계(기본 50%) | → SATURATED (생성 시 R05/R06 근거 필요) |
| 데이터 버전 확장(기본 ≥6개월 신규), 비용 Factsheet 변경, 구조 변화 이벤트(O12) 등록, Reopen Audit 불일치 | CLOSED_IN_SCOPE → OPEN |
| 근거 run이 INVALID 판정 | 해당 run을 제외하고 상태 재계산(**SUSPECT 전파**) |

- 상태 이력은 append-only로 저장한다. LLM은 셀 상태를 쓰지 않는다.

### 4.3 Process Statistics
- 단위: `(route, operator, model_manifest, skill_version, context_mode)`, 캠페인별.
- 지표: 생성 Card 수, 유효 Card 비율, Triage 통과율, Stage 1 통과율(real/placebo)과 gap g, Stage 3 통과율, DUPLICATE 비율, 비용(tokens·$·compute).
- arm당 Card < 30이면 `INSUFFICIENT`로 표시하고 슬롯 조정에 쓰지 않는다.
- 용도: 슬롯 조정(§3.3), 순차 Meta-Research(06 §6, 07 §4), Director 보고. 개별 후보 판정에는 쓰지 않는다.

### 4.4 GENERATE의 기억 사용 (04 Memory Dial 연결)
- 슬롯별 context pack(토큰 상한 내): 관련 셀 요약(OPEN/NEAR_MISS/CLOSED), notable observations, 관련 atom(FTS5), **"새 정보 없이는 반복 금지" 목록**(CLOSED_SCOPE lesson의 scope), Near-miss 항목.
- Fresh 모드는 peer 결과와 이전 결과를 제외한다(04 §2). context pack ID는 Card의 `context_snapshot_id`로 남는다.

### 4.5 Procedural Skill 개선
- 같은 `IMPL_DEFECT` 태그가 3회 이상(기본값) → `skill_proposals` 자동 생성 → 최소 단위 테스트 → 인간 승인 → 새 SkillVersion.
- 검정·비용·holdout·위험·승격 정책은 skill이 수정할 수 없다(04 §2).

### 4.6 Reopen Audit
- 캠페인당 1슬롯: 무작위 CLOSED_IN_SCOPE 셀의 최우수 과거 Card를 **독립 구현**(다른 모델 또는 Fresh 컨텍스트)으로 재실행. 결과가 다르면 CONTRADICTION lesson을 만들고 원 run을 감사한다.

### 4.7 왜 1,001번째 연구가 나아지는가 (정보 흐름 요약)
1. CLOSED_IN_SCOPE·DUPLICATE로 같은 셀·같은 scope의 재시도가 줄어 동일 예산의 탐색 커버리지가 넓어진다.
2. NEAR_MISS는 "실재 가능성이 확인됐으나 미수익화된 신호"를 R06 슬롯의 출발점으로 공급한다(표현·horizon·자산 변경).
3. MECHANISM_EVIDENCE는 다른 시장·표현으로의 이전(R04) 후보를 만든다.
4. 경로·모델별 gap g가 캠페인 간 슬롯을 이동시킨다(프로세스 학습).
5. IMPL_DEFECT 누적이 skill을 고쳐 구현 오류율을 낮춘다.
6. SUSPECT 전파와 Reopen Audit가 잘못된 지식의 재강화를 막는다.
- 효과 크기는 미검증이다. gap g와 yield/$의 추이로 측정한다.

## 5. 레코드 (MVP SQLite)
`mandates, cycle_plans, observations(+eda_queries), cards, runs(attempts), trials, verdicts, exposures, lessons, map_cells(+history), budgets(+llm_calls)` — 11개 테이블. process stats는 view로 계산한다. 나머지 05 §3 versioned record는 해당 기능 활성 시 추가한다.

## 6. Acceptance Tests
- 같은 입력·seed에서 Controller의 `cycle_plan`이 동일하다.
- Card validator가 보조예측·경쟁설명 누락을 거부한다.
- Placebo: 심은 신호가 있는 합성 데이터에서 real 통과·placebo 실패, 순수 노이즈에서 real/placebo 통과율이 허용오차 내에서 같다.
- Map 전이 규칙과 SUSPECT 전파 단위 테스트.
- Budget throttle(01 §2)이 80%/95%에서 동작한다.
- 위 검사는 정의된 테스트 집합에서의 결과일 뿐 완전성 증명이 아니다.
