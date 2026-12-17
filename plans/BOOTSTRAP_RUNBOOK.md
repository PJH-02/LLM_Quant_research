# Bootstrap Runbook — 1회성 인간 운영 및 자격증명 주입 체크리스트

이 문서는 AI 오케스트레이션으로 코드 구현이 진행되는 동안 **Windows 관리자 권한, 실계정 자격증명, OAuth 인증, 외부 시스템 실행 확인** 등 물리적으로 사람만 수행할 수 있는 8개 항목만 모은 실행 매뉴얼이다. 오프라인 CI 테스트 및 코딩 자체는 이 체크리스트 없이도 100% 진행된다.

---

## 1. Pre-Flight: 구독 CLI 및 런타임 도구 점검 (`T0_01` 착수 전)
- [ ] PowerShell에서 `uv --version`, `docker --version`, `git --version` 확인.
- [ ] Orca Desktop에서 `agy`, `claude`, `codex` 에이전트가 모두 로그인 및 정상 응답하는지 확인 (`claude` 바이너리가 Windows PATH에 없다면 Anthropic 로그인 후 Orca 설정 또는 PATH 연결).
- [ ] `wsl -l -v` 확인 후 Docker Desktop을 실행 상태로 유지.

## 2. Docker Desktop 메모리 상한 설정 (`T1B_05` 실행 전)
16GB RAM 호스트에서 Tier A 샌드박스 OOM을 방지하기 위해 `%USERPROFILE%\.wslconfig`를 생성/수정한다:
```ini
[wsl2]
memory=4GB
processors=4
swap=2GB
```
설정 후 PowerShell에서 `wsl --shutdown` 실행 후 Docker Desktop 재시작.

## 3. Windows Zone A / B / C 계정 및 NTFS ACL 적용 (`Phase 0` 라이브 활성화 시)
1. **관리자 권한 PowerShell** 실행.
2. 생성된 스크립트 실행:
   ```powershell
   cd C:\Users\박제형\Desktop\LLM_Quant_research
   .\scripts\bootstrap_zones_windows.ps1
   ```
   - 로컬 사용자 `quant_dev`(Zone A), `quant_eval`(Zone B), `wq_user`(Zone C) 생성 및 `C:\QuantResearchOS\zones\{zone_a,zone_b,zone_c}` NTFS `icacls` 상속 차단·개별 권한 부여.
3. 교차 접근 거부 검증 실행:
   ```powershell
   .\scripts\verify_zone_acl.ps1
   ```

## 4. `crypto_research` 데이터 루트 확인 (`T1B_01` 라이브 검증 전)
- [ ] `C:\Users\박제형\Desktop\crypto_research\config\local.toml`에 `data_root`와 `data_root_id`가 실제 외장/로컬 데이터 루트와 일치하는지 확인 (`$env:ALPHA_DATA_ROOT`).
- [ ] `uv run python -m silos.crypto.o0_audit` (구현 후) 실행 시 원본 레포 `git status` 변경 `0` 확인.

## 5. Zone C WorldQuant BRAIN 자격증명 및 Persona 인증 (`W0` 완료 후 `W0.5` 가동 전)
- [ ] `policies/wq_accounts.yaml`에 계정 **별칭(`alias`), 역할(`standard` | `research_consultant`), region/universe/delay**만 기록한다 (비밀번호·쿠키 절대 기재 금지).
- [ ] `wq_user` 컨텍스트에서 Zone C 암호화 볼트 CLI를 실행해 비밀번호 등록:
  ```powershell
  uv run python -m adapters.genomic_wqb.vault add-account --alias <ALIAS>
  ```
- [ ] `research_consultant` 계정 포함 각 계정 1회 수동 Persona 얼굴/이메일 인증 완료 후 `seconds_to_expiry` 확인.

## 6. `G:` 드라이브 Zone B Prospective Vault 및 스케줄러 등록 (`Phase 0` 라이브 수집 전)
- [ ] `G:\QuantResearch_ZoneB_Vault` 폴더 생성 및 `quant_eval` 전용 NTFS ACL 확인 (`G:` 여유 용량 ≥ 50GB 확인).
- [ ] 관리자 PowerShell에서 일일 수집 스케줄러 등록:
  ```powershell
  .\scripts\register_prospective_task.ps1
  ```
- [ ] Disk Alert 임계치(여유 20GB 미만 또는 85% 초과) 도달 시 알림 수신 및 Step 7의 `rclone` 오프로드 실행.

## 7. Google Drive 5TB `rclone` 설치 및 Zone별 분리 인증 (`Phase 3` `T3_07` 또는 `G:` 용량 초과 시)
- [ ] Windows 네이티브 `rclone` 설치 (`WinFsp` 설치 불필요):
  ```powershell
  winget install Rclone.Rclone
  ```
- [ ] Zone A/B/C 별도 설정 파일로 OAuth 인증:
  ```powershell
  .\scripts\setup_rclone_zones.ps1
  ```
  - `zone_a_gdrive.conf`, `zone_b_vault_gdrive.conf`, `zone_c_gdrive.conf` 분리 생성.

## 8. Phase 3 선택 활성화 게이트 (필요 시점에만)
- **Korea 사일로 `ACTIVE` 승격 (`T3_05`)**:
  1. 보유 Korea 데이터 PIT 실사 리포트(`policies/korea_activation_status.yaml`) `pit_audit_passed: true` 확인.
  2. 외부 트레이딩 시스템에서 KRX 선물·USD/KRW·ETF 실거래 실행 지원 확인 후 `policies/silo_backlog.yaml`의 `korea.external_execution_confirmed: true` 수동 서명.
- **외부 연구자 협업 (`T3_06`)**:
  1. 비공개 교환 Git 저장소 2개 생성 (`own-research-exchange`, `wq-research-exchange`).
  2. 참여자 간 IP·데이터·탈퇴 권리 합의 완료 후 `policies/peer_acl.yaml`에 `charter_signed: true` 및 참여자 SSH/Git ID 등록.
