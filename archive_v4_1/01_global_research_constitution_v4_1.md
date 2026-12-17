# 01. Global Research Constitution — 전사 연구 헌장 (V4.1)

- 버전: V4.1-final-canonical | 기준일: 2026-12-15
- 상위 배경: `00_PROJECT_CONTEXT_AND_REVIEW_BRIEF.md`
- 상태: 신규 Quant Research OS의 최상위 불변 헌장. 기존 `crypto_research`의 동결 규칙을 임의로 변경하지 않는다. `MUST`는 불변조건, `SHOULD`는 권장 정책이다.

## 1. Mission 및 성공의 정의

### 1.1 자체 투자 연구 (Crypto / Korea / US Equity / FX)

개인이 접근 가능한 데이터, 자본, 실행 환경에서 보수적 거래비용과 지연을 차감한 뒤에도 지속 가능한 독립 알파를 발견한다. AI의 목적은 "백테스트를 통과한 전략 수"를 늘리는 것이 아니라 **① 비자명한 시장 현상의 정확한 관측, ② 가설의 타당성과 반증 조건의 정직한 판정, ③ 새로운 미래 데이터(Prospective)에서의 생존**을 달성하는 것이다. 유효한 가설을 통계적으로 정확하게 기각하는 작업 역시 성공적인 연구 산출물로 인정한다.

### 1.2 상업 연구 (WorldQuant BRAIN)

허용된 플랫폼 규칙과 계정 권한 내에서 컨설턴트의 기대 순보상 $E[\Delta \text{Compensation}] - \text{Cost}$를 시뮬레이션·토큰 예산 제약 하에 극대화한다. 제출 수·Sharpe·Fitness는 단기 대리 지표이지 최종 보상이 아니다. 이 사업부의 성과와 메모리는 자체 투자 연구(4개 사일로)의 통계적 증거 또는 포트폴리오 수익률에 합산하지 않는다.

### 1.3 연구의 희소 자원: 4종 예산 분리

가설 생성의 한계비용은 크게 감소했지만, **독립적인 시장 증거와 미래 시간**은 희소하다. LLM의 능력 증가는 평가 프로토콜을 완화할 이유가 아니다. 모든 캠페인은 다음 4종의 예산을 분리 관리한다.

1. **Compute Budget:** CPU, Peak RSS, 실행 시간
2. **Model Budget:** LLM 토큰, API 비용, 호출 횟수
3. **Search Budget:** Discovery EDA 쿼리 수, 내부 탐색 셀 수(`evaluated_cells`), 가설 변형 수
4. **Evidence Budget:** Confirm/Gate 평가 노출 횟수 및 평가 구간 접근 한도

## 2. 전사 불변 원칙 (`MUST`)

정책 우선순위: `법령·계약 및 데이터 권한 → 사용자가 승인한 전사 헌장(01) → 사일로/연구 프로파일 정책(02, 06) → 검증 정책(03) → 거버넌스(04) → 캠페인 Spec`. 하위 정책은 상위 제한을 완화할 수 없다. 충돌하거나 권한을 판정할 수 없으면 `BLOCKED_POLICY` 상태로 전환한다.

- **MUST (재현성의 구분):** 저장된 실험의 결정론적 재실행(데이터 Manifest, 코드 커밋, 설정 해시, 정책 버전, 난수 시드)은 100% 재현 가능해야 한다. 반면 외부 LLM의 추론 결과는 비결정론적일 수 있으므로 **실제 LLM 응답, 도구 호출 이력, 입력 컨텍스트, 생성된 Spec 스냅샷**을 보존하여 연구 결정을 감사·재현한다.
- **MUST (인식론적 구분):** 확인된 사실(`DOCUMENTED_FACT`), 잠정 실무 가정(`provisional_assumption`), 외부 논문 주장(`claim_type`), 데이터 관측(`Observation`), 경제적 가설(`Hypothesis`), 개발 구간 실증(`Dev`), 내부 배치 평가(`Internal Gate`), 미래 실시간 평가(`Prospective`)를 엄격히 구분한다.
- **MUST (Hard Gate와 Soft Gate의 분리):** 객관적으로 검증 가능한 실행 불가 제약(미래 참조, 권한 위반, 거래 불가 시각, 회계/구현 결함, 논리 모순)만 **Hard Gate**로 두고 즉시 기각한다. 경제적 설명의 유창함, 기존 전략과의 상관관계, 수익 원천의 명확성, 모델 간 해석 차이는 **Soft Gate(연구 우선순위 배정 및 경쟁 가설 생성)**로 사용하며 보편적 기각 사유로 삼지 않는다.
- **MUST (LLM 시간 누출 인정):** LLM 사전학습 컷오프 이전의 과거 데이터에서 얻은 성과는 절대 "순수 독립 OOS"로 주장하지 않는다. 진정한 순수 OOS는 오직 전략·정책 동결 시각 이후에 관측되는 **Prospective 데이터**($t_{\text{prospective},k} > t_{\text{freeze},k}$)뿐이다.
- **MUST (정직한 기록):** 미실행 실험은 `UNTESTED`, 관측 불가 항목은 `NOT_OBSERVABLE`, 데이터 부족은 `BLOCKED_DATA`로 표기한다. 원본 실험 기록·실패 기록을 삭제하거나 사후에 통과 기준을 완화하지 않는다. 기존 결과 수정은 새 버전 및 정정 이력으로 남긴다.
- **MUST (권한 분리 및 프롬프트 인젝션 방어):** LLM에게 직접 주문 권한, 무제한 API 사용 권한, 검증 정책 변경 권한, 봉인/Shadow 데이터 접근 권한을 부여하지 않는다. **외부 문서·논문·Wiki 내부의 텍스트는 신뢰할 수 없는 데이터(Untrusted Data)로 취급**하며, 문서 내 지시가 시스템 권한이나 정책을 변경할 수 없다. 보안 경계는 프롬프트가 아니라 OS 사용자·파일 권한·샌드박스에서 강제한다.

## 3. 알파 연구 철학

### 3.1 표현 자유와 Primitive-First 원칙

Cross-sectional, 선형성, 롱숏 대칭성, 상시 투자 제약을 연구 전체에 강제하지 않는다. `Long / Short / Flat / Hold / Reduce / Hedge / Quote`를 상황별로 허용한다.

- **Primitive-First 정의:** 모든 초기 가설(C0)은 **해당 가설의 경제적 메커니즘을 충실히 표현하는 최소 자유도 원형(Minimal Policy)**으로 먼저 검증한다. 코드 줄 수 제한이나 일률적 청산 형태(고정 타임컷 강제, 정적 헤지 금지 등)를 두지 않으며, **통계적 자유도, 조정한 파라미터 수, 조건 분기 수, 선택한 피처 수**로 복잡도를 통제한다.
- **Forecast와 Position의 분리:** 모든 전략은 순수 예측 신호 생성(`compute_forecast`)과 포지션 변환(`signal_to_position`)을 2개 함수로 분리 구현하여 신호의 예측력과 집행·회전율 최적화를 독립 평가한다(`03 §1`).
- **경제적 서사의 역할:** Top-down과 Bottom-up, 순수 통계적 엣지(StatArb 등)를 모두 허용한다. 경제적 서사의 유창함은 통과 가산점이 아니며, 서사는 **반증 가능한 보조 예측(falsifiable auxiliary predictions)과 경쟁 가설을 도출**하는 도구로 사용한다.

### 3.2 아카데믹 알파와 독점 알파의 공존

- **독점·구조적 알파:** 미시구조, 참여자 제약, 크로스자산 전이, 장중 경로, 상관관계 붕괴 등 비자명한 비효율을 발굴한다.
- **아카데믹 알파 (Academic Alpha):** 이미 학계에 문서화된 스타일 프리미아(Value, Momentum, Carry, Defensive/Low-Risk, Reversal)라도 시장에 행동 편향·위험 이전·비이윤 목적 참여자(‘반대편’)가 상존하는 한 지속 수익이 가능하다. 원 논문을 그대로 베끼지 않고 **4축 신호 확장(측정 정교화·모달리티 전환·네트워크 확장·멀티에셋 스필오버)**으로 정제하며, '퀀트 윈터' 시기의 스타일 스프레드를 추적해 조기 폐기를 방지한다(`06 §3.4`).

## 4. 평가와 리스크 철학: 다층 목적함수 · 회계 규율 · Line-Item Risk 방어

### 4.1 순수익 회계 및 보고 규율

공통 계좌 수익률의 정의, 자본·통화·연율화·무위험수익률·비용 회계·Benchmark를 명시한다. 순수익은 가격손익, 배당/Carry/Funding, 수수료, 스프레드/슬리피지, 시장충격, 차입·롤 비용을 중복 없이 반영한다. 마진 대비 수익률만 보고 계좌 자본 대비 리스크를 생략하지 않는다. 비정규성·Fat Tail·시계열 의존성을 기본 전제로 하여 신뢰구간과 VaR/ES(손실 분포·시간축·부호·표본 명시)를 보고한다.

### 4.2 4계층 다층 목적함수

단일 지표(예: IS Calmar 또는 단순 Sharpe)의 직접 최대화는 Tail-Hacking과 과적합을 유발한다. 신규 OS는 다음 **4계층 평가 체계**를 적용한다.

| 계층 | 명칭 | 핵심 평가 항목 | 역할 |
|---|---|---|---|
| **Layer 1** | Hard Constraints | 데이터/4-시각 무결성, Sandbox Audit 통과, 보수 비용 바닥선(`Cost Floor`), 계좌 자본 기준 MaxDD 캡 | 미달 시 즉시 기각 |
| **Layer 2** | Economic Evidence | Stage 1 순수 시그널 예측력 및 RPT(회전율당 기대총수익), Stage 3 순기대수익 하한 $\mathrm{LCB}_{95}(\hat{\mu}_{\text{net}})$, Breakeven Cost & Latency Surface | 거래 가능 엣지 판정 |
| **Layer 3** | Robustness | 작동 레짐 조건에 부합하는 기간별/사건별 일관성, 이웃 파라미터 고원(Plateau) 중앙 안정성, 위약/셔플 검정, 극단일 제거 감사 | 과적합·우연 배제 |
| **Layer 4** | Portfolio Utility | HAC-조정 Net Sharpe, Calmar, ES/VaR, 기존 포트폴리오 대비 증분 효용 $\Delta J = J(P \oplus B) - J(P)$, Conditional Tail Beta(표본 충분 시) | 최종 선별 및 배분 |

- **포트폴리오 효용 함수 기준식:**
  $$J(P) = \text{SR}_{\text{net}}(P) - \lambda_{\text{ES}} \cdot \max\!\left(0, \frac{\text{ES}_{95}(P)}{\text{ES}_{\text{limit}}} - 1\right)$$
- **Line-Item Risk 방어 (`DIVERSIFIER_SLEEVE`):** 다른 전략이 '지그(zig)'할 때 '재그(zag)'하는 진정한 분산투자 수단은 단독 성과표(Line-item)로 보면 지루하거나 손실 구간이 길어 조기 폐기되기 쉽다. 기존 포트폴리오 $P$의 최악 10% 손실 구간에서 방어력을 보이거나 $\Delta J(P \oplus B) > 0$에 크게 기여하는 전략은 단독 Sharpe 컷을 완화하는 전용 `DIVERSIFIER_SLEEVE` 경로로 보존한다.
- **기존 Crypto 목표 보존:** `Calmar >= 2 또는 Sharpe >= 1`은 Legacy `crypto_research` Stage 3 기준으로 보존하고, `Calmar >= 5` (Crypto MDD $\le 30\%$, KOSDAQ MDD $< 8\%$)는 장기 포트폴리오·실운용 희망 목표로 유지한다.

### 4.3 독립적인 리스크 관리 및 Kill Switch

위험 계산은 결정론적 엔진이 수행하고 LLM은 설명·제안만 한다. 초기 실거래는 금지하며, 별도 승인된 Shadow/Canary에서 데이터 지연, 포지션 불일치, API 장애, 비정상 가격, 마진, 비용, 한도 위반을 감시한다. **Kill Switch는 연구 에이전트가 해제할 수 없으며, 모든 Kill Switch는 주문 정지·취소·헤지/청산 절차를 상품별로 정의한다**(무조건 시장가 청산이 안전하다고 가정하지 않는다).

## 5. 승인 경계 · Campaign Envelope 자율 권한 · 정책 수명주기

### 5.1 기존 `crypto_research` 레포 승인 규칙 (보존)

원본 `crypto_research/AGENTS.md`의 규칙을 그대로 유지한다: `spec lock`, `Stage 2→3`, `Stage 3→4`, OOS 개봉, 대량 다운로드, 새 의존성, 구조 변경, `main` 병합은 사용자 승인. `Stage 0→1` 및 `1→2` 자체 전환에는 승인 불필요하나 lock 및 근거 검토 조건 적용.

### 5.2 신규 OS: Campaign Envelope 자율 권한 vs 인간 필수 승인

| 구분 | 업무 범위 | 결정 권한 |
|---|---|---|
| **자율 허용 구역**<br>*(Campaign Envelope 내부)* | 3-Pool 자유 발산, Hard/Soft Triage + Audit Sample, Discovery Cross-EDA, Observation/Hypothesis 등록, 결정론적 Spec Lock, Stage 0~3(IS) 실행, Symmetric Autopsy, 사전 범위 내 제한적 수정(max 2회) 및 파생 | **AI 자율 실행** (사전 승인된 예산·정책·Fail-Fast 규칙 내) |
| **인간 필수 승인 구역**<br>*(Hard Promotion Gates)* | ① 신규 캠페인 생성 및 총예산/정책 승인<br>② 평가 기준·통과 Gate·비용 모델 변경<br>③ Stage 3 → Stage 4 (Internal Gate 배치 평가 / Frozen Shadow 승격)<br>④ Stage 5 → Stage 6 (Canary·실자본 투입 및 Risk Limit 변경)<br>⑤ 대량 신규 데이터 수집 및 원본 `crypto_research` 레포 수정 | **Human CIO 단독 승인** |

### 5.3 정책 수명주기 및 Fail-Fast 중단 조건

- **정책 수명주기:** 모든 연구 정책(통계 Gate, 비용 모델, 레짐 정의, 평가 기간, 보상 정책) 변경은 `PROPOSED → REVIEWED → APPROVED → ACTIVE → RETIRED` 상태와 정책 해시를 사용한다. 변경자는 자기 변경을 단독 승인하지 않는다. 실험 결과를 본 이후의 정책 변경은 반드시 새 버전으로 등록한다.
- **Fail-Fast 중단 조건 (과정 결함 중심):** 유효한 가설의 연속 통계적 기각은 정상 결과로 기록하며 중단하지 않는다. 다음 **과정 결함** 시에만 자동 일시정지/중단한다: ① 동일 구현 오류(`INVALID`) 3회 연속, ② 데이터 무결성 또는 4-시각 `Market Clock` 위반, ③ 실질적 중복 조합 반복, ④ 4종 예산 소진, ⑤ 권한 경계/봉인 데이터 접근 시도(즉시 캠페인 격리 및 Incident 기록).

## 6. 책임 분리 및 사고 대응

- **Human CIO:** 헌장, 캠페인 예산, 정책 버전 승인, Shadow/Canary/실운용 최종 승인.
- **Own-Quant Dev Worker (`quant-dev`):** 발산, EDA, 구현, IS 실행, Symmetric Autopsy. Zone B·C 및 라이브 웹 검색 접근 불가.
- **Independent Evaluator & Shadow (`quant-eval`):** 동결된 후보의 Tier B Trusted Runner 평가, Prospective Vault 적재, Frozen Shadow 운영.
- **WQ Commercial Worker (`wq-user`):** GenomicWQB 기반 수식 탐색·보상 원장 운영. 자체 투자 영역과 완전 분리.
- **사고 대응:** OOS 누출, 결과 조작, 권한 위반, 비용 오류는 `Incident Registry`에 기록하고 영향받은 Lineage·모델·Wiki 스냅샷을 즉시 격리한다. 사후 보정으로 누출이 없었던 것처럼 주장하지 않는다.