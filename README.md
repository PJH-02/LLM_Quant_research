# LLM Quant Research OS (V4.3.1-E1)

AI 모델이 직접 시장을 관측하고, 가설을 세우고, 코드를 구현·검증해 **거래 가능한 전략 후보(`LIVE_PILOT_READY`)** 또는 **WorldQuant BRAIN 제출 가능 알파(`SUBMITTABLE`)**를 보고하는 로컬 연구 시스템입니다. 시장 데이터 수집과 보관은 별도 프로그램이 담당하며, 이 시스템은 제공된 데이터를 연구와 평가에 사용합니다.

> 이 저장소의 어떤 결과도 수익을 보장하지 않습니다. 실거래 주문, 자동 배포, BRAIN 자동 제출은 **의도적으로 구현하지 않습니다**.

---

## 문서 읽기 순서 (신규 팀원 온보딩)

1. **[최신 설계 (`docs/01_ARCHITECTURE.md`)](docs/01_ARCHITECTURE.md)** — Zone A/B/C 구조, EVRL·WQ 파이프라인, 디렉토리 맵, 구현된 CLI 진입점
2. **[구현 의도 (`docs/02_DESIGN_INTENT.md`)](docs/02_DESIGN_INTENT.md)** — `UD-01`~`UD-04` 확정 결정, `C:/QuantResearchOS` 분리 이유, 불변 가드 원칙
3. **[잔여 작업 (`docs/03_REMAINING_WORK.md`)](docs/03_REMAINING_WORK.md)** — 실운영 전 필수 코드·인프라 Blocker, 후속 하드닝, 보류 과제(rclone·KR·협업)
4. **[팀원 협업 방안 (`docs/04_TEAM_COLLABORATION.md`)](docs/04_TEAM_COLLABORATION.md)** — 로컬 세팅, Git 공유 vs 로컬 격리, 연구 결과 교환, 3계열 AI 에이전트 규칙

> 코딩 에이전트 규칙은 [`AGENTS.md`](AGENTS.md) 및 [`CLAUDE.md`](CLAUDE.md)에 있습니다.  
> 이전 상세 설계 정본(`00`~`11`), `plans/`, `reviews/`, 아카이브는 작업 트리에서 정리되었으며 Git 이력(`b0e3cf0`)에 보존되어 있습니다.

---

## 현재 상태 (`2026-12-22`)

- **개발 완료**: Phase 0–3 전체 **32/32 태스크** 구현 및 교차 계열 검증·`main` 병합 완료 (`b0e3cf0`).
- **실운영 준비**: **아직 즉시 가동 불가.** 구독 CLI 모델 ID 매핑, WQ 실행 CLI 추가, Docker Desktop 기동, `C:/QuantResearchOS` Zone 부트스트랩, `policies/trust_anchors.yaml` 공개키 등록, WQ 계정·Persona 인증 등이 남아 있습니다. 상세 체크리스트는 [`docs/03_REMAINING_WORK.md`](docs/03_REMAINING_WORK.md)를 확인하세요.

---

## 저장소 구조

```text
LLM_Quant_research/
  README.md                   # 프로젝트 개요 및 온보딩 진입점
  AGENTS.md, CLAUDE.md        # AI 코딩 에이전트 규칙
  docs/                       # 01 최신 설계 · 02 구현 의도 · 03 잔여 작업 · 04 협업 방안
  src/                        # 런타임 Python 패키지
    core/                     # 계약·스키마·예산·구독 CLI 게이트웨이·프롬프트/컨텍스트 컴파일러·Zone
    registry/                 # append-only SQLite 원장 + 마이그레이션
    adapters/                 # crypto_legacy (read-only) · genomic_wqb (no-submit)
    research/                 # knowledge · observation · hypothesis · map · cycle · diagnosis
    evaluation/               # sandbox(Docker Tier A) · statistics · own_judge · zone_b · freeze
    silos/                    # crypto · worldquant · korea(대기)
    collaboration/            # commit-reveal export · import/quarantine · storage(rclone 보류)
  skills/                     # 런타임 프롬프트 템플릿 20종 (SHA-256 고정 — 수정/이동 금지)
  policies/                   # 런타임 정책 YAML
  knowledge/                  # Pool A/B/C 지식 원자 및 코퍼스 매니페스트
  scripts/                    # Windows Zone 부트스트랩·ACL·rclone 스크립트
  tools/                      # dev_gate.py · review_attest.py · validate_dag.py
  tests/                      # unit · invariants · security · pipeline · prompt_fixtures
```

---

## 빠른 시작 (Windows 11 · PowerShell 5.1)

```powershell
uv sync --dev
$env:PYTHONUTF8 = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:POLARS_MAX_THREADS = "4"
$env:OMP_NUM_THREADS = "2"

# 정적 검사 · 금지 AST 감사 · 전체 테스트 (Docker 미기동 시 --skip-docker)
uv run python tools/dev_gate.py --repo-check --skip-docker
```

- 외부 고정 저장소 `crypto_research`(`59e13d6`) 및 `GenomicWQB`(`2f57dd2`)는 읽기 전용 의존성이며 수정하지 않습니다.
- 저장소 경로에 비ASCII 문자(`박제형`)가 포함되므로 `pyproject.toml`의 `dev-mode-exact = true`와 `editables>=0.6`을 유지해야 합니다.
