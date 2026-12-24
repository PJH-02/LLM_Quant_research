# 04. 팀원 협업 방안 및 신규 온보딩 (Team Collaboration)

---

## 1. 신규 팀원 온보딩 읽기 순서 (5단계)

저장소의 모든 문서를 찾을 필요 없이 아래 순서만 읽으면 됩니다.

1. [`../README.md`](../README.md): 프로젝트 개요, 폴더 구조, 빠른 검증 명령
2. [`01_ARCHITECTURE.md`](01_ARCHITECTURE.md): 최신 설계(Zone A/B/C, EVRL, WQ 2계층, 모듈 맵)
3. [`02_DESIGN_INTENT.md`](02_DESIGN_INTENT.md): 왜 이렇게 설계했는지(`UD-01`~`UD-04`, 불변 가드)
4. [`03_REMAINING_WORK.md`](03_REMAINING_WORK.md): 현재 실운영 Blocker 및 남은 과제
5. **본 문서 (`04_TEAM_COLLABORATION.md`)**: 로컬 개발 환경·팀 공유·AI 코딩 에이전트 협업 규칙

---

## 2. 로컬 개발 환경 세팅 (Windows 11 · PowerShell 5.1)

```powershell
# 1) 의존성 설치 (비ASCII 경로 대응을 위해 pyproject.toml의 dev-mode-exact=true 유지)
uv sync --dev

# 2) 권장 환경변수 (UTF-8 및 RAM/스레드 상한)
$env:PYTHONUTF8 = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:POLARS_MAX_THREADS = "4"
$env:OMP_NUM_THREADS = "2"

# 3) 저장소 전체 품질 게이트 (Docker 미기동 시 --skip-docker)
uv run python tools/dev_gate.py --repo-check --skip-docker
```

- **PowerShell 5.1 규칙**: 명령 연결은 `&&` 대신 `;` + `$LASTEXITCODE` 검사를 사용하며 `<<` heredoc을 쓰지 않습니다.
- **외부 고정 저장소**: `crypto_research`(`59e13d6`)와 `GenomicWQB`(`2f57dd2`)는 각 팀원 PC에 읽기 전용 체크아웃으로 유지합니다. 어떤 작업에서도 두 저장소를 수정하지 않습니다.
- **짧은 basetemp 주의**: Windows MAX_PATH(260자) 제한 때문에 `test_quarantine_file_names_are_bounded[155]`가 긴 `%TEMP%`에서 실패할 수 있습니다. 필요 시 `--basetemp .pt`처럼 짧은 경로를 지정하고 완료 후 삭제하세요.

---

## 3. Git 공유 범위 vs 로컬 격리 범위 (`C:/QuantResearchOS`)

팀원들이 코드를 함께 개발하면서도 서로의 비밀키·원장·봉인 데이터가 섞이지 않도록 **공유 자산**과 **로컬 전용 자산**을 분리합니다.

| 구분 | 위치 | Git 공유 | 이유 |
|---|---|---|---|
| 하네스 소스·정책 스키마·스킬 프롬프트·지식 원자·테스트 | `LLM_Quant_research/` | ✅ 공유 | 팀 전체가 동일한 규칙·코드로 연구/개발 |
| 런타임 SQLite 원장, 캐시, 세션 쿠키, WQ Fernet 볼트 | `C:/QuantResearchOS/zones/{zone_a,zone_b,zone_c}` | ❌ 로컬 전용 | `UD-02` 로컬 평가 원칙 + 비밀/쿠키 유출 차단 + NTFS ACL 격리 |
| OOS 평가용 봉인 디렉토리 및 외부 대용량 데이터 | `C:/QuantResearchOS/zones/zone_b/sealed_vault`, `G:/ALPHA_DATA` | ❌ 로컬 전용 | OOS 평가 입력은 Zone B에 격리하고 대용량 파일은 Git 공유에서 제외 |
| Ed25519 동결 승인 개인키 | 저장소·Zone **외부** 안전한 경로 | ❌ 개인 전용 | 공개키만 `policies/trust_anchors.yaml`에 등록 |
| 팀원 간 연구 아이디어·Lesson·요약 공유 | 별도 비공개 Git 교환 저장소 (`own-research-exchange`, `wq-research-exchange`) | ✅ 헌장 서명 후 교환 | 코드 저장소 히스토리를 오염시키지 않고 검증된 Export 레코드만 교환 |

---

## 4. 팀원 간 연구 결과·아이디어 교환 절차

`src/collaboration/` 모듈은 팀원이 각자 로컬 원장에서 수행한 연구를 **사후 공유**하기 위해 설계되었습니다(`UD-02`).

1. **초기 모드 (`SOLO_INDEPENDENT_SESSIONS`)**: 헌장 서명 전에는 `policies/peer_acl.yaml`이 외부 피어 Import/Export를 fail-closed로 차단합니다.
2. **멀티 연구자 전환 (`MULTI_RESEARCHER`)**:
   - 모든 팀원이 사용권·ACL·공유 평가 정책 헌장에 동의하고 `external_peers_charter_signed: true`, `mode: "MULTI_RESEARCHER"`로 전환합니다.
   - `external_peers`에 팀원 식별자와 `own_artifact_dir` / `wq_artifact_dir`을 등록합니다.
   - `C:/QuantResearchOS/exchange/{own,wq}-research-exchange`에 비공개 교환 저장소를 클론합니다.
3. **교환 규칙**:
   - `src/collaboration/export/commit_reveal.py`로 스키마 검증 및 해시 고정된 Export 레코드만 내보냅니다.
   - `src/collaboration/ingest/importer.py`가 해시·크기·ACL·스키마를 검증하고 이상 레코드는 격리(quarantine)합니다.
   - Zone B 원시 OOS 데이터나 WQ 비밀키/세션 쿠키는 어떤 경우에도 교환 저장소에 올리지 않습니다.

---

## 5. AI 코딩 에이전트 3계열 협업 규칙

이 저장소에서 여러 AI 코딩 에이전트를 함께 쓸 때는 **구현자와 검증자의 모델 계열 분리**를 유지합니다.

| 역할 | 담당 모델 계열 | 책임 |
|---|---|---|
| **오케스트레이터** | `google` (`antigravity / gemini-4-neon`) | 작업 분해, 워크트리/워커 배정, 게이트 확인, 병합 조율 (소스 코드 직접 수정 지양) |
| **설계·명세 보완** | `anthropic` (`claude / claude-opus-5-5 medium`) | 아키텍처 정리, 리팩토링 명세, 경계 계약 검증 |
| **고난도 구현** | `openai` (`codex / gpt-6.2-sol`) 또는 `anthropic` (`claude / opus-5-5`) | 복잡한 코어/보안/리팩토링 구현 |
| **중·저난도 구현** | `anthropic` (`sonnet`) / `google` (`hydrogen`) / `openai` (`gpt-6-luna`) | 제한된 범위의 기능·테스트·정리 작업 |
| **교차 계열 리뷰어** | 구현자와 **다른 계열** (`gemini-4-neon`, `opus-5-5`, `gpt-6.3-astra`) | read-only 적대적 코드 리뷰, 불변 원칙 위반 점검, 테스트 검증 |

- 모든 코드 변경은 병합 전 `uv run python tools/dev_gate.py --repo-check --skip-docker` 통과(exit `0`)를 기본 조건으로 합니다.
- `skills/**/*.md`는 `policies/skill_manifest.yaml`로 SHA-256이 고정되어 있으므로 임의로 편집·이동하지 마세요.
- `AGENTS.md`(공통 규칙) 및 `CLAUDE.md`(Anthropic 에이전트 보충 규칙)를 항상 우선 준수합니다.
