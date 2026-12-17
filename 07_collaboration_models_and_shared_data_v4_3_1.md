# 07. Multi-Model, Overlapping Collaboration & Shared Data

## 1. Model Gateway / Skills
`Worker = researcher_id × role × model/config × skill/version × context_snapshot × mandate`. 초기 정적 routing table, cheap structured tasks→일반 research/code→난제/반증 고비용 escalation. 모델명은 설정값으로만 관리(사용자가 예시로 언급한 Claude Opus 5.5 medium, GPT-6.3 Astra, Gemini Neon의 실제 API/계정 제공 여부 미확인). 일반 벤치마크나 선호도로 강제 배치하지 않음. task별 provider/model ID, reasoning/tool settings, input/output hash, prompt/context version, capability, latency, cost/quota, data access/retention/permissions, status. Frozen TSFM은 모델 manifest에 checkpoint/license/training overlap status; Kronos mini와 TimesFM 2.5 등 후속 후보, 현 단계 의존성 아님.

Common skill: 동일 통계/경제/출력 계약. Model adapter: instruction placement, examples, context selection, decomposition, tool use, reasoning effort. `skills/common/{mechanism_extraction,empirical_discovery,academic_extension,statistical_falsification,backtest_audit,autopsy}` 및 `skills/model_adapters/{claude,openai,gemini}`. 공통 기준 변경 금지. 역할별 초기 후보는 literature coverage, ideation diversity, coding reliability, math review, structured summary. 실측 비용 대비 unique actionable hypotheses, verified implementations, error detection, useful discoveries, WQ submittable/realized reward. 상위 모델 escalations 제한. 다수결/최고 backtest Sharpe로 model 선택 금지.

**[V4.3] EVRL 라우팅(D-06).** (1) 초기에는 주 모델 1개 + 반복 샘플링(슬롯·context subset·seed 다양화, 09 §3.3)을 기본 다양성 원천으로 쓴다. Large Language Monkeys에서 반복 샘플링의 이득은 자동 검증기가 있을 때 실성능으로 이어지고, 검증기가 없으면 선택 방법이 정체했다. 금융에서 검증기는 noisy한 Stage 0–3이므로 [V4.3.1] 생성·선별 절차는 full-pipeline synthetic replay로 점검한다(P14, 09 §3.5b; 1~2회는 PIPELINE_SMOKE_TEST). same-spec placebo는 이 용도에 쓰지 않는다. (2) 2nd provider는 Stage ≥3 후보의 독립 코드·누출 감사 전용으로 쓴다(후보 수가 적어 저비용). (3) `skills/model_adapters/*`는 해당 provider를 실제로 사용할 때 만든다. (4) 정적 routing table: Card 생성=주 모델, 구현=주 모델 또는 coding CLI, 같은 IMPL 실패 2회 → 상위 모델 1회 escalation, Triage 코멘트·Lesson 정형화=저비용 모델, Stage≥3 감사=다른 provider. (5) **cli_worker**: 구독 기반 CLI 에이전트를 worker로 쓸 수 있다. 조건: 세션 transcript(입력·출력·도구 호출) 캡처와 해시 기록, rate-limit 백오프, 해당 provider 약관상 자동화 허용 여부 확인(운영 조건, 08 §5). 무인 스케줄 작업은 API worker 우선. (6) RouteLLM류 학습형 라우터는 2모델·채팅 선호 데이터 기반이라 초기 도입하지 않는다(R-13). **[V4.3.1] (F08)** 주 모델 1개 반복 샘플링은 비용 기본값이지 다른 모델 사용 금지가 아니다. 기존 구독·동료 자원으로 이종 모델의 독립 생성·검토를 할 수 있으며 모델 ID는 sample 단위로 기록한다. 모델 다양성은 같은 시장 표본의 독립성을 만들지 않는다. Prompt 구성·Role 계약·adapter 경계는 11 §2, §9. 자동 matcher·중앙 서비스·학습형 router는 보류.

## 2. 동일 시장을 함께 연구
자산군 분업만 하는 형태는 채택하지 않는다. 각자 모든 활성 사일로와 공통 challenge에 참여. 동일 data/mandate/policy/context와 모델 또는 모델만 변경한 독립 세션 비교. independent means 다른 이번 응답을 직접 보지 않는다는 뜻이지 독립 시장 증거 아님. 같은 모델 반복 샘플, 다른 모델, 사람별 노하우를 비교. 서로 다른 질문도 허용해 novelty 확보. Large Language Monkeys의 coverage 결과는 자동 정답 검증 과제의 결과; 금융으로 그대로 일반화 금지.

공유 결과는 상시 push/pull. 모든 캠페인에 최신 우수 결과를 자동 주입하지 않음. 독립 exploration(Fresh), collaborative exploitation, contradiction/replication 모드. 초기 예산 예시 40/40/20, 고정 최적 비율 아님. Common Research Challenge는 같은 환경에서 독립 답변 생성 후 비교(상시 저장소를 닫지 않고 해당 세션 context만 고정). ContextSnapshot에 실제 읽은 결과 및 prior exposure 기록. anti-leaderboard, mechanism concentration soft cap, random underexplored slot, failure retrieval, diversity archive(동일 mechanism도 의미 있는 variant 보존). 우수 전략 일괄 모방 금지, 중복 실험은 의도적인 재현인지 기록. WQ QD/MAP-Elites 참고: data/field/operator/turnover/region/behavior niches, elite ranking by eligible yield/quality, 실제 correlation check 별도; 초기 기존 GA archive 개선만.

**[V4.3] 독립성·다양성 장치.** (1) **Commit-reveal Challenge**: 공통 과제에서 각 노드(또는 동일인의 독립 세션)는 pull 전에 Card 집합의 해시를 개인 export 경로에 commit하고, 마감 후 원문을 공개한다. 독립 생성 여부와 아이디어 일치율이 주장 대신 기록으로 남는다. (2) **공유 Research Map**: 각 노드의 셀 상태를 import해 합집합 Map을 만들고 Triage 링크·EXACT_DUPLICATE 재사용·RANDOM 슬롯·CROWDED 라벨에 쓴다(09 §4.2). 라벨은 연구 금지가 아니다(R-25). 다양성은 격리가 아니라 Map 기반 할당으로 유지한다. (3) **집중도 감시**: 네트워크 단위 상위 mechanism family 비중, 유사 링크·EXACT_DUPLICATE 비율, commit-reveal 일치율을 캠페인마다 보고하고 사전등록 상한 초과 시 09 §3.3의 집중도 규칙(가장 집중된 경로 −1, OPEN_DISCOVERY 또는 R05 +1; RANDOM은 1 고정)을 Full EVRL에서 적용한다([E1] D03 07↔09 통합). (4) 같은 데이터에서의 peer 결과는 증거 독립성이 없다는 원칙은 그대로다. 협업의 가치는 탐색 커버리지와 독립 구현에 의한 코드 신뢰다.

**[V4.3.1] 조기 경량 협업(F08)과 노출(V01).** 참여자 사용권·ACL·공유 평가 정책(§6)이 합의되면 Sprint 0~1부터 개인별 Git export(JSON/Markdown)와 수동 paired comparison을 할 수 있다(D-20). Dev 결과는 상시 공유하고 같은 자산군·공통 과제에 중첩 참여한다. commit-reveal은 특정 challenge의 독립 생성 기록 수단이며 일반 공유를 늦추지 않는다. peer export는 생성 시스템 단위 노출을 운반한다(04 §3): A가 평가 결과를 보고 만든 제안을 B가 받으면 B의 산출물도 그 노출을 상속한다. 다른 사람의 파일 접근 권한이나 미열람 진술은 시장 증거 독립성을 보장하지 않는다.

## 3. Local ledger → Git export → peer import
Private shared source repository(공통 코드·정책·schema), own research exchange, WQ exchange는 권한/경로와 index 분리. 각 연구자 local SQLite가 자신의 run SSOT. 개인별 export 경로(immutable versioned records)로 push, 다른 연구자 pull/import. Git에는 JSON/JSONL/Markdown 및 manifest, 대형 trades/returns/features는 Drive. Shared SQLite 파일을 동시에 쓰지 않음. 다른 연구자의 파일 덮어쓰기 금지, 정정은 supersedes event. 실패/성공 모두 기록(선택 보고 방지). Untrusted peer code/markdown 자동 실행 금지. 공유 전 secret/평가 data/권한/PII 검사. importer 검증 실패는 quarantine. 독립 eval cohort는 승인된 trusted evaluator만 읽음.

ResearchExport 최소 필드:
```yaml
schema_version: '1.0'
researcher_id: node_a
run_id: example_run_001
namespace: OWN_DEV
campaign_id: example_challenge
hypothesis:
  id: example_h001
  family: forced_flow_reversal
  mechanism: constrained_selling
  inputs: [negative_return_shock, relative_volume]
  expected_direction: reversal
  horizon: 4h
  falsification: no_increment_over_market_and_costs
provenance:
  parents: []
  code_hash: illustrative_not_actual_hash
  data_manifest_id: example_snapshot
  policy_version: v4.3.1-e1
  model_manifest_id: example_model
  skill_version: example_skill
  context_snapshot_id: example_context
  exposure_ids: []
evaluation:
  scope: ADAPTIVE_DEV
  stage: 3
  execution_status: VALID
  evidence_status: INCONCLUSIVE   # [E1] 경제 기준 미달 + 반증 증거 불충분(03 §6.1). REFUTED_IN_SCOPE는 사전 정의 반증 기준을 충족할 때만
  decision: REJECT
  failure_tags: [ECONOMIC_THRESHOLD_NOT_MET, INSUFFICIENT_EVIDENCE]
  metrics_ref: metrics.json
  trials_ref: trial_ledger.jsonl
evaluation_accounting:            # [E1 UD-02] 연구자별 로컬 평가의 공유 필드
  hypothesis_root_id: example_root
  strategy_lineage: [example_h001]
  dataset_manifest_id: example_snapshot
  periods_used: {start: illustrative, end: illustrative}
  windows: {development: ..., is: ..., oos: ..., evaluation: ...}
  window_exposed_before_evaluation: UNKNOWN   # true | false | UNKNOWN
  search_trials_total: 0          # 전체 탐색·변형 시행 수
  evaluation_count: 0             # 실제 평가 횟수
  evaluation_policy_version: v4.3.1-e1
  cohort_id: example_cohort
  evidence_scope: {markets: [...], instruments: [...], period: ...}
  evidence_class: HISTORICAL_PASS   # INDEPENDENT_OOS | HISTORICAL_PASS | NOT_EVALUATED
  parent_ids: []
  peer_records_referenced: []
  peer_evaluation_info_used: []
  selection_bias_adjustment: NONE_WITH_LIMITATION   # DSR | PBO | multiple_testing | NONE_WITH_LIMITATION
  statistical_limitations: [...]
  evidence_warnings: []
artifacts:
  - kind: trades
    object_id: example_drive_object
    sha256: illustrative_not_actual_hash
    bytes: 0
sharing:
  classification: OWN_DEVELOPMENT
  eligible_for_peer_import: true
```
위 값은 가상 예시이며 validator는 실제 hash/size/file/schema/permissions를 확인해야 함. WQ export는 WQ namespace 및 별도 check/account/reward scope. 실수령 보상은 각 소유자에게 귀속, 공개 범위 합의. 실제 credential/token/sealed result/live account data 금지. Import unique key = namespace+researcher+run+version/hash, exact duplicates idempotent. 동료의 버전/데이터가 다르면 comparable flag false. **[E1 UD-02] 연구자별 평가와 peer 결과 활용.** 각 연구자는 evaluation cohort·Evidence Budget·trial accounting·노출 기록·동결·평가 기록·공개 범위를 자기 로컬에서 관리하며, 중앙 평가 서버·중앙 예약·전역 SQLite·분산 lock·실시간 전역 예산을 만들지 않는다. 공유 Research Export에는 최소한 researcher_id, hypothesis_root_id와 lineage, dataset manifest와 실제 사용 기간, 개발·IS·OOS·평가 구간 정의, 평가 이전 해당 구간 노출 여부, 전체 탐색·변형 시행 수, 실제 평가 횟수, 평가 기준·정책 버전, 부모 ID, 참조한 peer record·평가 정보, 적용한 다중검정·선택 편향 보정, 통계적 한계·증거 분류를 담는다(위 `evaluation_accounting`). peer 결과를 pull해 쓸 때의 검토(중첩 표본, 시행 수·선택 편향, 노출 상속과 `evidence_warnings`, 네트워크 수준 주장 제한)는 04 §3·03 §5.1을 따른다. 공유 trial accounting은 사후 집계·분석용이다. 연구자별 자산군 독점 배정 금지, 같은 영역의 중첩 탐색, 상시 Push/Pull, 성공·실패 교차 분석, Fresh Context와 다양성, 봉인 평가 결과의 일반 메모리 자동 주입 금지는 그대로다.

## 4. Cross-Research Analyzer
matching 순서: mechanism/input/time/action/falsification tags → canonical AST/spec hash → FTS5 → ambiguity 시 LLM semantic matching → 허용 dev signal behavior compare. 반환은 exact duplicate / variant / same mechanism / contradictory / unrelated / insufficient. 동일 economic hypothesis의 success vs fail 비교: 먼저 데이터/코드/time/cost/universe/fill versions 정렬, 한 번에 한 차이 변경, horizon/market state/measurement/cost/implementation 차이 분해, leakage audit. 독립 구현·exact replication·conceptual replication 구분. 같은 시장 데이터의 peer replication은 새로운 시장 OOS가 아님. 부모 lineage 및 evidence scope 상속. 다른 시장으로 mechanism transfer는 신규 hypothesis.

순차 meta experiment(고정 비용/시간·연구 문제 block): 단일 모델 single session vs repeated same model; same repeated vs multi-model; generic vs model adapter; 혼자 independent vs 여러 연구자; no peer context vs cross-research; 전체 동시 factorial 금지. 주 성과 unique viable candidate per cost, duplicate rate, issue detection, independent implementation reproducibility, time-to-first-eligible, realized project ROI(가능할 때만). 효과 미검증이며 참여자 수 증가는 overfitting 기회도 증가. [E1 UD-02] 중앙 trial·exposure ledger와 공유 sealed cohort budget은 두지 않는다. 연구자별 로컬 관리와 공유 Export의 사후 집계로 대신한다(04 §3, 03 §5.1).

**[V4.3] Matcher MVP(D-07).** 기본 경로는 태그(mechanism/input/time/action/falsification) → canonical spec hash → FTS5까지다. LLM semantic matching과 dev signal behavior 비교는 Deferred이며, 활성화되더라도 matcher 출력은 Triage dedupe의 참고값일 뿐 Map 셀 상태를 직접 바꾸지 않는다.

## 5. Drive 5TB + Git + Local Compute
**[V4.3.1] 활성 시점(D-08 수정).** 실제 공유 필요가 생길 때 구성하며 Sprint 번호에 묶지 않는다. 그 전에는 로컬 Parquet 사본과 manifest로 운영한다. 구성 시 mount + 로컬 cache benchmark를 먼저 하고 5TB 전체를 복제하지 않는다. 아래 내용은 구성 시점의 정본이다.

사용자가 보유한 5TB Drive를 cold market-data/artifact storage로 활용. 모든 연구자는 자신의 PC/VM에서 DuckDB/Polars 등으로 연산. 필요한 데이터는 반드시 네트워크로 전송되지만 전체 복제 불필요. 원격 FUSE random access가 느리면 선택적 파일/partition 다운로드 + immutable local cache로 fallback. 별도 서버는 실제 bottleneck 후 검토. 계정별 OAuth/ACL, 자신의 Drive token 사용. 개인 공유 폴더의 업로드 파일 용량은 소유자에 귀속될 수 있어 사용자의 5TB에 자동 합산된다고 가정하지 않음. Google One/Workspace/Shared Drive, 실제 quota, uploader ownership은 실사. 데이터 재배포 권한(특히 DataGuide/라이선스) 확인 전 restricted. Google Drive는 object store/transaction DB가 아님.
```
Drive/QuantResearch/
  own_development/datasets/{raw,processed,manifests}/
  own_development/features/
  own_development/artifacts/<researcher>/<run>/<version>/
  wq_commercial/artifacts/<researcher>/<run>/<version>/
```
봉인 및 prospective evaluation 자료는 별도 계정/권한 저장 영역, 위 공유 root에 두지 않는다. Google Drive 읽기 권한과 WQ zone 권한을 별도 적용. 원자료 read-only 공유, 업로드는 개별 researcher subtree 및 승인된 owner/ingest. Snapshot publishing: immutable file upload → checksum/size verification → final manifest → Git manifest reference. 미완료 snapshot 읽기 금지, overwrites 금지, GC/retention 정책은 참조 manifest 보존 후 인간 승인. Manifest: dataset_version, object IDs/paths, sha256, byte size, rows, schema hash, PIT/coverage/timezone/source/entitlement, known gaps, partition metadata, created_at. Caches keyed by content/version, local-only writes, TTL/disk limits, corruption re-fetch. Git conflict는 개별 파일+PR, binary/large files 금지.

rclone (Linux/WSL2) pilot 예시: `rclone mount gdrive:QuantResearch/own_development/datasets ~/research_data --read-only --vfs-cache-mode full --vfs-cache-max-size 30G --cache-dir ~/research_cache`. remote config/path/ACL/FUSE support 먼저 확인. Drive shared folder는 계정/remote root 설정이 다를 수 있음. VFS cache cap은 hard disk cap 아님; free-space 체크. 네트워크/429/403 backoff, bounded parallel downloads. Google Drive Desktop stream도 가능. DB engine에 remote SQLite write 금지. Parquet는 ZSTD, month/year 또는 symbol partition을 query pattern으로 선택, 128~512MB와 row group 100k~1M은 초기 예시. warm SSD cache / hot RAM. 동일 campaign 반복 read는 cache reuse. Benchmark: 동일 query의 cold/warm bytes transferred, wall time, I/O, cache hit, concurrent 2~3 nodes, memory/disk, failure recovery/hash verify. 성능 측정 전 서버 구매 금지.

## 6. 협업 권리와 운영 조건
참여 전 코드/연구 산출물의 소유·이용권·전략 개인 실운용 허용·제3자 공유/재배포·탈퇴 이후 권리·데이터 접근·비용/보상 귀속·삭제 및 보존 정책 합의. 유출 또는 권한 철회 시 access revoke/incident 기록; 이미 복제된 데이터 회수 가능하다고 가정하지 않음. WQ 알파 공유는 사용자 직접 확인으로 허용 전제, 계정별 correlation/eligibility/보상 독립. 타인 계정 공유 또는 공동 보상 정산 자동화는 범위 밖. 동일 알파 동시 실운용의 capacity/crowding은 나중에 연구. Pilot에선 사람 추가 없이 독립 세션으로 먼저 검증 가능.
