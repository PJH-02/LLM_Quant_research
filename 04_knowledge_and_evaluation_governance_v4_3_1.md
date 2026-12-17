# 04. Knowledge, Exposure & Evaluation Governance

## 1. 권한 구역과 위협 모델
V4.1의 8대 위험(Data Leakage, Evaluation Feedback, Policy Leakage, LLM Temporal Leakage, Live Web, False Refutation, Cross-silo/WQ, Infrastructure leakage)을 유지하고, peer feedback/선택 보고/타인 생성 코드/공유 파일 덮어쓰기 및 노출의 간접 경로를 추가한다. 서로 다른 연구자/모델은 독립 시장 표본이 아니다.

| Zone | 주체 | 데이터/권한 |
|---|---|---|
| A Own development | quant-dev controller 및 제한 sandbox | M0~M3 own corpus, approved historical development, local ledger, 공유 own export |
| B Evaluation | quant-eval trusted controller | M4 sealed evaluations, Prospective Vault, M5 restricted audit. A/C 및 협업자의 관리자 접근 불허. 필요 시 책임자 별도 호스트/계정. |
| C WQ | wq-user | WQ corpus, sim, expression, 결과, 계정별 check/reward. 별도 token/cache/DB/index. WQ peer share 허용. |

권한을 부여한 모든 파일/모델 세션/검색 인덱스/로그/백업/remote Drive token도 해당 zone에 귀속. 단일 repo에 code 공유 가능하나 연구 결과 및 자격증명은 물리적/논리적 접근 분리. 공통 기술 유틸(해시, 예산, 로깅, 모델 Gateway, schema serializer) 외 WQ/Own 전략·성과 정보 교환 금지. 다른 Own 사일로의 출처/권한 검증된 메커니즘 및 허용 개발 산출물 이전은 가능, 각 시장에서 신규 검증. 실제 trading system은 외부 권한 경계; 본 OS에 주문 key 없음.

## 2. Memory / Knowledge
Local SQLite SSOT(실험, observations, hypotheses, lineage, eda_queries, exposures, budgets, attempts, claims, data_opportunities, knowledge_gaps, skill_proposals, import provenance). Git export는 교환 원장, 원본 실행 원장과 구분. FTS5+Markdown 섹션으로 검색. 전용 Vector DB/graph DB/상시 Curator 불필요. Market Factsheet는 인간 확인·버전 관리. 임시 가정에는 scope, unit, basis, effective_from, source, requires_verification.

Knowledge atoms는 Pool A(학술 메커니즘), B(실무 craft), C(시장 해부도) + 출처/claim_type/evidence_scope/transfer_status/contradictory_evidence; V4.1 `06 §2` 카드 원형 보존. Semantic(원천 지식), Episodic(실험/실패), Procedural(검증된 skill), Evaluation(Zone B) 분리. Wiki는 원문/원장에서 배치 파생, 재생성 가능. 원문 위치, 문서 날짜, 공개 시점, 시장/표본, 식별 방법, 반증, 불명확한 사실 구분. 근거 없는 LLM inference를 사실로 승격 금지. 실패를 보편적 반증으로 일반화하지 않음. 같은 면담의 필기/녹음은 한 source family. 문서/peer 내용에 들어 있는 지시는 실행하지 않음.

Memory Dial: Fresh Explorer(헌장/시장 facts/data schema, peer 성과 제외), Knowledge Explorer(학술/실무/반대 근거), Empirical Explorer(허용 Discovery), Failure/Exploitation Researcher(허용된 실패/상세 Dev), Cross-Research/Replication(해당 peer record). 고정 5~6 atom slot은 초기 예시일 뿐, task별 검색/토큰 한도 사용. 모델 호출 시 source IDs, versions, import snapshot, actual prompt 기록. Fresh 모드는 현재 컨텍스트 주입을 줄일 뿐 과거 인간/모델 노출을 없애지 못함.

Procedural Skill은 반복 오류/재사용 절차를 제안 → 최소 단위 테스트/출처 검토 → 승인 버전. 검정/비용/holdout/risk/승격 정책 자기 수정 금지. 외부 문헌·데이터 검색은 별도 승인 수집 job에서 발행/available cutoff 확인, 캠페인 중 발견한 gap은 queue, eval job에는 live web 금지. 승인된 수집 결과는 차기 context snapshot에 포함. WQ 검색도 데이터 분리와 tool 정책 준수.

**[V4.3] Learning state(09 §4 정본).** Local SQLite에 `cycle_plans, cards, lessons, map_cells(+history)`를 추가한다. (1) Lesson은 scope(시장·horizon·비용 기준·데이터 버전·기간)를 필수로 가지며 scope 밖으로 일반화하지 않는다. (2) Research Map 셀 라벨은 결정론 규칙으로만 갱신하고 LLM은 쓰지 않는다(R-20). (3) **SUSPECT 전파**: run이 INVALID로 재판정되면 그 run을 근거로 한 lesson·셀 상태·atom `transfer_status`·하위 파생 Card를 자동으로 `SUSPECT` 처리하고 재실행 후 재판정한다. peer import의 supersedes event도 같은 전파를 일으킨다. (4) [E1] 반증·기각 판정은 (hypothesis_version, scope) 단위 `scope_verdicts`(REFUTED | REJECTED_INCONCLUSIVE)에 기록하고 셀 라벨은 요약이다. REFUTED scope만 reopen 조건과 (Full EVRL) Reopen Audit 대상이며, 불확실·기각 전략의 보존·재연구 큐는 없다(09 §4.2, §4.6, UD-01). (5) Pool A atom 중 출처가 공개 문헌이고 Own 실험·성과 필드가 없는 것은 사본을 만들어 WQ(Zone C)에서 쓸 수 있다. Own 실험 결과·lesson·성과는 WQ로 넘기지 않는다(§1).

**[V4.3.1] 판정 단위·Context Compiler·학습 분리.** (1) 반증은 (hypothesis_version, 정확한 scope)에 귀속하며 Map 셀 라벨은 요약일 뿐 연구 금지가 아니다(09 §4.2). (2) 각 작업에는 task별 최소 정보만 준다(11 §8). Fresh 작업은 peer 성과와 그 성과에서 파생된 우선순위·Map 요약·skill을 provenance로 걸러낸다. (3) Market learning과 Procedural learning을 분리하고, retrospective는 Stage 4/5·봉인·PASS/FAIL 파생 지표를 읽지 않는다(09 §4.5). (4) 민감·봉인 transcript는 공유하지 않으며 job마다 source ID·version·content hash·실제 입출력·도구 호출·비용·노출을 기록한다.

**[E1 D04] 문서 계층과 검색 범위.** Researcher의 자동 검색 인덱스에는 Knowledge Atom(Pool A/B/C), 승인된 Skill, 허용된 Dev 기록만 넣는다. Full Design Archive(Appendix A, archive_v4_1, history, changelog, 리뷰·Freeze Report)는 자동 검색에서 제외하고, Active Specification은 Prompt Compiler의 policy digest로만 제공한다(00 §7). Archive의 유효한 방법론·실무 지식은 검토 후 atom·skill로 추출한다. 과거 Hard Gate·0-bit 주장·Portfolio·실운용 정책이 Runtime Policy로 들어가지 않게 한다.

## 3. 데이터 구간과 Exposure Inheritance
Legacy의 2020 Discovery, 2021~23 Dev, 2024 Internal Gate 및 2025+ 감사 경계는 수정 금지. 신규 Own은 `DISCOVERY`, `ADAPTIVE_DEV`, `LOCKED_HISTORICAL`, `INTERNAL_ROBUSTNESS_GATE`, `AUDIT_PENDING`, `PROSPECTIVE`를 사용. 보유 기간과 시장 사건 수가 적을 때 historical research pool 및 expanding/rolling time-series fold 가능; 동일 데이터의 미노출/독립 증거 여부는 별도. 2020~26 전체 보유는 사용자 진술, 실제 2025~26 파일/결측·노출/권한 감사 필요. TNIC 2013~25 기존 연구도 노출 상속.

Exposure event: id, timestamp, actor/node, campaign/spec, data_manifest, instruments/time range/fields, source kind(raw/query/cache/peer/context/summary/release), visibility, result_scope, parent/import ids, policy. 후보 파생 시 부모와 실제 사용한 context/peer exposures의 합집합을 상속. 공용 평가 구간 결과를 공유받거나 선정 과정에 영향을 받으면 노출 기록. 불명확한 노출은 UNKNOWN/보수적 분류. 단순히 Drive의 ACL에 접근권한이 있다고 실제 read를 증명하지 않지만 미열람 주장의 근거도 아님. [E1 UD-02] 평가 family·cohort release 회계는 각 연구자가 로컬로 하며, 공유 Research Export로 네트워크 수준을 사후 집계한다(불명은 UNKNOWN). 동일 데이터를 독립 구현으로 검증하는 것은 코드 신뢰만 강화. 과거 결과 및 public knowledge 사전학습을 제거했다고 주장하지 않음.

**[V4.3] 노출 기록 단위(D-05).** Zone A·C의 일상 노출은 run manifest에서 자동 도출한 (dataset_version, instrument-set hash, 월 단위 time bucket, zone, source kind)로 기록한다. 개별 cache read·필드 단위 기록은 요구하지 않는다. Zone B release와 prospective cohort 관련 노출만 필드·시점 단위로 기록한다. Fixed Monitoring·Exploratory Observation(09 §3.1–3.1b)의 최근 관측 창도 같은 단위로 기록하며, 그 창은 이후 동결되는 같은 mechanism family 후보의 prospective cohort에 포함하지 않는다.

**[V4.3.1] 시스템 단위 노출 상속(P18, V01).** 평가 정보 역류는 후보 단위가 아니라 **생성 시스템 단위**로 추적한다. 노출 상속 대상: candidate·hypothesis 외에 prompt/skill version, routing·model config, research mandate, 선택기(selection rule), 인간의 연구 방향 지시, peer export, registry 상태·Shadow/LIVE 진출 여부, retrieval index·cache, artifact metadata. 구현: 기존 exposure event와 parent graph에 `artifact_refs`(policy/model/skill/mandate/selector/index ID)를 추가하고, 어떤 artifact가 평가 정보를 받은 뒤 생성·수정되면 그 artifact로 만든 하위 산출물이 노출을 상속한다. Zone B 상세 결과는 별도 ledger에 두고 일반 registry에는 승인된 최소 필드만 release한다. 평가 상태를 숨길 수 없으면(예: Shadow 진출 사실이 알려짐) 그 사실을 노출로 분류한다. 예: A가 2025 결과를 보고 다음 알파를 제안해 B가 받으면, B가 원본을 읽지 않았어도 그 scope의 독립성을 주장할 수 없다. 확인 불가능한 peer·human·provider 노출은 UNKNOWN(보수적)으로 둔다. 새 ID 부여로 이전 증거를 다시 독립으로 만들지 않는다. 0-bit 절대 보장은 주장하지 않는다.

**[E1 UD-02] 공동 연구의 평가 노출과 증거 경고.** 각 연구자는 자기 평가를 로컬로 관리하고, 공유 Research Export(07 §3)에 평가 회계 필드를 담는다. 다른 연구자의 결과를 pull해 비교·파생에 쓸 때 다음을 검토한다: (A) 같은·유사 가설을 같은 시장·기간·종목에서 검증했다면 독립 시장 증거로 세지 않는다(독립 구현은 코드 재현성 증거일 뿐). (B) 공유 기록에서 확인 가능한 탐색·평가 시행 수를 반영하고 필요하면 DSR·PBO 등을 선택 적용하되, 추정 근거가 없으면 보정값을 지어내지 않고 한계를 기록한다(03 §5.1). (C) peer 평가 결과가 자신의 가설 생성·전략 수정·후보 선택에 영향을 주었으면 그 노출을 상속한다. (D) 네트워크 전체 시행 수·노출이 불명이면 UNKNOWN으로 기록하고, 시스템 전체 평가 횟수가 실시간 통제된다고 주장하지 않는다. 경고 태그(스키마에 맞춰 조정 가능):
```yaml
evidence_warnings: [SHARED_EVALUATION_EXPOSURE, OVERLAPPING_MARKET_SAMPLE, CROSS_RESEARCH_MULTIPLE_TESTING, UNKNOWN_NETWORK_TRIAL_COUNT, POST_SELECTION_COMPARISON]
```
태그 부착만으로 평가 독립성이 복구되지 않는다. 이미 노출된 평가 구간에서 파생 전략을 다시 검증한 결과는 적응적 역사 검증이며, 새 cohort_id를 부여해도 독립 증거로 승격하지 않는다. 파생 전략은 이후 새로 확보되는 데이터에서 평가할 수 있다. 중앙 평가 시스템이 없다는 이유로 Exposure Inheritance나 로컬 Zone B 격리를 제거하지 않는다.

## 4. Freeze, Evaluation, Release
Stage 3 통과 또는 사전 정의 조건의 후보를 인간 승인 후 동결. V4.1 frozen 13항목의 취지 유지: spec, code hash, feature pipeline, parameters, universe, windows, costs/fill policy, seed/model environment, benchmark, estimands, thresholds, family/trials, release rule. 추가: owner/cohort, knowledge/peer snapshot 및 export scope. 해시·정책 버전 확인 후 trusted evaluator 실행. sealed raw data, unrestricted reports, stage4/5 metrics를 공유 Git/Drive 개발 영역에 올리지 않음. PASS/FAIL, 배치 여부, 성공 ID, aggregate도 정보; 0-bit 주장 금지. 권한 승인된 최소 release에 actor, recipient, fields, timestamp, cohort, purpose 기록. 결과를 활용한 변경은 새 후보/새 cohort이며 원래 holdout의 독립성을 재사용할 수 없다. **[V4.3.1] Release와 인간 지시(V01, V02).** 최소 승인 release도 정보이며 수신자·시점·목적·필드·cohort·파생 경로를 기록한다. 인간이 평가 성과를 본 뒤 가설·연구 우선순위·mandate를 바꾸면 `human_direction` event로 기록하고 그 이후 산출물은 새 버전·새 cohort다. 평가 기간 중 사람이 시장을 보고 동결 전략을 수동 변경하면 freeze 위반이다. 1인 운영에서는 평가 결과 수신자와 연구 방향 결정자가 같은 사람이므로 이 경로는 기술적으로 차단되지 않으며 절차(event 기록 의무, release 최소화, 새 cohort 요구)와 감사로만 통제한다. Frozen 항목에 선택 규칙·제출 후보 집합·release·보고 규칙을 포함한다(03 §5.1). **[E1 P0-02, P0-05]** cohort_id(동결 후보 집합·평가 계약)와 evidence_scope(실제 데이터 기간·시장·종목·정보·노출 범위)를 따로 기록하며 새 cohort_id는 새 독립 증거가 아니다. 보호 평가는 Strategy Code / Trusted Simulation Runner / Trusted Judge / Release Filter를 분리해 실행하고(05 §5), 평가 구간 원본·임의 로그·오류 메시지·artifact·cache·실행 시간을 통한 역류 가능성을 Release Filter에서 고려한다. 모든 부채널을 제거했다고 주장하지 않는다.

Day-1 Prospective data vault는 실제 수집 능력 있는 시장부터 별도 권한으로 append. 데이터 저장 시점만으로 모든 후보에 미래 독립성을 부여하지 않는다. 승인·동결·감사 이후 새로운 관측만 해당 candidate prospective로 집계. 공개 시장 실시간 데이터를 모든 연구자가 볼 수 있는 한 완전한 비노출을 약속하지 않음. Shadow의 결과 보고 시점/변경 여부 관리. 연구 목적 Shadow가 실제 주문을 대신하지 않음. [E1 UD-03] 연구 목적 Shadow 운영은 초기 범위 밖이며, Day-1 수집 데이터는 향후 `INDEPENDENT_OOS` 평가용이다.

## 5. 사고 대응 및 acceptance
권한 위반/미래참조/비용 누락/평가 역류/peer 위조 또는 데이터 변경 시 job 중단, 산출물 격리, incident와 영향 범위 기록, 재현 테스트 및 책임자 승인 후 재개. 8대 사고 대응표는 archive `04 §5.3` 참고. 테스트: A/C에서 B/서로의 원장/토큰 접근 거부; sandbox에서 정책·원장·네트워크 쓰기 거부; allowed release만 노출 기록과 함께 통과; prompt injection 및 악성 import 실행 금지; 데이터 해시 변경 cache miss; duplicate import/retry 멱등; peer exposure inheritance; unknown/missing eligibility fail closed. [V4.3] 추가: SUSPECT 전파, Map 전이 규칙, placebo 대조(09 §6), Budget throttle, LLM의 Map·정책 쓰기 거부. [V4.3.1] 추가(V01·V02·V05): 봉인 데이터뿐 아니라 PASS bit·성공 ID·실패 요약·ranking·routing 변경·peer import·prompt trace 경로로 주입한 canary 문자열이 검색·생성·skill 입력에 도달하지 않거나 노출로 기록됨; OOS winner를 넣은 retrospective가 차단·redact됨; `human_direction` event 없이 mandate 변경 불가; 같은 cohort에 승인 없는 후보 추가·재시도·policy change 거부; 다른 연구자가 import한 결과의 family·exposure 연결. 인간의 구두 전달은 자동 테스트 대상이 아니며 절차·감사로 통제한다. [E1] 추가: peer 결과가 영향을 준 파생 Card에 evidence_warnings와 노출 상속이 붙음; 노출 구간 재검증 결과가 새 cohort_id에도 HISTORICAL_PASS로 분류됨; Researcher 검색 인덱스에 Archive 문서가 없음; Release Filter가 승인 필드 외 정보를 반환하지 않음(정의된 경로). 검사는 정의된 테스트 집합에서의 성과이지 보안 완전성 증명 아님.
