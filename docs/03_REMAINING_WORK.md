# 03. 잔여 작업 및 실운영 Blocker (Remaining Work)

> 기준일: 2026-12-25
>
> 본 저장소는 **32/32 태스크, Astra 적대적 리뷰(`7ca0c90`) 수용 P0/P1 하드닝, `P0 #2`(WorldQuant Zone C CLI & 볼트 CLI), `P1-4-CLI-FIX`(`codex`/`agy` 실호출 어댑터 수정)가 구현·교차 계열 검증**된 상태입니다. 다만 아래 "결정이 필요한 열린 항목"의 기능은 아직 없거나 연결되지 않았습니다.
>
> 실제 라이브 운영 전 남은 핵심 항목은 **사용자 1회 인프라·로그인 부트스트랩(P1)**, **사용자 제외(보류) 항목인 WQ 계정 등록·Persona 인증 및 실연동 스모크**, 그리고 **실데이터 `G:\ALPHA_DATA` 1회성 인벤토리·노출 이관**입니다.

---

## Own 연구 실행 절차

**어느 셸에서 실행하나**: 8·9번(`zone-b-eval`)만 **관리자 PowerShell**, 나머지는 모두 **일반 PowerShell**입니다. 원장과 산출물은 저장소의 `local/`에 둡니다(커밋 금지).

> **이 구성은 프로그램을 나눌 뿐 사람을 나누지 않습니다.** 일반 셸에서 도는 LLM CLI는 봉인 데이터를 읽을 권한이 없습니다. 그러나 같은 사용자는 언제든 관리자 셸로 볼트를 열 수 있으므로, OOS를 미리 보지 않는 것은 사용자의 책임입니다. 실제 ACL이 이렇게 동작하는지는 아직 관리자 셸에서 확인하지 않았습니다.

**준비**: 아래 P1의 1~4번(Docker, Zone, 신뢰 앵커, CLI 로그인). 두 셸 모두 저장소 루트에서 먼저 실행합니다. `<...>`는 실제 값으로 바꿉니다.

```powershell
$env:PYTHONUTF8 = "1"
```

1. **연구 실행** (일반). 구현과 리뷰는 서로 다른 계열이어야 하므로 두 계열 이상의 CLI가 필요합니다. 카드별 상태는 출력된 JSON의 `card_outcomes`에 있습니다.
   ```powershell
   uv run python -m research.cycle.cli run --memory-mode split --cycles 1 --data-root G:/ALPHA_DATA --ledger-path local/own.sqlite --json
   ```
   `agy`가 없으면 대신 다음을 실행합니다(Claude가 구현, GPT가 리뷰).
   ```powershell
   uv run python -m research.cycle.cli run --routing-config policies/model_routing_gpt_claude.yaml --memory-mode split --cycles 1 --data-root G:/ALPHA_DATA --ledger-path local/own.sqlite --json
   ```
2. **후보 확인**: 결과의 `freeze_pending`에 카드가 있을 때만 계속합니다. 없으면 여기서 끝이며 다음 연구로 넘어갑니다.
3. **평가 계약 작성**: `local/cohort.json`을 만듭니다. 항목 예시는 `tests/pipeline/test_controller_to_zone_b_e2e.py`의 `oos_cohort`입니다. 평가 구간은 `2025-01-01` 이후여야 하며, 시각은 다음 순서를 지킵니다.
   `4번 실행 ≤ signed-at ≤ frozen_at ≤ 6번 실행 < 8번 실행 < evaluation_at ≤ release_at`, 그리고 `평가 구간 끝 ≤ evaluation_at`
4. **동결 요청** (일반). `--signed-at`에는 몇 분 뒤의 UTC 시각을 넣습니다.
   ```powershell
   uv run python -m research.cycle.cli freeze-request --ledger-path local/own.sqlite --card-id <CARD_ID> --cohort-json local/cohort.json --strategy-out local/strategy.py --request-out local/request.json --approver-id human:<id> --signed-at <UTC>
   ```
5. **서명** (일반, 개인키 비밀번호 입력). 요청 내용을 읽고 서명합니다. 이 단계가 사람의 승인입니다.
   ```powershell
   uv run python -m evaluation.freeze sign --request local/request.json --key "$env:USERPROFILE\QuantKeys\human_approver_ed25519.pem" --out local/authorization.json
   ```
6. **동결 기록** (일반, `frozen_at` 이후). 되돌릴 수 없습니다.
   ```powershell
   uv run python -m research.cycle.cli freeze-approve --ledger-path local/own.sqlite --card-id <CARD_ID> --cohort-json local/cohort.json --strategy local/strategy.py --authorization local/authorization.json --bundle-out local/bundle.json
   ```
7. **OOS 데이터 준비**: 봉과 펀딩 parquet은 Zone B 폴더 안에 있어야 합니다. 정산이 하나라도 빠졌다고 확인되면 평가를 시작하지 않습니다.
8. **평가 등록** (**관리자**, `evaluation_at` 이전).
   ```powershell
   uv run python -m research.cycle.cli zone-b-eval --register-only --zone-root C:/QuantResearchOS/zones --ledger-path local/own.sqlite --card-id <CARD_ID> --cohort-json local/cohort.json --strategy local/strategy.py --approved-by human:<id>
   ```
9. **평가** (**관리자**, `evaluation_at` 이후). 전략은 한 번만 실행됩니다. `RELEASE_PENDING`이 나오면 `release_at` 이후 같은 명령을 다시 실행합니다. 이미 끝난 평가는 반복하지 않습니다. PC가 전략 프로세스를 시작하지 못하면 `INVALID`로 끝납니다. 전략에 대한 판정은 아니지만 평가 기회는 쓴 것으로 남으니 다른 무거운 작업을 끄고 실행합니다. 첫 실행은 끝나고 그 뒤의 재실행 검사에서 시작하지 못한 경우도 같습니다. 이유인 `HOST_START_FAILED`는 Zone B 내부 기록에만 남고, 서명된 결과의 `reason_codes`에는 나오지 않습니다. 봉 간격 `--bar-interval-ms`의 기본값은 1분봉(`60000`)이고 Campaign 1은 1분봉만 쓰므로 적지 않아도 됩니다. 실제 봉 간격은 보호된 봉 파일을 열어야 알 수 있고 그 파일은 평가 기회를 쓴 뒤에만 열리므로, 간격이 틀려도 미리 막지 못하고 한 번뿐인 평가를 잃습니다. 1분봉이 아닌 파일은 쓰지 마십시오.
   ```powershell
   uv run python -m research.cycle.cli zone-b-eval --zone-root C:/QuantResearchOS/zones --ledger-path local/own.sqlite --card-id <CARD_ID> --cohort-json local/cohort.json --strategy local/strategy.py --approved-by human:<id> --bars-parquet C:/QuantResearchOS/zones/zone_b/sealed_vault/<봉>.parquet --funding-parquet C:/QuantResearchOS/zones/zone_b/sealed_vault/<펀딩>.parquet --handoff-out local/handoff.json
   ```
10. **보고서** (일반). `LIVE_PILOT_READY`일 때만 보고서가 나오며, 자동화는 여기서 끝납니다(`UD-03`).
    ```powershell
    uv run python -m research.cycle.cli finalize-report --ledger-path local/own.sqlite --bundle-json local/bundle.json --handoff-json local/handoff.json --report-out local/candidate_report.md
    ```

---

## 알려진 한계

- **펀딩**: 정산 간격 열이 없으면 1시간 정산 종목은 연속 7회까지, 4시간 정산 종목은 1회까지 빠져도 알아채지 못합니다.
- **생존 종목**: 구간 전체에 봉이 있는 종목만 시험하므로 상장폐지·신규 종목이 빠지고 결과가 좋게 보일 수 있습니다. Candidate Report에도 적힙니다.

## 결정이 필요한 열린 항목

| 항목 | 현재 상태 | 결정할 사람 |
|---|---|---|
| `A2` 실행(펀딩률 전달, 현물 헤지) | [판정 규칙](tickets/judgement-rules-a2-a3.md)만 확정. `A2` 카드는 실행 전에 멈춤 | 사용자(우선순위) |
| 포지션 계약: "목표가 바뀔 때까지 수량 유지" | 지금은 목표 비중을 비용 없이 유지하는 것으로 계산. 거의 변하지 않는 포지션에서 오차가 큼. 채택하면 새 정책 버전 필요 | 사용자(첫 실제 캠페인 전) |
| 시점별(PIT) 종목 구성과 상장폐지 처리 | 보류. 상장폐지 계약이 없음 | 사용자, 외부 데이터 준비 후 |
| 증거 등급 `P` | 믿을 수 있는 데이터 수집 시각이 있어야 함. 그 전에는 `H` | 사용자와 외부 데이터 수집 담당 |
| 중단된 사이클 이어서 실행 | 보류. 처음부터 다시 실행하며, 중단된 백테스트는 `IS_ATTEMPT`로 남음 | 사용자(우선순위) |
| BRAIN 로그인 후 진행 중이던 시뮬레이션 다시 조회 | 보류. 실제 세션의 동작을 먼저 확인해야 함 | 사용자, 첫 라이브 실행 후 |
| 비슷한 가설 기준(2배, 상관 0.9) | 적용됨. 값은 바꿀 수 있음([설명](tickets/judgement-rules-a2-a3.md) 3절) | 사용자 |
| 적응형 슬롯·재개방 연결 | 부품만 있음. 캠페인 종료 단계와 사전 등록된 반증 계산이 필요 | 사용자(새 기능 승인) |

---

### 시장별 거래 비용 현황 (2026-12-26)

| 시장 | 코드 상태 | 정식 백테스트 전에 필요한 것 |
|---|---|---|
| 코인 | 사용 중. 편도 5bp + 1틱(`src/silos/crypto/factsheet.yaml`) | 과거 시점별 틱 크기, 거래소와 지정가별 수수료 |
| 국장 | 호가 단위 표와 선물 틱 비용만 있고 계산에 연결되지 않음(`src/silos/korea/factsheet.yaml`) | 매도 때 내는 증권거래세, 연도별 호가 단위 |
| 미장, FX | 없음 | 호가 스프레드 자료. 최소 틱은 실제 스프레드가 아니므로 OHLCV만으로는 가정값임 |

---

## P0. 라이브 실행 전 필수 코드·배선 Blocker

### 1. [RESOLVED] 구독 CLI 게이트웨이 모델 ID·바이너리 및 실호출 프로토콜 수정 (`832f81a`, `766b857`)
- `policies/model_routing.yaml`을 실제 CLI 모델 ID(`claude-opus-5-5`, `claude-sonnet-5-5`, `gemini-4-neon-high`, `gpt-6.2-sol` 등)로 갱신하고 `src/core/cli_adapters.py`에 `CLAUDE` 인자 및 Windows 사용자 설치 경로 폴백 탐색(Orca 런타임 최신 버전 포함)을 추가했습니다.
- `P1-4-CLI-FIX`(`766b857`, `35626bf`, 교차 리뷰 `codex / gpt-6.2-sol high` **PASS `0B/0M/0m/0n`**): `codex --skip-git-repo-check --ephemeral`, `agy` `stream-json` 입출력(엄격한 LF 분리, 라인별 디코더 격리, lone surrogate 정규화, `gemini` CLI 폴백 호환, 경계 안전 500자 진단 절단 + 전체 진단 기반 쿼터 감지)을 적용했습니다.
- **실호출 스모크 검증**: `codex`(`gpt-6-luna`, exit `0`, JSON 정상) 및 `agy`(`gemini-4-hydrogen-low`, exit `0`, JSON 정상, 유료 API 키 4종 제거 확인) 통과. `claude`도 실제 연구 사이클에서 호출되었습니다.

### 2. WorldQuant BRAIN (Zone C) 첫 실행 순서

Zone C 구축 후 **본인 Windows 계정으로 관리자 권한 PowerShell 5.1**을 열고 저장소 루트에서 아래 순서대로 한 줄씩 실행한다. 오류가 나면 다음 단계로 넘어가지 않는다. Administrators 권한으로 Zone C에 접근하며, 저장소와 구독 CLI 로그인이 없는 `wq_user`로 전환하지 않는다. `wq_rc_main`은 실제 Research Consultant 계정 전용이다.

**1단계. 계정 등록 (처음 한 번만)**

```powershell
$env:PYTHONUTF8 = "1"
uv run python -m adapters.genomic_wqb.vault init-key
uv run python -m adapters.genomic_wqb.vault add-account --alias wq_rc_main
```

이메일과 비밀번호는 숨김 프롬프트에 입력한다. 새 PowerShell 창을 열 때마다 첫 줄은 다시 실행한다.

**2단계. 로그인** (시뮬레이션 0회)

```powershell
uv run python -m silos.worldquant.cli login --account wq_rc_main
```

Persona가 필요하면 브라우저에서 터미널의 비공개 링크를 열고 얼굴 인증 후 Enter를 누른다. 인증 중 다른 로그인을 시작하지 않는다. 이후 어느 단계에서든 세션이 만료되면 이 명령을 다시 실행한다.

**3단계. 수식 하나 검사** (시뮬레이션 1회)

```powershell
uv run python -m silos.worldquant.cli check --live --account wq_rc_main
```

`rank(-returns)`(USA/TOP3000, delay 1)를 한 번 실행한다. `--expression 'rank(ts_delta(close, 5))'`로 교체할 수 있다. `check_details`의 값·기준·판정과 self/prod 상관을 확인한다. 예제 전략의 검사 실패는 정상적인 결과일 수 있다.

**4단계. 연산자와 데이터 필드 목록 수집** (시뮬레이션 0회)

```powershell
uv run python -m silos.worldquant.cli catalog --live --account wq_rc_main
```

데이터셋이 약 297개라 오래 걸리며, 처음 3개를 받은 뒤 예상 시간이 나온다. 도중에 끊기면 필요할 때 `login`을 하고 같은 명령을 다시 실행한다. 받은 데이터셋은 다시 받지 않는다. 안내된 필드 수와 받은 수가 다른 데이터셋은 빠진 것으로 기록한다. 끝나면 출력의 `path`에 파일 위치가 나온다. 나중에는 `status` 명령으로 다시 볼 수 있다. 그 위치를 아래처럼 한 번 적어 두면 5단계와 7단계에서 같은 파일을 쓴다.

```powershell
$catalog = "<출력에 나온 path>"
```

**5단계. 새 알파 탐색** (시뮬레이션 최대 3회)

```powershell
uv run python -m silos.worldquant.cli evolve --live --account wq_rc_main --campaign-id wq_evolve_first --catalog-file $catalog --sims 3
```

`trials`에는 시도한 수식과 판정, 그 이유(`reason`)가 모두 나온다. `submittable`에는 검사와 추가 확인까지 통과한 알파가 나온다. `unconfirmed`에는 **필수 검사는 모두 통과했지만 뜻이 확인되지 않은 경고가 남은 알파**가 나온다. 성공으로 치지 않으며 목록을 따로 저장하지 않으므로, 알파 ID를 BRAIN에서 찾아보고 아래의 "경고 세 개의 뜻 확인하기"를 진행한다. 3회는 연결을 확인하는 양이다. 통과한 알파가 없어도 정상이다.

**6단계. 알파 하나 다시 판정** (시뮬레이션 0회)

```powershell
uv run python -m silos.worldquant.cli correlation --live --account wq_rc_main --alpha-id <알파 ID>
```

5단계 출력의 `alpha_id` 하나를 넣는다. 상관과 공식 검사를 다시 읽는다. 판정이 `CHECKS_PENDING`이면 잠시 뒤 이 명령으로 다시 확인한다.

**7단계. 문헌에서 후보 만들기** (선택, 시뮬레이션 1회)

```powershell
uv run python -m silos.worldquant.cli w1 --live --campaign-id wq_first --catalog-file $catalog --check-account wq_rc_main
```

먼저 `policies/model_routing.yaml`의 `RESEARCHER` 경로에 지정된 구독 CLI에 로그인한다. 공개 문헌 `knowledge/atoms/pool_a_initial.yaml`로 후보를 만들고 첫 후보 한 건만 검사한다. `--check-account`를 생략하면 생성만 한다. 프롬프트에는 카탈로그에서 카테고리별로 고르게 뽑은 MATRIX 필드 120개만 들어간다.

실제 알파 제출은 어느 단계에서도 하지 않는다. 제출은 BRAIN 화면에서 사용자가 직접 한다.

#### 알아 둘 점과 남은 확인

- 필수 검사가 빠졌거나 검증이 불완전하면 제출 가능으로 판정하지 않는다. 이유는 `reason`에 나온다.
- BRAIN이 시뮬레이션을 받아들이면 그 위치(`/simulations/...`)와 사용한 1회를 바로 Zone C 원장에 기록한다. 이후 세션이 끊겨도 1회를 쓴 것으로 센다. 오류 문구에 위치가 나온다. `recover --live --account wq_rc_main`이 횟수를 쓰지 않고 결과를 이어서 읽는다. 최종 판정이 나온 시뮬레이션만 목록에서 빠진다. `CHECK_UNVERIFIED`나 `CHECKS_PENDING`은 남아서 다음 `recover`가 다시 읽는다. 같은 `check`를 다시 실행하면 1회를 더 쓴다. 단, 응답을 잃은 수식은 다시 보내지 않는다. BRAIN 화면에 없는 것을 직접 확인했다면 `check --repeat-lost`로 다시 보낸다. 429처럼 받아들이기 전에 거절되면 세지 않는다. 계정별 하루 사용량은 UTC 날짜 기준이다. 사용자 한 명이 쓰는 것을 전제로 하므로, 명령 두 개를 동시에 실행하면 마지막 1회를 둘 다 쓸 수 있다.
- [ ] **실연동으로 확인할 것**: 상관 조회 응답의 열 이름(`id`, `correlation`)과 prod의 `max`, 카탈로그 응답 형식, 실패한 시뮬레이션의 이유 문구. 이 항목들은 합성 응답으로만 테스트했다. 형식이 다르면 추정하지 않고 오류를 낸다.
- [ ] **경고 세 개의 뜻 확인하기**: `POOL_ORTHOGONAL`, `POWER_POOL_DESCRIPTION_LENGTH`, `POWER_POOL_DESCRIPTION_FORMAT`의 `WARNING`이 제출을 막는지 근거가 없다. 그래서 이 경고가 있는 알파는 필수 검사를 모두 통과해도 `CHECK_UNVERIFIED`이고, `reason`에 경고 이름이 나온다. BRAIN 화면에서 확인한 뒤 막지 않는다면 `policies/wq_required_checks.yaml`의 `informational`에 추가한다. 그다음 6단계 명령으로 같은 알파를 다시 판정한다. 시뮬레이션 횟수를 쓰지 않는다. 실제 응답 두 개에 모두 `POOL_ORTHOGONAL` 경고가 있었다.
- [ ] **필수 검사 목록 넓히기**: 여러 데이터셋을 쓰는 알파의 실제 응답을 확인해 `IS_LADDER_SHARPE`를 넣었다. `LOW_2Y_SHARPE`와 둘 중 정확히 하나가 `PASS`여야 한다. 다른 지역, universe, delay 0은 실제 응답이 없어 `CHECK_UNVERIFIED`로 남는다.
- [ ] **뉴스·소셜 필드의 회전율 확인하기**: 뉴스 건수는 값이 없는 날을 0으로 보고, 다른 뉴스·소셜 필드는 21일까지 채운 뒤 평균해서 쓴다. 첫 실행의 회전율 158%·165%가 빈 날과 하루치 잡음 때문이라는 설명은 계산으로만 확인했다. 처리한 수식과 처리하지 않은 수식을 한 번씩 `check`해서 회전율과 `CONCENTRATED_WEIGHT`를 비교한다.
- **알려진 제한 (고치지 않음)**
  - 중단된 시뮬레이션의 예산 예약은 `recover`가 10분 뒤에 정리한다. 강제 종료나 정전 뒤에는 10분 넘게 기다렸다가 `recover`를 한 번 실행한다. 그 전까지는 하루 한도가 1회씩 줄어 있다. 정리한 1회는 정리한 날의 사용량으로 센다.
  - 이전 버전의 요청 기록이 있는 PC에서 새 브로커를 처음 시작하면, 가장 최근 요청의 횟수를 그 뒤의 날마다 한 번 더 센다. 그날 한도가 모두 찰 수 있고, 다음 UTC 날짜에는 풀린다.
  - 수식 비교는 공백, 숫자 표기, 의미 없는 괄호, 끝의 세미콜론만 같은 것으로 본다. 주석이나 부호 표기(`x + 0`과 `x + -0`)가 다르면 다른 수식이다. 그런 알파는 `CHECK_UNVERIFIED`로 남을 수 있고, 응답을 잃은 뒤 다르게 적어 보내면 1회를 더 쓸 수 있다.
  - 원장은 같은 종류의 기록이 100,000건이 되면 탐색과 `recover`를 오류로 멈춘다. 하루 380회면 약 264일이고, 재시도가 있으면 더 빠르다. 그 전에 나눠 읽기를 만들어야 한다. 최종 판정이 없는 알파가 쌓이면 `recover`도 매번 오래 걸린다.
- [ ] **WQ 브로커 실제 점검**: 설정, 동시 실행 3개, `recover`까지 브로커에 연결했고, 가짜 BRAIN으로 로그인부터 중지와 복구까지 이어서 시험했다. 교차 계열 리뷰, 관리자 창 점검, 실제 얼굴 확인이 남았다. 순서는 [티켓](tickets/wq-broker.md)의 "Checks by hand"에 있고, 설치와 사용법은 [협업 문서](04_TEAM_COLLABORATION.md) 6절에 있다. 제출은 계속 수동이다.

### 3. [PARTIALLY RESOLVED] Own Crypto Full EVRL + Zone B 통합 실행 CLI & 지식 자동 시딩 (`12f88da`, `aa2853b`)
- [x] `FTSKnowledgeStore.seed_default_atoms()`(manifest 게이트·`BEGIN IMMEDIATE` 멱등) 및 실운영 `build_controller()` 자동 시딩 완료.
- [x] `src/research/cycle/cli.py`: `--mode {lite,full}`, `retrospective`, `reopen-audit`, `freeze-request`, `freeze-approve`, `zone-b-eval`(P0-1B 노출 원장 고정, 평가 시 `--funding-parquet` 필수), `finalize-report`(`Evidence grade: H|P`) 통합 완료.
- [ ] 실데이터 `G:\ALPHA_DATA`에 대한 1회성 `o0_inventory` 및 기존 `crypto_research_ag` 노출 이력(`src/adapters/crypto_legacy/exposure_importer.py`) 이관은 외부 데이터 준비 이후 수행(사용자 명시 보류).

### 4. [RESOLVED] Zone B `ADVANCE` 판정 신뢰 전 필수 보안 하드닝 (`f73a930`, `4607098`)
- [x] **`T2_01 MINOR-1`**: `secrets.randbits(64)` 기반 런타임 컷 무작위화 및 `perturb_seed` 파생(시드 비노출), `_claim_attempt` 이전 사전 검증 완료.
- [x] **`T2_01 MINOR-2`**: `exposure_ledger` 경로·앵커·원장 이력 다이제스트 고정, `record_idempotency` 필수, `exposure_scope_covers_run` 검증, 단일 스냅샷 `ExposureGraph` 재검증 및 Windows `Path.is_absolute()` 경로 차단 완료.

---

## Astra 적대적 리뷰(`7ca0c90`) 조치 요약

- **수용 및 병합 완료**:
  - **P0-01** (`5848201`, `aa2853b`): `FREEZE_PENDING`(`node_id=card_id`, `spec_hash`, `card_version`), UTF-8 SHA-256 `code_hash`, `runs`(`data_manifest_id`, `seed`, `strategy_source`), 실행된 카드 한정 `trials` 연결, Freeze 지표 키 호환(`net_sharpe`/`net_calmar` ↔ `sharpe`/`calmar`) 및 실제 `Controller → Freeze → Zone B → Candidate Report` E2E 테스트 추가.
  - **P0-02 / P0-03 / P1-01** (`4607098`, `aa2853b`): IS/OOS 통합 시뮬레이터(`src/evaluation/simulator.py`) 및 `compute_forecast` 실운영 `CycleController` 연동, `A1`+`A3` 다중 종목·실현 `funding`·엄격한 `math.fsum` 레버리지 검증(`A3` 시뮬레이션은 되지만 판정 통계가 없어 카드는 실행 전에 멈춤)·무손실 epoch-ms 변환 및 `1e-12` parity 테스트 추가.
  - **P0-04 / P1-03** (`684a64e`, `5848201`, `aa2853b`): `CheckStatus` + Stage 3 `required_checks` 차단, Purged Walk-Forward(일별 복리 NAV 수익률), 동시거래 클러스터링 표본 충분성, Block Bootstrap(파산 경로 `-1.0` 보수 반영), Newey-West HAC(`min_t_stat=1.96`, 다일 보유 우회 차단), `cost_margin` + 1.5x/2.0x 리베이트 안전 스트레스 연동.
  - **§10.1 / §13 / §14 (P1-07) / §20** (`12f88da`, `684a64e`, `5848201`, `aa2853b`): `fixed_panels.py` `observation_kind`/`secondary_cells` 다양화(반복 관측 근거·비영 변화·오버플로 방어), `triage.py` 우선순위 재배치(`score`/`sum` 금지 유지), `behavioral_overlap.py`, 동적 `_knowledge_queries`, `evidence_grade`(`H`/`P`) 명시.
- **거부(미구현)**: 개별 전략 `Calmar >= 5` 하드 게이트(리워드 해킹·비상관 포트폴리오 기회 손실), 고정 DSL 강제(자유 Python 유지), 전 전략 일괄 고전 검정(ADF/KPSS/Ljung-Box/QQ/DSR) 강제, V4.3.1 불변 가드 약화.
- **보류(Phase 2)**: 아래 P2 항목 참조.

---

## P1. 사용자 1회 수동 인프라·인증 부트스트랩

| 순서 | 작업 | 현황 / 비고 |
|---|---|---|
| 1 | **Docker Desktop 기동 및 Tier A 이미지 빌드** | **[완료]** Docker Desktop `29.7.2` 기동 확인, `quant-os-tier-a:latest` 빌드 및 라벨(`196f2c3e...`) 검증 완료. Docker 포함 `dev_gate.py --repo-check` 검증(표준 `%LOCALAPPDATA%\Temp` 사용). |
| 2 | **Zone A/B/C 디렉토리 및 NTFS ACL 구축** | 관리자 PowerShell에서 `scripts/bootstrap_zones_windows.ps1 -ApplyDeny -GeneratePassword` 실행. 기존 Zone이 있어도 다시 실행하면 `zone_b/sealed_vault` 등 누락된 디렉토리를 만들고 ACL을 재설정한 뒤 하위 파일까지 검증한다. 실행 전 Zone 계정의 프로세스를 종료한다. |
| 3 | **Ed25519 신뢰 앵커(Trust Anchors) 등록** | #2 이후 관리자 대화형 셸에서 `uv run python -m evaluation.trust_setup --approver-id human:<id> --display-name <이름>` 1회 실행. ACL 확인 후 승인자 키 비밀번호를 두 번 입력한다. 핸드오프 키 생성 후 ACL을 다시 검증하고 공개키를 등록한다. 실패 시 새 키를 삭제하며 기존 등록은 덮어쓰지 않는다. |
| 4 | **구독 CLI 1회 로그인** | 이 PC에서는 `codex`·`agy`·`claude` 모두 호출 확인. 새 PC에서는 사용할 CLI마다 1회 로그인. |
| 5 | **WQ 계정 등록 및 Persona 인증** | 위 P0 2번 순서로 본인이 로그인하고 단일 시뮬레이션과 W1 검사 결과를 Zone C 원장에서 확인한다. 2026-12-25 첫 실행에서 로그인과 `check`는 성공했다. 다음은 4단계 `catalog`다. 실제 알파 제출은 `UD-04`에 따라 BRAIN UI에서만 수동으로 진행한다. |

---

## P2. 후속 하드닝(Deferred Hardening) 및 선택 확장 과제

이전 오케스트레이션 체크포인트(`b0e3cf0` 이전 git 이력)에서 이관된 후속 개선 목록입니다.

### 코드 하드닝 및 테스트 정리
- [ ] `T0_03`: `eda_requests`, `eda_queries` 테이블에 append-only `UPDATE`/`DELETE` 트리거 추가
- [ ] `T0_07`: `src/core/cli_adapters.extract_json_text`의 깊은 중첩 JSON `RecursionError` 방어
- [ ] `T1A_02`: `src/silos/worldquant/judge.py`에서 중첩 `is.requires_submit_only_check` 플래그 점검
- [x] `T1B_09`: `tests/pipeline/test_evrl_lite_2cycles.py::test_evrl_lite_completes_two_full_cycles_end_to_end`에 `@pytest.mark.docker` 마커 추가 (Wave 1 `b4717e4` 완료)
- [ ] `T1B_09`: E2E 원장 검증에서 IS exposure `root_id`/`card_version`/`stage` 교차 확인 보강, Fixture 13 변경되지 않은 mandate 전달 점검
- [ ] `T2_01`: `ZoneBAuditSink` 정체성 재검사와 `os.open` 사이 TOCTOU(`MINOR-3`) 보강
- [ ] `T2_02`: cohort 등록 증명에 `record_idempotency.created_at_utc` 사용, cohort 트리거를 마이그레이션으로 이관, `_writer`/`_reader` 비공개 속성 참조 제거
- [ ] `T2_03`: 위조 `REPORTED` 이벤트 기반 publication 재개 차단, 에러 코드 세분화, 사용된 `trust_anchors` 경로를 원장에 고정, 미테스트 sub-clause 보강
- [ ] `src/evaluation/exposure.py`·`src/research/diagnosis/skill_lifecycle.py` 원장 시각 검증: 두 모듈 모두 호출자가 지정할 수 있는 `created_at_utc`(`mandates`/`verdicts`/`exposures`, `skill_proposals`)를 신뢰하고 있으며(`assert_mandate_change_authorized`, `SkillLifecycleManager`), 현재 `src/`와 `tools/`에는 호출자가 없음. 각 코드를 연결·사용하기 전에 `record_idempotency.created_at_utc` 등 원장이 직접 기록한 시각을 쓰도록 먼저 수정 필요(`exposure.py`는 키 없는 `mandates` 처리 기준 결정, `skill_lifecycle.py`는 주입 시계와 원장 시각의 정합 필요).
- [ ] `T3_01`: T1B_07 Triage `similar_link` 생산자 연결, S16/P14b/unknown-route/unmeasured ratio 등 MINOR/NIT 보강
- [ ] `T3_02`: `skill_lifecycle._commit` 선점 검증 정리, `skill_authorization._as_authorization` 비문자열 `signature_b64` 에러 코드 정비, `test_guard_inventory` AST 정적 확인
- [ ] `T3_04`: judge 불일치 `CHECKS_FAIL` 스냅샷의 `CORR_BLOCKED` 분모 처리 보강
- [ ] `T3_05`: `oos` 디렉토리 가드 직접 테스트 및 Excel/TOSS/datetime 경계 NIT 정리
- [ ] `T3_06`: decode-round/depth 상한 테스트, legacy-row 분기 테스트, `test_quarantine_file_names_are_bounded[155]` 긴 `basetemp` MAX_PATH 회피
- [ ] `T3_07`: same-path different-SHA-256 manifest dedup 단위 테스트(`A4-n1`) 추가
- [ ] `fixed_panels.py`: 정수/문자열 혼합 `window` 별칭 정규화(W1-ATTACK Attempt 3 비차단 minor)
- [ ] **Astra Phase-2 보류 과제**: 실데이터 `G:\ALPHA_DATA` PIT 상장폐지/OI/Basis/Aggressor/Spread 피드 연결(`P1-02`, `P2-01`), 라이브 LLM 5환경 Null/Positive 및 6-arm `A..F` 비교 벤치마크(`P1-05`, `P1-06`), 최소 판별 실험 스크리너(`P1-04`), Feature 캐시/스트리밍/원장 델타 최적화(`P1-08`, §22), `A2` 멀티레그 마진/헤지 회계.
- [ ] `W1-STATS` 비차단 NIT(`n-2`~`n-7`): `effective_primary_rate_bp` 명명 정비, `symbols` 요소 검증, 공용 `_validation` 모듈 추출, Walk-Forward 파산 폴드 `calmar` 일관성(`None` vs `-1.0`).
- [ ] `tools/review_attest.py`: `core.autocrlf=true` 환경에서 병합 후 줄바꿈 차이로 `--verify`가 실패하는 문제 정리 (`.gitattributes` `eol=lf` 등)
- [ ] `tests/unit/test_model_gateway.py`: 부하 시 타임아웃 단언(`1.875s` vs `1.8s`) 간헐 플레이크 확인
- [ ] `P0-2` 후속(`MINOR-4`, `NIT-1`, `NIT-A2-1`): `w2_benchmark.py` `wq_checks` 교차 확인 및 `spec_sha256` 원장 기록, `adapters/genomic_wqb/__init__.py` eager import `runpy` 경고 제거, `vault.py` private helper 가시성 및 observing gateway 결합 정비

### 선택 확장 · 외부 데이터 준비 이후 과제
- [ ] **Korea 사일로(`KR`) 활성화**: `policies/silo_backlog.yaml`에서 로컬 데이터 PIT 감사(`pit_audit_passed: true`) 및 외부 실행 확인(`external_execution_confirmed: true`) 완료 후 전환.
- [ ] **팀원 간 연구 공유 협업 활성화**: `policies/peer_acl.yaml`의 헌장 서명 완료 후 `mode: MULTI_RESEARCHER` 전환, `own_artifact_dir` / `wq_artifact_dir` 및 비공개 Git 교환 저장소 구축.
- [ ] **rclone / Google Drive 실연동 (외부 데이터 준비까지 보류)**: Windows `rclone` 설치(`winget install Rclone.Rclone`), `scripts/setup_rclone_zones.ps1`로 Zone A/B/C OAuth 설정, `--immutable`/`sha256sum`/`size --json` 실드라이브 스모크 테스트, `A3-n2`(`local_ssd_cache_max_gb` 배선)·`A3-n6`(설정 파일 symlink 사전 검사) 필요 시 보완.
