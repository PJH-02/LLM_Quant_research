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

### 2.1 실행 전 메모리 모드 선택 (`split` / `parallel`)

팀원마다 RAM이 다르므로 연구 실행 전에 백테스트 방식을 직접 고릅니다. 기본값은 없습니다.

```powershell
uv run python -m research.cycle.cli run --memory-mode split --cycles 1 --data-root G:/ALPHA_DATA
```

- 옵션을 생략하면 터미널에서는 RAM·여유 메모리·모드별 종목 한도를 보여주고 묻습니다. 터미널이 아니면 오류로 멈춥니다.
- `--offline-fixture` 실행에도 `--memory-mode parallel`을 직접 적어야 합니다. 합성 데이터는 작아서 나눌 필요가 없으므로 `split`은 거부됩니다.
- **`parallel`**: IS 구간 전체를 한 번에 메모리에 올립니다. 빠르지만 종목 수가 적습니다.
- **`split`**: IS 구간을 최대 90일 조각으로 나누고, 조각마다 카드의 모든 종목을 함께 처리합니다. 느리지만 메모리를 훨씬 적게 씁니다. **16GB PC에서는 `split`을 권장합니다.**
- 고른 모드·RAM·한도는 실행 요약의 `memory`와 각 run 기록에 남습니다.
- `agy`가 없으면 `--routing-config policies/model_routing_gpt_claude.yaml`을 붙입니다. Claude가 연구·구현을, GPT(`codex`)가 리뷰를 맡습니다.
- 이미 끝난 사이클은 같은 원장에서 다른 모드로 다시 실행할 수 없고 오류로 멈춥니다. 두 모드를 비교하려면 `--ledger-path`로 **별도 원장**을 지정하세요.

**RAM별 카드 1개당 최대 종목 수** (`policies/budget_defaults.yaml`의 `compute.memory_modes`)

| RAM | `parallel` | `split` | 근거 |
|---|---|---|---|
| 8GB | 2 | 8 | 추정 |
| 16GB | 4 | 16 | **실측** |
| 32GB | 8 | 16 | 추정 |
| 64GB | 8 | 16 | 추정 |

- RAM은 **설치 용량** 기준이며 올림하지 않습니다. 15GB는 8GB 행, 29GB는 16GB 행을 씁니다. Windows가 15.7GB로 표시하는 16GB PC는 16GB 행입니다. Windows가 아니면 커널이 보고한 용량이 행 크기의 95% 이상이어야 합니다.
- 추정식: `16GB 실측 한도 × RAM / 16`. 단, 실제로 실행해 본 최대 크기(`split` 16종목, `parallel` 8종목)를 넘기지 않습니다. 샌드박스 컨테이너는 RAM과 관계없이 3GB입니다.
- 한도를 넘는 카드는 데이터를 읽기 전에 `HOST_CAPACITY`로 멈추며, 가설 기각으로 기록되지 않습니다.
- 한 캠페인이 IS 시험용으로 등록하는 가설은 모든 사이클을 합쳐 60개까지입니다(`default_campaign_hypotheses`). 개선판과 등록 뒤 구현에 실패한 카드도 셉니다. 넘으면 데이터를 읽기 전에 `HYPOTHESIS_LIMIT`로 멈춥니다. 같은 원장(`--ledger-path`)을 계속 써야 합쳐서 셉니다.
- 카드가 선언한 종목이 데이터에 없거나, 구간의 첫날과 마지막 날에 봉이 없는 종목이 있거나, 필요한 월별 데이터 파일이 없으면 두 모드 모두 `DATA_GAP`으로 멈춥니다. 역시 실행하지 않은 것으로 처리하며, 읽은 봉은 노출로 남습니다. 구간 중간이라도 한 조각(`split`의 구간 단위, 약 84일) 전체에 봉이 없는 종목이 있거나 펀딩 정산 분의 봉이 빠졌거나 다른 종목에는 있는 봉이 일부 종목에만 없으면 같은 이유로 멈춥니다. 모든 종목에서 함께 빠진 짧은 구간은 막지 않고 종목별 개수를 `missing_minutes`에 기록합니다. 구간의 양 끝은 **일 단위**로만 확인하므로, 첫날이나 마지막 날의 일부만 모든 종목에서 함께 빠지면 멈추지 않고 개수만 기록합니다.
- 다음도 `DATA_GAP`입니다. 구간 안에서 **펀딩 정산이 빠졌다고 확인된 경우**(전체 구간 기준. 정산 간격 열이 없으면 8시간 이하의 빈 간격은 알아채지 못합니다), **봉이 체결 시점(다음 봉 종가)까지 확보되지 않은 경우**(`available_ms`), 호가 단위가 없는 종목, 그리고 형식이 잘못된 데이터(열 누락, 중복 봉, 양수가 아닌 종가, 시가·고가·저가·종가·거래량의 빈 값·NaN·무한대·숫자가 아닌 형식, 정확히 분에 맞지 않는 봉 시각 등. 거래량 0은 정상)입니다. 펀딩 시각은 분 단위로 맞춥니다. 정산 분보다 100ms 이내로 늦은 기록은 그 분으로 보고, 그보다 늦으면 잘못된 데이터입니다. 이유에는 종목, 첫 빈 구간, 개수가 나옵니다. `available_ms`가 없는 데이터는 봉 종가에 확보된 것으로 보고 `bar_availability`에 가정임을 기록합니다.
- 데이터 확인은 두 모드 모두 **전략을 처음 실행하기 전에** 끝납니다. 그 뒤의 실패는 전략의 실패로 기록됩니다. 단, PC가 샌드박스 프로세스를 시작하지 못하면(메모리 부족 등) `HOST_START_FAILED`로 멈추고 판정도 시도 횟수도 남기지 않습니다. 첫 실행이 시작되지 못했으면 전략은 한 번도 실행되지 않은 것이고, 재실행 검사 도중이면 앞선 실행은 있었지만 그 결과를 쓰지 않습니다. 어느 쪽이든 읽은 봉은 노출로 남습니다. Docker 데몬 오류처럼 전략의 종료와 구별할 수 없는 실패는 여전히 전략의 실패로 기록됩니다.
- 프로필 `A2` 카드는 필요한 통계(`half_life_and_cusum`)를 계산하는 코드가 아직 없어 구현 호출 전에 `STATISTIC_NOT_IMPLEMENTED`로 멈춥니다. 종목끼리 비교하는 카드(`A3` 또는 `map_cell.compare: CROSS_SECTION`)는 종목이 5개보다 적으면 `TOO_FEW_SYMBOLS`로 멈춥니다. 그래서 16GB PC에서는 `split` 모드로만 돌릴 수 있습니다. 둘 다 판정도 시도 횟수도 남지 않고, 다른 카드의 실행 자리를 차지하지 않습니다. 규칙은 [여기](tickets/judgement-rules-a2-a3.md)에 있습니다.
- AI 호출 하나의 제한 시간은 5분, 코드 작성은 10분입니다(형식 재요청 포함). 넘으면 그 카드만 `ARTIFACT_REJECTED`로 끝나고 사이클은 계속됩니다. 카드가 이미 등록되었으면 `INVALID`로 남고 60개 한도에도 셉니다.
- 구현 계열과 **다른 계열의 리뷰어**를 쓸 수 없거나 그 리뷰어의 오늘 호출 한도가 남지 않았으면 첫 호출 전과 카드 구현 전마다 확인해 `PAUSED_QUOTA`로 멈춥니다. 사이클 도중 어느 호출에서든(형식 재요청 포함) 하루 호출 한도에 걸려도 `PAUSED_QUOTA`로 끝나고 이유가 남으며, 이미 돌린 백테스트 기록과 노출은 유지됩니다. 마지막 교훈 정리(autopsy)에서 걸리면 멈추지 않고 판정만으로 교훈을 남깁니다. 한 계열만 쓸 수 있는 PC에서는 사이클이 시작되지 않습니다.
- 백테스트는 시작 직전에 `IS_ATTEMPT` 이벤트로 원장에 남습니다. 중단되어 실행(run) 기록이 없는 시도는 Candidate Report의 `attempts_without_run`에 서명된 `trials`와 따로 표시됩니다. 이 수는 `REPORTED` 이벤트 시점의 원장에서 다시 셀 수 있어야 하며, 원장으로 확인할 수 없는 운영자 입력(요인 베타, 노출 메모, 제약, 한계, parity)은 리포트에 `unverified_operator_input`으로 표시됩니다.
- 모드와 관계없이 사이클 시작 시 고정 모니터링 패널이 약 4GB를 사용합니다. 8GB PC에서 전체 사이클이 도는지는 확인되지 않았습니다.

**16GB PC 실측** (2026-12-25, 카드 1개의 샌드박스·검증·시뮬레이션, LLM 시간 제외)

| 모드 | 종목 | 시간 | 시작 시 여유 | 최저 여유 메모리 |
|---|---|---|---|---|
| `parallel` | 4 | 109초 | 3.92GB | 1.04GB |
| `split` | 4 | 225초 | 3.41GB | 1.92GB |
| `split` | 8 | 266초 | 3.84GB | 2.06GB |
| `split` | 16 | 243초 | 4.04GB | 1.87GB |

- 같은 PC에서 다른 작업이 돌고 있어 시간은 실행마다 크게 달라집니다(16종목이 295초를 넘긴 적도 있음). 종목 수별 시간 비교에는 쓰지 마세요.
- **`split` 수치는 이전 검증 방식(첫 4종목만, 전체 구간 누수 검사 없음)으로 잰 값입니다.** 지금은 모든 종목을 묶음으로 확인하므로 더 오래 걸립니다. 16종목(4묶음)의 시간과 최저 여유 메모리는 여유 메모리가 4GB에 못 미쳐 아직 재지 못했습니다. 묶음 하나는 `parallel` 한도만큼의 종목을 전체 구간으로 올리므로, 메모리는 `parallel` 4종목과 비슷하게 필요하다고 보세요.
- 16종목 + 최장 look-back(77일)은 검증과 신호 계산까지 552초, 최저 여유 2.41GB였고, 시뮬레이션까지 포함한 값은 재지 못했습니다.
- **시작 전에 여유 메모리 4GB를 확보하세요.** `parallel` 4종목은 여유 3.92GB에서 시작해도 1GB 바로 위까지 내려갔습니다. 메모리 사용을 줄이기 전에는, 여유가 약 2.5GB일 때 시작한 16종목 최장 look-back 실행이 1GB 아래로 내려가 중단되었습니다.

**`split`에서 실행할 수 없는 전략**

아래 경우는 `SPLIT_MODE_STOP`으로 멈춥니다. `HOST_CAPACITY`처럼 **실행하지 않은 것**으로 처리하므로 판정(verdict)도, 시도 횟수(`N_raw`·`N_unique`·`N_hypothesis`)도 남지 않습니다. 이유와 작성된 코드는 이벤트에, 실제로 읽은 봉은 노출(exposure)에 기록됩니다. 미래 정보 누수와, 카드의 모든 종목으로 실행했을 때의 코드 오류는 두 모드에서 똑같이 `INVALID`로 집계됩니다. 일부 종목만 있는 묶음에서 난 오류는 카드 자체에 대해 아무것도 증명하지 못하므로 `SPLIT_MODE_STOP`입니다. 통과한 묶음과 멈춘 묶음은 기록에 남습니다(`split_groups_passed`, `split_group_failed`).

- 과거를 무한히 참조하는 전략: 누적·확장 통계, 데이터 시작 이후의 상태, 진입 시점이 얼마든지 오래될 수 있는 포지션.
- look-back이 110,880분봉(77일)을 넘거나, `LOOKBACK_BARS`를 정수로 선언하지 않은 전략.
- 주문 방식(`propose_orders`) 전략: 기존 엔진이 전체 구간을 한 번에 요구합니다.
- 아래 두 검증에서 선언이 틀렸거나, 확인할 수 없는 전략.

**검증 방식**: 두 가지로 확인합니다. 허용오차는 모두 `1e-12`입니다.

1. **종목 묶음, 전체 구간**: 본 실행 전에 카드의 **모든 종목**을 알파벳순 묶음으로 나누어 차례로 확인합니다. 묶음 크기는 그 RAM의 `parallel` 한도이고(16GB는 4개), 마지막 묶음이 모자라면 앞 종목으로 채웁니다. 묶음마다 구간 전체를 통째로 실행해 `parallel`과 같은 미래 정보 누수 검사를 하고, 조각으로 실행한 결과와 **모든 봉**이 같은지 비교합니다. 포지션이 한 번도 없는 묶음이 하나라도 있으면 확인할 수 없으므로 멈춥니다. 따라서 전략은 어느 묶음만으로도 작동하고 거래해야 합니다.
2. **모든 종목, 경계마다**: 경계 직전 7일을 양쪽 조각에서 각각 계산해 비교합니다. 비교할 봉이 하나도 없는 경계는 같은 것이 아니라 **미확인**이며 멈춥니다. 양쪽 모두 짧은 과거만 보므로, 전체 과거를 쓴 포지션과 다르더라도 서로는 같을 수 있습니다. 그래서 1번이 필요합니다.

**남는 한계**: look-back보다 오래된 의존성이나 조각보다 먼 미래를 보는 누수가 **한 묶음에 함께 들어가지 않는 종목들이 동시에 있어야만** 나타나면 발견하지 못합니다. 묶음보다 많은 종목이 한꺼번에 필요한 규칙이 그렇고, 서로 다른 묶음에만 있는 두 종목 사이의 의존성도 그렇습니다(예: 첫 종목의 포지션이 마지막 종목의 몇 달 전 가격에 좌우되는 경우). 카드 종목 수가 `parallel` 한도 이하이면 묶음이 하나뿐이라 이 한계가 없습니다. 의심되면 RAM이 큰 PC에서 같은 카드를 별도 원장에 `parallel`로 실행해 비교하세요.

**한도를 다시 재고 바꾸는 방법**

1. 무거운 프로그램을 닫고 한도와 같은 종목 수의 카드가 있는 사이클을 일반 터미널에서 실행합니다.
2. 실행하는 동안 다른 터미널에서 여유 메모리(GB)를 확인합니다.
   ```powershell
   while ($true) { [math]::Round((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory / 1MB, 2); Start-Sleep 1 }
   ```
3. 여유가 1GB 아래로 내려가면 **연구를 실행 중인 터미널**에서 `Ctrl+C`를 눌러 멈추고(측정 터미널에서 누르면 측정만 멈춥니다) 종목 수를 줄입니다. 끝까지 1GB 이상이면 그 종목 수가 실측 한도입니다.
4. `compute.memory_modes.by_ram_gb`의 해당 RAM 행에서 `symbols`를 바꾸고 `basis: measured`로 표시한 뒤, 주석과 위 표에 날짜와 수치를 남깁니다. 재지 않은 값은 `estimate`로 둡니다.

**메모리 확보 요령**

- 브라우저, IDE, 메신저처럼 무거운 프로그램을 닫습니다.
- 긴 실행은 AI 코딩 도구 안이 아니라 일반 PowerShell 창에서 시작합니다. 도구가 메모리 부족 시 백그라운드 작업을 멈출 수 있습니다.
- `%USERPROFILE%\.wslconfig`로 WSL/Docker 메모리를 제한합니다. **주의: 적용에 필요한 `wsl --shutdown`은 컨테이너뿐 아니라 WSL에서 실행 중인 모든 프로그램을 즉시 끝내며, 저장하지 않은 작업은 사라집니다. 먼저 WSL 안의 작업을 모두 저장하고 닫으세요.** 샌드박스가 3GB를 쓰므로 4GB 이상으로 두고 파일을 저장한 다음, `wsl --shutdown`을 실행하고 Docker Desktop을 다시 시작합니다.
  ```ini
  [wsl2]
  memory=4GB
  ```
- pytest와 실제 연구 실행을 동시에 돌리지 않습니다.

### 2.2 전략 파일 하나로 빠르게 백테스트하기

전략마다 백테스트 코드를 새로 쓰지 않습니다. `strategies/`에 파일 하나를 만들고 함수 하나만 씁니다.

```powershell
uv run python -m research.backtest prepare --data-root G:/ALPHA_DATA   # 처음 한 번, 약 1분
uv run python -m research.backtest run strategies/trend.py --data-root G:/ALPHA_DATA
```

- `compute_forecast(bars)`는 시간봉을 받아 `ts`, `symbol`, `target_position`(NAV 대비 비중, 음수는 숏)을 돌려줍니다. 한 시각에 돌려준 행이 그때의 **전체 포트폴리오**이고, 다음에 돌려줄 때까지 유지됩니다. 열 설명은 `src/research/backtest.py` 맨 위에 있습니다.
- 대상은 Binance USDT-M 무기한 선물이고, 매달 직전 30일 거래대금 상위 30종목(`--top`)만 거래합니다. 상장 폐지된 종목도 들어 있습니다.
- 미래 정보 누수 검사, 다음 봉 종가 체결, 비관 비용(편도 5bp + 1틱), 펀딩, NAV 계산은 정식 연구와 같은 코드입니다. 누수 검사에서 떨어지면 성과를 계산하지 않습니다. 거래량·펀딩·종목 구성을 미리 보는 경우도 달마다 첫·마지막 결정 시각과 여러 표본 시각에서 다시 계산해 찾습니다. 모든 시각을 확인하지는 않으므로 코드도 직접 읽어 봅니다. 펀딩 자료가 빠진 종목과 달은 거래하지 않고 화면에 이름을 표시합니다.
- `--window`를 빼면 `discovery`(2020-03~2021)와 `is`(2022~2024)를 모두 돌립니다. 2025년 이후는 읽을 수 없습니다.
- **정식 판정이 아닙니다.** 샌드박스 없이 실행하므로 읽어 본 전략 파일만 돌리고, 결과로 후보를 확정하지 않습니다. 시도는 모두 `local/backtest/trials.jsonl`에 남습니다. `best_by_luck`은 쓸모없는 전략을 그 횟수만큼 시험했을 때 우연히 나오는 최고 Sharpe입니다. 같은 아이디어를 정식 연구에 올릴 때는 이 시도 횟수를 함께 밝힙니다.
- 남는 한계: 틱 비용은 종목마다 값 하나(2026-12-09 가격 기준, 폐지 종목은 2bp)를 전 기간에 씁니다. 비중을 유지하는 동안 가격이 움직여 생기는 재조정 거래의 비용은 빠집니다.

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

## 6. WQ 브로커 사용법

**처음 한 번, 또는 코드를 바꿀 때 (설치)**

먼저 Zone C가 있어야 한다. `C:\QuantResearchOS\zones\zone_c` 폴더와 Windows 계정 `wq_user`는 `scripts/bootstrap_zones_windows.ps1`이 만든다([남은 작업](03_REMAINING_WORK.md)의 Zone A/B/C 항목). 없으면 브로커가 시작할 때 오류를 내고 멈춘다.

1. 일반 PowerShell에서 아래 줄을 실행한다. **아무것도 나오지 않아야 한다.** 이름이 하나라도 나오면 설치하지 말고 [티켓](tickets/wq-broker.md)의 HKCU\Environment 항목을 확인한다. 다른 프로그램이 관리자 창에 끼어들 수 있다는 뜻이다.

   ```powershell
   (Get-Item HKCU:\Environment).Property -match '^(COR_|CORECLR_|COMPLUS_)'
   ```

2. 브로커 창을 닫는다. 같은 PowerShell에서 저장소 폴더로 이동해 준비 명령을 실행한다. 저장소가 다른 곳에 있으면 첫 줄의 경로를 바꾼다. 인터넷이 필요하다. 이전 준비 폴더(`wq-stage-...`)는 이때 지워진다.

   ```powershell
   cd "$HOME\Desktop\LLM_Quant_research"
   uv run --frozen python tools/wq_broker.py stage
   ```

3. 출력된 `Start-Process ...` 줄을 같은 창에 붙여 넣고 UAC 창에서 "예"를 누른다. 이때 **저장소의 설치 스크립트가 관리자 권한으로 실행된다.** 다른 프로그램이 고칠 수 있는 파일이므로 출력된 줄의 `-File` 경로가 위 저장소의 `scripts\wq_broker_setup.ps1`인지, 그 파일이 검토한 버전인지 먼저 확인한다.
4. 두 커밋의 ID, 제목, 날짜가 검토한 버전과 맞으면 `y`를 입력한다. 패키지를 내려받아 설치하므로 몇 분 걸린다. 전용 Python은 보호 폴더 안에만 풀리고, PC에 설치된 Python은 바뀌지 않는다.

**매번 시작할 때**

탐색기 주소창에 `C:\Program Files\WQBroker\Start`를 입력하고 **WQ Broker**를 더블클릭한다. UAC 창에서 "예"를 누르면 질문 없이 시작한다. 한도는 하루 380회(CLI가 하루 400회의 95%에서 멈춘다)이고 7일 동안 새 요청을 받는다. 한도를 줄이려면 `policies/wq_accounts.yaml`의 `daily_sim_quota`를 바꿔 **커밋한 뒤** 다시 준비하고 설치한다. 커밋하지 않은 변경은 설치본에 들어가지 않는다. PC가 절전에 들어가면 요청도 멈추므로, 실행 중에는 절전을 끄거나 노트북 덮개를 열어 둔다. 이 폴더는 탐색기 즐겨찾기에 고정해도 되지만, 바로 가기 파일은 바탕 화면이나 작업 표시줄로 복사하지 않는다. 복사본은 다른 프로그램이 바꿀 수 있다.

**얼굴 확인**

브로커 창에 링크가 나오면 브라우저에서 열어 확인을 마치고, **그 창에서 Enter**를 누른다. 끝낼 때까지 다음 요청은 기다린다. 링크가 나온 뒤 30분 안에 끝내지 않으면 로그인이 끝나고 다음 요청으로 넘어간다. 그때는 에이전트에게 로그인을 다시 요청하게 한다. 그만두려면 `q`를 입력한다. 창이 닫힌 뒤에 얼굴 확인을 마쳤어도 다음 로그인이 이어받는다. 에이전트는 먼저 `<ID>.json`에서 `WAITING_FOR_USER`를 받고, 로그인이 끝나면 `<ID>.final.json`에서 최종 결과를 받는다.

**중지**

브로커 창에서 Ctrl+C를 누르거나 inbox에 빈 `STOP` 파일을 만든다. 실행 중인 작업이 결과를 저장하도록 최대 2분 기다린다. 실행 중이던 시뮬레이션은 답의 `unread_simulations`에 나오고, 다음에 `recover`를 요청하면 횟수를 쓰지 않고 결과를 읽는다. 창을 바로 닫으면 저장할 시간이 없다. 창을 강제로 닫았거나 PC가 꺼졌다면 10분 뒤에 `recover`를 요청한다(자세한 내용은 `docs/tickets/wq-broker.md`). 종료 시각이 되면 새 요청만 받지 않고 실행 중인 요청은 끝까지 마친다.

**에이전트가 요청하는 방법**

저장소 폴더의 일반 창에서 `tools/wq_request.py`를 쓴다. 관리자 권한이 필요 없다. 요청을 보내고, 답을 기다려 출력한다.

```powershell
uv run --frozen python tools/wq_request.py status
uv run --frozen python tools/wq_request.py login --timeout 1800
uv run --frozen python tools/wq_request.py check --args-file check.json
```

`check.json`에는 인자만 쓴다. `catalog`에는 `status`에 나온 카탈로그 파일 이름을 넣는다.

```json
{"expression": "rank(ts_mean(close, 20))", "catalog": "USA_TOP3000_D1_....json", "settings": {"decay": 4, "neutralization": "SECTOR"}}
```

기본 대기 시간은 10분이다. 시간이 지나도 요청은 남아 있으므로 **다시 보내지 말고** 화면에 나온 `--wait <ID>`로 답을 기다린다. `evolve`는 `--timeout`을 길게 준다.

명령은 `status`, `login`, `catalog`, `check`, `evolve`, `correlation`, `recover`이고 전체 형식과 오류 코드는 [티켓](tickets/wq-broker.md)에 있다. 제출 명령은 없다. 제출은 직접 한다.

**알아둘 점**

- 같은 Windows 사용자로 실행되는 모든 프로그램이 한도 안에서 요청할 수 있다. 로그인은 한 시간에 6번까지다.
- 하루 한도는 UTC 자정(한국 오전 9시)에 초기화된다. 자정을 넘겨 끝난 요청은 새 날의 한도에도 계산된다.
- 하루 한도에는 실제로 쓴 횟수만 남는다. 다만 중간에 멈추거나 원인을 모르는 오류로 끝난 요청은 요청한 횟수를 모두 쓴 것으로 센다.
- 브로커 없이 직접 실행한 시뮬레이션도 계정의 하루 횟수에 들어간다. 남은 횟수보다 많이 요청하면 시작하지 않고 `QUOTA_USED`로 답한다.
- 답이 없는 요청은 inbox에 남아 다음 시작 때 실행된다. 필요 없으면 시작 전에 지운다.
- 브로커 창 안을 마우스로 클릭하면 화면이 멈출 수 있다. Esc를 누르면 다시 움직인다.
- 해시나 권한 오류가 나면 다시 시도하지 말고 [티켓](tickets/wq-broker.md)을 확인한다.
