# Task Spec: T1B_05 — Docker Tier A Sandbox & Prefix/Future Leakage Checks

## 1. Header Metadata
- **Task ID**: `T1B_05`
- **Phase**: `P1B`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T1B_01, T0_05]`
- **Primary Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Fallback Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `true`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: AI(Engineer)가 생성한 전략 코드를 신뢰하지 않고 Windows Docker Desktop에서 **네트워크 차단(`--network none`), Read-Only 루트/데이터 마운트, CPU/메모리(`3GB`)/PID/시간 상한**으로 격리 실행하는 **Tier A 샌드박스(`Dockerfile.tier_a`, `docker_runner.py`, `entrypoint.py`)**와 동적 **Prefix-Truncation / Future-Perturbation 미래참조 검사기(`leakage_checks.py`)**를 구현한다.
- **정본 근거**: `03 §2.1 MVS`, `04 §5`, `05 §5`, **사용자 확정 Q2 (16GB RAM / Docker Desktop)**.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `evaluation/sandbox/__init__.py`
  - `evaluation/sandbox/Dockerfile.tier_a`
  - `evaluation/sandbox/entrypoint.py`
  - `evaluation/sandbox/docker_runner.py`
  - `evaluation/sandbox/leakage_checks.py`
  - `tests/invariants/__init__.py`
  - `tests/invariants/test_tier_a_sandbox.py`
- **Read-Only References**:
  - `adapters/crypto_legacy/bt_bridge.py`
  - `core/zones.py`
  - `05_architecture_and_migration_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `evaluation/sandbox/Dockerfile.tier_a`
- Base: `python:3.12-slim` (경량 이미지, 비루트 사용자 `sandbox_user` UID `10001`).
- 최소 런타임 패키지: `polars`, `numpy`, `pyarrow`, `scipy`.
- 환경변수 기본: `POLARS_MAX_THREADS=4`, `OMP_NUM_THREADS=2`, `PYTHONDONTWRITEBYTECODE=1`, `PYTHONUTF8=1`.
- 실행: `USER sandbox_user`, `ENTRYPOINT ["python", "/app/entrypoint.py"]`.

### 4.2 `evaluation/sandbox/entrypoint.py`
- 컨테이너 내부에서 실행: `/input/bars.parquet`(read-only), `/input/strategy.py`(read-only), `/input/spec.json`(read-only)을 읽어 전략 신호 함수(`compute_forecast` 또는 `propose_orders`)를 호출하고 결과를 `/output/signals.parquet` 및 `/output/run_meta.json`에만 기록한다.
- 내부에서 `socket` 네트워크, `/output` 외 쓰기, `os.environ` 시크릿 열람 시도 시 실패해야 함.

### 4.3 `evaluation/sandbox/docker_runner.py`
```python
@dataclass(frozen=True)
class SandboxConfig:
    image_tag: str = "quant-os-tier-a:latest"
    memory_limit: str = "3g"
    cpus: str = "2.0"
    pids_limit: int = 128
    timeout_sec: int = 120
    polars_max_threads: int = 4

@dataclass(frozen=True)
class SandboxExecutionResult:
    status: Literal["OK", "TIMEOUT", "OOM_KILLED", "POLICY_DENIED", "RUNTIME_ERROR"]
    signals_path: Path | None
    wall_time_sec: float
    exit_code: int
    stderr_snippet: str

class DockerTierARunner:
    def __init__(self, config: SandboxConfig | None = None) -> None: ...
    def build_image_if_needed(self, dockerfile_dir: Path) -> None: ...
    def build_docker_cmd(self, *, data_dir: Path, strategy_file: Path, spec_file: Path, output_dir: Path) -> list[str]:
        """--network none --read-only --cap-drop=ALL --security-opt no-new-privileges
        --memory=3g --cpus=2.0 --pids-limit=128 --tmpfs /tmp:rw,noexec,nosuid,size=256m
        -v data_dir:/input/data:ro -v strategy_file:/input/strategy.py:ro -v output_dir:/output:rw"""
    def run_strategy(self, *, data_dir: Path, strategy_file: Path, spec_file: Path, output_dir: Path) -> SandboxExecutionResult: ...
```

### 4.4 `evaluation/sandbox/leakage_checks.py`
```python
@dataclass(frozen=True)
class LeakageAuditResult:
    passed: bool
    prefix_truncation_passed: bool
    future_perturbation_passed: bool
    entry_exit_clock_passed: bool
    details: list[str]

def run_prefix_truncation_test(signal_fn: Callable[[pl.DataFrame], pl.DataFrame], bars: pl.DataFrame, cut_timestamps_ms: list[int], *, atol: float = 1e-12) -> tuple[bool, str]:
    """bars[ts <= t_cut]만 전달한 결과와 전체 bars 전달 후 ts <= t_cut 슬라이스 결과가 동일해야 통과."""

def run_future_perturbation_test(signal_fn: Callable[[pl.DataFrame], pl.DataFrame], bars: pl.DataFrame, cut_timestamps_ms: list[int], *, seed: int = 42, atol: float = 1e-12) -> tuple[bool, str]:
    """t > t_cut 구간의 open/high/low/close/volume에 무작위 교란을 가해도 ts <= t_cut 신호가 1e-12 이내 동일해야 통과."""

def audit_strategy_leakage(signal_fn: Callable[[pl.DataFrame], pl.DataFrame], bars: pl.DataFrame, *, n_cuts: int = 5, seed: int = 42) -> LeakageAuditResult: ...
```

---

## 5. Behavioral Invariants & Edge Cases
1. **네트워크·권한·시크릿 0접근 (`04 §5`, `05 §5`)**:
   - Docker 커맨드에 반드시 `--network none`, `--read-only`, `--cap-drop=ALL`, `--security-opt=no-new-privileges` 포함.
   - 컨테이너 환경변수에 호스트 환경변수(`API_KEY`, `PASSWORD`, `ALPHA_UNSEAL` 등) 절대 전달 금지.
2. **OOM/Timeout 부분 커밋 금지 (`01 §2`, `05 §4`)**: exit code `137` (OOM) 또는 `subprocess.TimeoutExpired` 시 `/output/signals.parquet`이 있더라도 폐기하고 `status="OOM_KILLED"` / `"TIMEOUT"` 반환.
3. **미래참조 자동 적발**: 의도적으로 `close.shift(-1)` 또는 전역 정규화(`(close - close.mean())`)를 넣은 전략은 `audit_strategy_leakage`에서 반드시 `passed=False`로 적발되어야 한다.
4. **Windows Docker 마운트 경로 변환**: Windows 경로(`C:\...`)를 Docker `-v` 바인드 마운트로 넘길 때 `Path.resolve().as_posix()`와 Docker Desktop 호환 포맷을 일관되게 처리한다.

---

## 6. Zero-Question Fallback Decisions
- `tests/invariants/test_tier_a_sandbox.py`의 순수 단위/명령어 빌드/누출 탐지 테스트는 `@pytest.mark.docker` 없이 상시 통과하고, 실제 `docker build` + `docker run` 컨테이너 격리(네트워크 거부·읽기전용 쓰기 거부·타임아웃) 테스트는 `@pytest.mark.docker` 마커를 부여해 Docker 데몬 기동 환경에서 필수 통과한다.

---

## 7. Required Tests (TDD First)
파일: `tests/invariants/test_tier_a_sandbox.py`
1. `test_prefix_truncation_catches_global_zscore_lookahead`: 미래 평균을 쓰는 전략이 `run_prefix_truncation_test`에서 실패함을 검증.
2. `test_future_perturbation_catches_shift_minus_one`: `shift(-1)` 전략이 `run_future_perturbation_test`에서 실패함을 검증.
3. `test_causal_rolling_strategy_passes_both_leakage_checks`: 인과적 rolling 전략은 통과함을 검증.
4. `test_docker_cmd_includes_security_hardening_flags`: `--network none`, `--read-only`, `--memory=3g`, `--cap-drop=ALL`, `:ro` 마운트 확인.
5. `test_docker_container_blocks_network_and_readonly_write` (`@pytest.mark.docker`): 실제 Docker 컨테이너에서 `urllib` 연결 실패 및 `/input/data/evil.txt` 쓰기 거부(`PermissionError`/`EROFS`) 확인.

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/invariants/test_tier_a_sandbox.py -q
uv run python tools/dev_gate.py --task T1B_05
```
- **예상 결과**: Docker 기동 상태에서 전체 테스트(컨테이너 격리 포함) PASS, `dev_gate.py --task T1B_05` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 7개 `owned_paths` 완성, `dev_gate.py --task T1B_05` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 발급.
