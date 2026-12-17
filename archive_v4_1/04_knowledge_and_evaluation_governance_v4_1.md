# 04. Knowledge and Evaluation Governance — 정보 격리 · SQL SSOT · 경량 Wiki · 평가 무결성 (V4.1)

- 버전: V4.1-final-canonical | 기준일: 2026-12-15
- 목표: 연구 기억의 이점을 유지하면서 Bellman V1의 적응적 과적합, 2차 과적합(Policy Overfitting), LLM 사전학습 및 라이브 웹 시간 누출, False Refutation, WQ–자체 투자 간 오염을 OS·DB·프로세스 권한에서 물리적으로 차단한다.

## 1. 핵심 위협 모델 (8대 누출 경로)

Holdout 원본을 읽지 못하게 하는 것만으로 충분하지 않다. 연구자가 $f_k$를 생성하고 Holdout 평가 $Q_H(f_k)$를 메모리에 추가하면, 이후 $f_{k+1}$은 해당 평가에 적응한다. PASS/FAIL 1비트도 반복되면 정보를 누출한다.

| 누출 유형 | 예시 및 경로 |
|---|---|
| **1. Data Leakage** | 미래 시점 정보, 수정된 재무제표(revised fundamentals), 미래 유니버스, 비동기 Join, 봉인 파일 직접 접근 |
| **2. Evaluation Feedback** | Stage 4 / Shadow의 Sharpe, PASS/FAIL, 탈락 이유, 성공 전략 identity 역류 |
| **3. Policy Leakage (2차 과적합)** | PM/CIO가 평가 결과를 본 뒤 프롬프트·Gate·전략 선정 정책을 변경하고 동일 구간으로 재평가 |
| **4. LLM Pretraining Temporal Leakage** | 2025~2026년 컷오프 LLM이 사전학습으로 알고 있는 역사적 사건(FTX 붕괴, 2022 금리 충격 등)을 가설 선택에 반영 |
| **5. Live Web Temporal Leakage** | 과거 데이터(2021~2024) 연구 중 실시간 웹/논문 검색을 호출해 2024~2026년 사후 시장 회고·성과 서술을 컨텍스트로 유입 |
| **6. Knowledge Contamination & False Refutation** | 불완전한 구현 실패를 일반 법칙(`REFUTED`)으로 박제해 유망 영역을 영구 폐쇄하거나, 출처·증거 수준 없는 AI 추론을 확인된 사실로 승격 |
| **7. Cross-Silo & WQ Contamination** | BRAIN 성과·수식·메모리를 자체 투자 사일로에 이전, 공통 시기 충격을 독립 증거로 중복 계산 |
| **8. Infrastructure Leakage** | 공용 모델 세션, vector/FTS index, Git/worktree, cache, 로그, 백업, 오류 메시지를 통한 간접 유출 |

## 2. 3개 물리적 보안 구역 × 6계층 논리적 지식 구조

6개의 물리적 서버나 DB를 구축하지 않고, **3개의 물리적 OS 권한 구역(별도 Linux 유저 + 파일 퍼미션 `0600/0700` + 물리 분리 SQLite 파일)** 안에 6계층 논리 분류(`M0~M5`)를 매핑한다.

| 물리적 보안 구역 (OS User) | 포함되는 논리 계층 | 저장 내용 및 기본 접근 제어 |
|---|---|---|
| **Zone A: Own Research**<br>(`quant-dev`) | `M0` Constitution<br>`M1` Global Corpus & Atoms<br>`M2` Silo Factsheet & Wiki<br>`M3` Pod Research Memory | 전사 헌장, 3-Pool 지식 원자(`Pool A/B/C`), SQLite Research Ledger(SSOT), 파생 경량 LLM Wiki. **Zone B·C 읽기 및 라이브 외부 웹 검색 전면 차단.** |
| **Zone B: Independent Evaluation**<br>(`quant-eval`) | `M4` Own Evaluation Vault<br>`M5` Audit Archive | Stage 4 Internal Gate 산출물, **Prospective Data Vault**, **Frozen Strategy Shadow** Write-Only 해시 로그, 전체 접근·정책 감사 로그. 연구 워커 접근 불가. |
| **Zone C: WQ Commercial**<br>(`wq-user`) | `M4` WQ Vault<br>WQ Wiki & Ledger | GenomicWQB 상태, BRAIN 필드·수식·캐시·제출·보상 원장. Zone A·B와 DB·Wiki·인덱스·세션·자격증명 완전 단절. |

### Role × Memory 접근 권한 매트릭스 (R=읽기, W=권한 범위 쓰기)

| 영역 | Ideator | Developer | Red Team | Validator (`quant-eval`) | Batch Wiki Builder | PM / Risk |
|---|---|---|---|---|---|---|
| `M0 / M1` 공개 | R | R | R | R | R | R |
| 해당 `M2` Factsheet/Wiki | R | R | R | R | R/W (승인 후) | R |
| 현재 가설 / Spec | R/W (draft) | R | R | R | 승인된 요약 R | R |
| `M3` 개발 결과 | 모드별 R | R | 제한 R | R | 허용분 R | R |
| Pod 실패·Autopsy 로그 | 범위 제한 R | R | R | R | R/W (배치) | R |
| **Sealed Raw / Vault** | **DENY** | **DENY** | **DENY** | **Worker 한정** | **DENY** | **DENY** |
| **Sealed / Shadow Result** | **DENY** | **DENY** | **DENY** | 제한 R/W | **DENY** | 허용 Release만 |
| **Live PnL** | **DENY** | **DENY** | **DENY** | 제한 R | **DENY** | 권한 범위 R |
| **타 Silo 전략 원본** | **DENY** | **DENY** | **DENY** | 승인 범위 | **DENY** | 위험집계 최소정보 |
| **WQ 전용 정보** | WQ role only | WQ role only | WQ role only | WQ 검토 권한 | WQ 전용 | 투자 PM **DENY** |

## 3. SQL SSOT + Market Factsheet + 파생 경량 LLM Wiki + Memory Dial

1. **SQLite Research Ledger (단일 진실 원천, SSOT):** `observations`, `hypotheses`, `experiments`, `eda_queries`, `knowledge_gaps`, `data_opportunities`, `exposure_events`, `lineage` 테이블에 모든 수치·6종 시행수·3필드 실패 상태·계보를 정형 기록한다.
2. **Market Factsheet (인간 검증 정본):** 거래소 수수료, 호가 단위, 경매 시각, 데이터 PIT 지연 등 객관적 사실(`DOCUMENTED_FACT`)과 미확인 잠정 수치(`provisional_assumption`: `instrument_scope`, `cost_unit`, `cost_basis`, `effective_from`, `source_type`, `account_specific`, `requires_verification` 포함)를 버전별로 관리한다. LLM 자동 쓰기 금지(PR 제안 $\to$ 인간 승인).
3. **LLM Wiki (배치 파생 지식 계층):** 상시 실행 Curator를 두지 않고, **캠페인 종료 또는 신규 소스 입수 시 배치 작업**으로 SQL Ledger와 Raw Corpus에서 파생 생성한다. 오류가 발견되면 원본 SQL/Corpus로부터 언제든 재생성할 수 있다.
   - **Wiki Write Pipeline & Lint:** `원본/개발 실험 ingest → Claim 추출(증거 수준 포함) → 중복·모순·권한·시점 검사 → 배치 commit → FTS5 인덱스 갱신`. Lint는 출처 부재, 정책 만료, 중복 근거, 사후 성공 서사, AI 추론의 사실 승격, 권한 오염을 점검한다. 실패 기록을 삭제하지 않고 상충 근거와 조건을 보존한다.

### Claim 단위 증거 수준 메타데이터 (`MUST`)

```yaml
claim_type: empirical_finding   # documented_fact | theoretical | empirical_finding | practitioner_heuristic | ai_inference
source_locator: "Haddad et al. (2021), Sec 3.2, p.18"
evidence_scope:
  market: us_bond_market
  sample_period: "2008-2020"
  identification: observational
transfer_status: untested       # untested | dev_supported | contested | refuted_in_scope
contradictory_evidence: []
```

### Memory Dial & Scoped Context Builder 레시피

`Scoped Context Builder`는 고정 슬롯 레시피(**총 5~6개 원자, 3,000~5,000토큰 상한:** `[직접 관련 Pool A 1~2개] + [타시장 구조 유추 Pool A 1개] + [반대 증거/실패 사례 1개] + [Pool B 실무 연산자 1~2개] + [타깃 Pool C 해부도 1개]`)로 컨텍스트를 조립하며, 세션별로 기억 다이얼을 다르게 설정한다.

| 모드 | 제공되는 정보 | 목적 |
|---|---|---|
| `Fresh Explorer` | 헌장, `Pool C` 시장 사실, 데이터 스키마만 | 명시적 내부 연구 메모리로 인한 앵커링 감소 |
| `Knowledge Explorer` | `Pool A/B` 원자, 관련 원문 섹션, 반대 증거 1건 | 외부 지식 조합·아카데믹 확장·타시장 유추 |
| `Empirical Explorer` | Discovery EDA 관측표 (`Blind / Semi-blind / Context-aware`) | 데이터 기반 이상 현상 발견 |
| `Failure Researcher` | 범위 한정 실패 로그 + Symmetric Autopsy 표 | 실패 원인 분해 및 레짐/경쟁 가설 파생 |
| `Exploitation Researcher` | 동일 연구 가족의 상세 개발 결과 | `C0` $\to$ `C1/C2` 제한적 정교화 |

## 4. 데이터 구간 정책 · Frozen Evaluation Contract · Exposure Inheritance

### 4.1 데이터 구간 상태 및 Crypto 4분할 정책

| 구간 상태 | 목적 및 허용 범위 | Crypto 구체 매핑 |
|---|---|---|
| `DISCOVERY` | 자유 EDA 및 가설 생성 전용 (Confirm 통계량 포함 금지) | **2020** |
| `DEVELOPMENT` | 적응적 연구, `C0`$\to$`C1/C2` 정교화, Symmetric Autopsy | **2021~2023** |
| `INTERNAL_ROBUSTNESS_GATE` | 고정 후보 배치 평가용 강건성 필터 (직접 튜닝 금지; 기존 노출 시 독립 OOS 주장 금지) | **2024** |
| `AUDIT_PENDING` | Sprint 0 노출 감사 결과에 따라 Development 또는 역사적 평가로 분류 | **2025 ~ 동결 이전** *(과거 타 가족 열람 기록 감사 대상)* |
| **`PROSPECTIVE`** | **유일한 순수 OOS.** 전략·정책 동결 시각($t_{\text{freeze},k}$) 이후의 실시간 관측치 | **$t > t_{\text{freeze},k}$** |

*(Korea TNIC의 기존 `2013~17 / 2018~20 / 2021~25` 분할 역시 과거 노출 이력이 있으므로 신규 정책의 미관측 평가기간으로 자동 재사용하지 않는다.)*

### 4.2 Frozen Evaluation Contract (Stage 4 / Shadow 동결 13개 항목)

독립 평가 전 반드시 동결해야 할 13개 항목: ① `hypothesis_version`, ② `code_commit_hash`, ③ `spec_hash`, ④ `data_manifest & window`, ⑤ `transformation/fit_policy`, ⑥ `risk & cost_model`, ⑦ `candidate_cohort`, ⑧ `selection/PM_rules`, ⑨ `evaluation_statistics & thresholds`, ⑩ `multiplicity_policy`, ⑪ `access/release_policy`, ⑫ `evaluator_identity`, ⑬ `budget`.

### 4.3 Exposure Inheritance · 정보 역류 최소화 · 정책 재평가

- **Exposure Inheritance:** 모든 전략과 파생 가설은 `lineage` 테이블을 통해 원천 Observation, 사용한 데이터 구간, 조회한 개발/평가 결과, 참고한 Wiki 버전, 모델/정책 버전을 자동 상속한다.
- **정보 역류 최소화:** Stage 4 성과 수치와 PASS/FAIL은 연구 영역(`quant-dev`)에 비공개한다. 운영상 Shadow 목록이나 CIO의 평가 결과 기반 정책 변경($t_p$)이 연구 방향에 간접 영향을 미친 경우, **해당 정책 변경을 새 버전으로 등록하고 `Exposure Ledger`에 기록하여 $t_p$ 이전 구간으로 재평가할 때 독립 검증으로 주장하지 않는다.**

## 5. Cross-Silo Knowledge Transfer · 레거시 Guard 한계 · 운영 사고 대응

### 5.1 Cross-Silo Knowledge Transfer & IP Firewall

공개 금융 이론, 일반 수학·통계, 출처 공개 제도 지식은 `M1` 공유. 특정 사일로의 개발 결과·전략 수식·파라미터·승자 목록은 기본 격리한다. 타시장 이전 시 절차: `transfer proposal → source provenance/권한 검사 → 성과·수식 제거 → recipient scope 및 공통 데이터 노출 검사 → 추상 Mechanism Card 발행 → 신규 시장에서 별도 가설·실험`. 원천 시장의 증거를 목표 시장의 독립 통계 증거에 합산하지 않는다.

### 5.2 기존 `alpha.oos` (`ALPHA_UNSEAL`) 한계와 신규 물리 격리

기존 `crypto_research`의 `alpha.oos`는 spec lock hash를 `ALPHA_UNSEAL` 환경변수로 받아 확인하고 로그를 남기는 실수 방지 guard이며, 강한 보안 경계가 아니다. 신규 OS는 기존 레포를 임의 수정하지 않으면서, 별도 OS 유저(`quant-dev` vs `quant-eval` vs `wq-user`), 파일 마운트/퍼미션 분리, DB 파일 분리로 물리적 보안 경계를 강제한다.

### 5.3 운영상 공격·실패 대응표 (8대 시나리오)

| 상황 | 대응 절차 |
|---|---|
| 1. 봉인 데이터 접근 시도 | OS 레벨 거부(`EACCES`), Audit Event 기록, Worker 종료/격리, 영향 Lineage 조사 |
| 2. 잘못된 평가 결과 공개 | Release 즉시 중단, `Exposure Ledger` 기록, 영향 정책 및 Wiki Revision 격리 |
| 3. Wiki/외부 문서 Prompt Injection | 문서를 Untrusted Data 처리, 도구 권한·정책 Override 원천 차단 |
| 4. 라이브 웹 검색을 통한 미래 누출 시도 | 연구 워커 Egress 차단, `knowledge_gaps` 오프라인 큐로만 이관 |
| 5. WQ 자료의 자체 투자 혼입 | Zone C 물리 분리 유지, Incident 등록 및 오염 스냅샷 격리 |
| 6. 결과 로그 삭제·수정 시도 | Write 권한 분리, Append-only 저장, Artifact/Spec 해시 검증 |
| 7. 데이터·정책 변경 후 Stale Cache | Cache Key 불일치로 자동 Miss 처리, 기존 기록 보존 |
| 8. 동일 평가 기간의 반복 질의 | Evidence Budget 및 승인 검사, 해당 구간 노출 상태 갱신 |

## 6. 수용 테스트 (Governance Acceptance Tests)

- `quant-dev` OS 유저가 Zone B(Sealed/Shadow) 또는 Zone C(WQ) 경로·SQLite 파일에 접근 시 `EACCES` 거부, 라이브 외부 웹 요청 차단.
- 연구 에이전트 프롬프트 로그, FTS5 검색 인덱스, 오류 메시지에 Stage 4 / Shadow 수치가 0건 포함됨을 자동 스캔 검증.
- 외부 문서/Wiki 내 악성 지시가 도구 권한이나 정책 상태를 변경하지 못함을 검증.
- 동일 실행의 장애 재시도는 `attempt_id`만 증가하고 독립 통계 시행 수($N_{\text{unique}}$)를 중복 집계하지 않음.