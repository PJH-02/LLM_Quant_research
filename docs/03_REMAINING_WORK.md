# 03. 잔여 작업 및 실운영 Blocker (Remaining Work)

> 기준일: 2026-12-22  
> 본 저장소는 **32/32 태스크가 라이브러리·하네스 레벨에서 구현 및 오프라인 검증 완료**된 상태입니다.  
> 하지만 **지금 즉시 "버튼 한 번으로 실제 AI 전략 리서치 + WQ BRAIN 운영"을 돌릴 수는 없습니다.** 아래 P0(코드·배선 Blocker)와 P1(사용자 1회 인프라·인증 부트스트랩)을 먼저 해결해야 합니다.

---

## P0. 라이브 실행 전 필수 코드·배선 Blocker

### 1. 구독 CLI 게이트웨이 모델 ID 및 바이너리 불일치 (`CRITICAL`)
- **증상 1 (`claude` PATH 미등록)**: 현재 호스트 PowerShell PATH에 `claude` 바이너리가 없습니다. `src/core/cli_adapters.py`는 `CLAUDE_CLI_BIN` 환경변수 또는 PATH의 `claude`만 찾습니다.
- **증상 2 (논리 표시명 → `--model` 직통 전달)**: `policies/model_routing.yaml`에 `"Opus 5.5 medium"`, `"Hydrogen"`, `"6.2 Sol"`, `"6.3 Sol"`, `"GPT Luna"`, `"Gemini Neon"` 같은 표시명이 들어 있으며, `src/core/cli_adapters.py:_cli_args`가 이 문자열을 그대로 `--model <value>`에 넘깁니다. 실제 CLI가 요구하는 모델 ID(`claude-opus-5-5`, `gpt-6.2-sol`, `gemini-4-hydrogen` 등)로 매핑해야 합니다.
- **증상 3 (실제 CLI 스모크 미검증)**: `codex.ps1`/`gemini.ps1` PowerShell 래퍼 호출 및 `agy.exe` vs `gemini.ps1`의 `--model ... -p` + stdin 조합은 실제 구독 계정 상대로 스모크 테스트되지 않았습니다.

### 2. WorldQuant BRAIN (Zone C) 실행 CLI 누락 (`CRITICAL`)
- 구현된 `src/silos/worldquant/w05_baseline.py`, `w1_seeder.py`, `w2_benchmark.py`, `src/adapters/genomic_wqb/headless_runner.py`는 **모두 Python 라이브러리 클래스뿐이며 `__main__` / `argparse` 실행 CLI가 없습니다.**
- 이전 부트스트랩 런북에 적혀 있던 `python -m adapters.genomic_wqb.vault add-account` 역시 **`src/adapters/genomic_wqb/vault.py`에 CLI 진입점이 존재하지 않습니다.**
- 현재 Zone C에서 CLI로 바로 실행 가능한 모듈은 `src/silos/worldquant/manual_submit_cli.py`(수동 제출 결과 원장 기록 전용)뿐입니다.
- 모든 WQ 테스트는 mock HTTP/세션 기반이며, 실제 BRAIN API 응답 스키마와 `GenomicWQB` `wqb_api.py` + `NoSubmitWqbClient` 호환성은 실연동 스모크가 아직 수행되지 않았습니다.

### 3. Own Crypto Full EVRL + Zone B 통합 실행 CLI 부재
- `src/research/cycle/cli.py`는 **EVRL-Lite만** 실행합니다. Full EVRL(`T3_01` 적응형 슬롯/재개방), 절차 회고(`T3_02`), Zone B(`T2_01`)를 한 흐름으로 구동하는 통합 CLI가 아직 없습니다.
- `src/research/cycle/cli.py`는 `FTSKnowledgeStore`를 빈 상태로 초기화하며 `knowledge/atoms/*.yaml`을 자동 인덱싱하지 않습니다.
- 실데이터 `G:\ALPHA_DATA`에 대한 1회성 `o0_inventory` 및 기존 `crypto_research_ag` 노출 이력(`src/adapters/crypto_legacy/exposure_importer.py`) 이관이 실행되지 않았습니다.

### 4. Zone B `ADVANCE` 판정 신뢰 전 필수 보안 하드닝 (`T2_01`)
- **`T2_01 MINOR-1`**: 룩어헤드 검사 지점(cut set)이 결정론적으로 고정되어 있어, 이를 의도적으로 회피하는 전략이 Docker에서 `VALID/ADVANCE`를 받을 수 있습니다. **무작위/비밀 시드화 전까지 라이브 Zone B `ADVANCE` 판정에 의존하면 안 됩니다.**
- **`T2_01 MINOR-2`**: 무관한 새 노출 원장이나 위조 분류 행으로 `INDEPENDENT_OOS` 판정이 세탁될 수 있는 경로를 막아야 합니다.

---

## P1. 사용자 1회 수동 인프라·인증 부트스트랩

| 순서 | 작업 | 현황 / 비고 |
|---|---|---|
| 1 | **Docker Desktop 기동 및 Tier A 이미지 빌드** | 현재 Docker 데몬이 중지 상태. `src/evaluation/sandbox/Dockerfile.tier_a` 빌드 필요. |
| 2 | **Zone A/B/C 디렉토리 및 NTFS ACL 구축** | 관리자 PowerShell에서 `scripts/bootstrap_zones_windows.ps1` 및 `scripts/verify_zone_acl.ps1` 실행. `G:` 드라이브(`G:\ALPHA_DATA`, 약 372.5 GB 여유)는 연결 확인됨. `C:\QuantResearchOS\zones\{zone_a,zone_b,zone_c}` 및 `G:\QuantResearch_ZoneB_Vault`는 아직 미생성. |
| 3 | **Ed25519 신뢰 앵커(Trust Anchors) 등록** | `policies/trust_anchors.yaml`이 의도적으로 비어 있음(`zone_b_handoff_keys: []`, `human_approvers: []`). 저장소·Zone 외부에 암호화된 Ed25519 키쌍 생성 및 공개키 등록 필수(미등록 시 동결·스킬 승인 fail-closed). |
| 4 | **WQ 계정 등록 및 Persona 인증** | `policies/wq_accounts.yaml`의 예시 별칭(`wq_rc_main`, `wq_std_worker_1`)을 실제 계정 정보로 교체, Zone C Fernet 볼트에 자격증명 등록(P0 #2 CLI 추가 후 또는 Python 호출), 계정별 **BRAIN Persona(얼굴/이메일) 수동 인증** 완료. ※ 실제 알파 제출은 `UD-04`에 따라 영구 수동(BRAIN UI 제출 후 `manual_submit_cli.py record`). |
| 5 | **Prospective Vault 스케줄러 등록** | `scripts/register_prospective_task.ps1` 실행으로 일일 Binance 1m·funding·OI 수집 작업 스케줄러 등록. |

---

## P2. 후속 하드닝(Deferred Hardening) 및 선택 확장 과제

이전 오케스트레이션 체크포인트(`b0e3cf0` 이전 git 이력)에서 이관된 후속 개선 목록입니다.

### 코드 하드닝 및 테스트 정리
- [ ] `T0_03`: `eda_requests`, `eda_queries` 테이블에 append-only `UPDATE`/`DELETE` 트리거 추가
- [ ] `T0_07`: `src/core/cli_adapters.extract_json_text`의 깊은 중첩 JSON `RecursionError` 방어
- [ ] `T1A_02`: `src/silos/worldquant/judge.py`에서 중첩 `is.requires_submit_only_check` 플래그 점검
- [ ] `T1B_09`: `tests/pipeline/test_evrl_lite_2cycles.py::test_evrl_lite_completes_two_full_cycles_end_to_end`에 `@pytest.mark.docker` 마커 추가 (Docker 중지 시 `-m "not docker"`에서 실패하는 현상 해소)
- [ ] `T1B_09`: E2E 원장 검증에서 IS exposure `root_id`/`card_version`/`stage` 교차 확인 보강, Fixture 13 변경되지 않은 mandate 전달 점검
- [ ] `T2_01`: `ZoneBAuditSink` 정체성 재검사와 `os.open` 사이 TOCTOU(`MINOR-3`) 보강
- [ ] `T2_02`: cohort 등록 증명에 `record_idempotency.created_at_utc` 사용, cohort 트리거를 마이그레이션으로 이관, `_writer`/`_reader` 비공개 속성 참조 제거
- [ ] `T2_03`: 위조 `REPORTED` 이벤트 기반 publication 재개 차단, 에러 코드 세분화, 사용된 `trust_anchors` 경로를 원장에 고정, 미테스트 sub-clause 보강
- [ ] `T3_01`: T1B_07 Triage `similar_link` 생산자 연결, S16/P14b/unknown-route/unmeasured ratio 등 MINOR/NIT 보강
- [ ] `T3_02`: `skill_lifecycle._commit` 선점 검증 정리, `skill_authorization._as_authorization` 비문자열 `signature_b64` 에러 코드 정비, `test_guard_inventory` AST 정적 확인
- [ ] `T3_04`: judge 불일치 `CHECKS_FAIL` 스냅샷의 `CORR_BLOCKED` 분모 처리 보강
- [ ] `T3_05`: `oos` 디렉토리 가드 직접 테스트 및 Excel/TOSS/datetime 경계 NIT 정리
- [ ] `T3_06`: decode-round/depth 상한 테스트, legacy-row 분기 테스트, `test_quarantine_file_names_are_bounded[155]` 긴 `basetemp` MAX_PATH 회피
- [ ] `T3_07`: same-path different-SHA-256 manifest dedup 단위 테스트(`A4-n1`) 추가
- [ ] `tools/review_attest.py`: `core.autocrlf=true` 환경에서 병합 후 줄바꿈 차이로 `--verify`가 실패하는 문제 정리 (`.gitattributes` `eol=lf` 등)
- [ ] `tests/unit/test_model_gateway.py`: 부하 시 타임아웃 단언(`1.875s` vs `1.8s`) 간헐 플레이크 확인

### 선택 확장 · 데이터 수집 이후 과제
- [ ] **Korea 사일로(`KR`) 활성화**: `policies/silo_backlog.yaml`에서 로컬 데이터 PIT 감사(`pit_audit_passed: true`) 및 외부 실행 확인(`external_execution_confirmed: true`) 완료 후 전환.
- [ ] **팀원 간 연구 공유 협업 활성화**: `policies/peer_acl.yaml`의 헌장 서명 완료 후 `mode: MULTI_RESEARCHER` 전환, `own_artifact_dir` / `wq_artifact_dir` 및 비공개 Git 교환 저장소 구축.
- [ ] **rclone / Google Drive 실연동 (데이터 수집 완료 후 보류)**: Windows `rclone` 설치(`winget install Rclone.Rclone`), `scripts/setup_rclone_zones.ps1`로 Zone A/B/C OAuth 설정, `--immutable`/`sha256sum`/`size --json` 실드라이브 스모크 테스트, `A3-n2`(`local_ssd_cache_max_gb` 배선)·`A3-n6`(설정 파일 symlink 사전 검사) 필요 시 보완.
