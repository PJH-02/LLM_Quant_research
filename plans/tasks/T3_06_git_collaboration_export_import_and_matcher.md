# Task Spec: T3_06 — Private Git Exchange Export/Import, Commit-Reveal, FTS5 Matcher & ACL Gate

## 1. Header Metadata
- **Task ID**: `T3_06`
- **Phase**: `P3`
- **Complexity Tier**: `HIGH`
- **Depends On**: `[T2_02, T1A_02]`
- **Primary Agent**: `claude` / `Opus 5.5` (`effort: high`, `family: anthropic`)
- **Fallback Agent**: `codex` / `6.2 Sol` (`effort: high`, `family: openai`)
- **Cross-Family Reviewers**: `codex / 6.3 Sol` (`openai`), `agy / Gemini Neon` (`google`)
- **Docker Required**: `false`

---

## 2. Objective & Canonical Spec Traceability
- **목표**: `07 §2–4, §6` 및 `UD-02` 정본에 따라 (1) Own/WQ 분리 비공개 교환 Git 저장소용 **Immutable `ResearchExport` 빌더(`exporter.py`)**(`evaluation_accounting` 전체 포함), (2) **Commit-Reveal 공통 과제 프로토콜(`commit_reveal.py`)**, (3) 검증 실패 격리(quarantine)·시크릿/봉인 차단·**중첩 표본/시행 합산/`evidence_warnings` 자동 부착 임포터(`importer.py`)**, (4) **태그→spec hash→FTS5 Matcher MVP(`fts_matcher.py`, `D-07`)**, (5) **솔로 파일럿 우선 / 외부 참여자 권리 합의 ACL 게이트(`policies/peer_acl.yaml`)**를 구현한다.
- **정본 근거**: `04 §3`, `07 §2–4, §6`, `UD-02`, `D-07`, `D-20`.

---

## 3. Owned Paths (Writable) & Read-Only References
- **Owned Paths**:
  - `collaboration/schema/__init__.py`
  - `collaboration/schema/export_models.py`
  - `collaboration/export/__init__.py`
  - `collaboration/export/exporter.py`
  - `collaboration/export/commit_reveal.py`
  - `collaboration/ingest/__init__.py`
  - `collaboration/ingest/importer.py`
  - `collaboration/matcher/__init__.py`
  - `collaboration/matcher/fts_matcher.py`
  - `policies/peer_acl.yaml`
  - `tests/unit/test_collaboration.py`
- **Read-Only References**:
  - `evaluation/exposure.py`
  - `04_knowledge_and_evaluation_governance_v4_3_1.md`
  - `07_collaboration_models_and_shared_data_v4_3_1.md`

---

## 4. Module Architecture, Exact Data Models & Function/Class Signatures

### 4.1 `policies/peer_acl.yaml`
```yaml
schema_version: "1.0"
mode: "SOLO_INDEPENDENT_SESSIONS"   # SOLO_INDEPENDENT_SESSIONS | MULTI_RESEARCHER
external_peers_charter_signed: false
allowed_solo_nodes: ["node_a", "node_b"]
external_peers: []                  # charter_signed: true 전까지 외부 peer import/export 거부
repos:
  own_exchange_dir: "C:/QuantResearchOS/exchange/own-research-exchange"
  wq_exchange_dir: "C:/QuantResearchOS/exchange/wq-research-exchange"
```

### 4.2 `collaboration/schema/export_models.py`
`07 §3` 정본 `ResearchExport` 전체 필드 + `UD-02` `evaluation_accounting` (`hypothesis_root_id`, `strategy_lineage`, `dataset_manifest_id`, `periods_used`, `windows`, `window_exposed_before_evaluation`, `search_trials_total`, `evaluation_count`, `evaluation_policy_version`, `cohort_id`, `evidence_scope`, `evidence_class`, `parent_ids`, `peer_records_referenced`, `peer_evaluation_info_used`, `selection_bias_adjustment`, `statistical_limitations`, `evidence_warnings`).

### 4.3 `collaboration/export/exporter.py` & `commit_reveal.py`
```python
def export_research_record(record: ResearchExport, *, exchange_root: Path, acl_path: Path) -> Path:
    """1. peer ACL 및 namespace 분리(OWN_DEV vs WQ_COMMERCIAL) 검증.
    2. §10.1 wire schema(allow-list) + `scan_content` 정규화 스캔 → 위반 시 쓰기 전에 RestrictedContentError / SecretDetectedError / PersonalDataError (모두 ExportBlockedError 하위).
    2a. §10.2 use-time 경로 안전성(루트 상호 분리, redirect component 거부, Windows 경로 길이 사전검사).
    3. <exchange_root>/export/<researcher_id>/<run_id>_v<n>.json 으로 immutable append-only 쓰기 (타인 파일 덮어쓰기 금지)."""

def commit_challenge_hashes(researcher_id: str, challenge_id: str, card_hashes: list[str], *, exchange_root: Path) -> Path: ...
def reveal_and_verify_challenge(commit_file: Path, revealed_cards: list[dict[str, Any]]) -> tuple[bool, float]:
    """해시 일치 여부 및 아이디어 중복/일치율 산출."""
```

### 4.4 `collaboration/ingest/importer.py` & `collaboration/matcher/fts_matcher.py`
```python
class PeerImporter:
    def __init__(self, acl_path: Path, ledger: AppendOnlyLedger, exposure_graph: ExposureGraph, quarantine_dir: Path) -> None: ...
    def import_peer_file(self, peer_json_path: Path, *, active_namespace: Literal["OWN_DEV", "WQ_COMMERCIAL"]) -> tuple[bool, dict[str, Any]]:
        """1. schema/hash/namespace 일치 검증 실패 시 quarantine_dir 이동.
        2. external_peers_charter_signed == False 상태에서 허용되지 않은 외부 researcher_id 거부.
        3. Idempotency key (namespace+researcher+run+version) 중복 무시.
        4. UD-02 경고 자동 계산:
           - 동일 시장/기간/종목 겹침 -> OVERLAPPING_MARKET_SAMPLE
           - peer 평가 결과 활용 시 -> SHARED_EVALUATION_EXPOSURE + 노출 상속
           - 전체 네트워크 시행 수 불명 시 -> UNKNOWN_NETWORK_TRIAL_COUNT
           - CROSS_RESEARCH_MULTIPLE_TESTING, POST_SELECTION_COMPARISON."""

class FTSPeerMatcher:
    def match(self, card: HypothesisCard, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """D-07 MVP 순서: 1. mechanism/input/time/action/falsification tags -> 2. canonical spec hash -> 3. SQLite FTS5.
        LLM semantic matching 미구현(Deferred). 반환 라벨: exact_duplicate | variant | same_mechanism | contradictory | unrelated."""
```

---

## 5. Behavioral Invariants & Edge Cases
1. **외부 동료 ACL 게이트 (`Q9`, `07 §6`)**: `external_peers_charter_signed: false` 상태에서는 오직 `allowed_solo_nodes` (`node_a`, `node_b`) 간 파일 교환만 허용되며 미등록 외부 연구자 파일은 거부·격리한다.
2. **타인 파일 덮어쓰기 0건**: 동일 `(researcher_id, run_id, version)` 이미 존재 시 덮어쓰지 않고 오류 또는 `supersedes` 새 버전으로만 작성한다.
3. **시크릿·봉인 데이터 Export 차단**: `password`, `fernet`, `cookie`, `ZONE_B_SEALED`, `ALPHA_UNSEAL` 등 민감 패턴 포함 시 Export 즉시 차단. **정확한 계약은 §10.1(allow-list wire schema + 단일 `scan_content`)이 이 항을 대체한다.** commit-reveal의 `researcher_id`/`challenge_id`와 commit 파일 전체에도 동일 적용.
4. **Own ↔ WQ 교차 Export/Import 차단**: `OWN_DEV` 저장소에 `WQ_COMMERCIAL` 레코드를 넣거나 반대로 임포트하려 하면 즉시 거부.
5. **태그만으로 독립성 복구 불가 (`UD-02`)**: `importer.py`가 생성하는 모든 peer 참조 결과에는 `independence_restored_by_warnings: False`와 함께 해당 `evidence_warnings`가 강제 부착된다.

---

## 6. Zero-Question Fallback Decisions
- `PeerImporter`의 네트워크 시행 수(`network_trials_sum`)는 확인 가능한 peer `search_trials_total`의 합 + `has_unknown_peers: True` 플래그(`UNKNOWN` 표기, `03 §5.1`)를 반환한다.
- Attempt 3의 모든 미결 정책(콘텐츠 정책, 루트 분리, strict JSON, 원자적 import, parent 해석, comparable)은 §10이 닫힌 계약으로 확정한다. §10과 앞 절이 충돌하면 §10이 우선한다.

---

## 7. Required Tests (TDD First)
파일: `tests/unit/test_collaboration.py`
1. `test_solo_pilot_allows_node_a_node_b_but_blocks_unapproved_external_peer`: `charter_signed=false`에서 `peer_ext` 차단, `node_a`/`node_b` 허용.
2. `test_export_rejects_secrets_and_never_overwrites_existing_file`: 시크릿 포함 및 중복 경로 덮어쓰기 거부 확인.
3. `test_import_attaches_ud02_evidence_warnings_and_inherits_exposure`: 겹치는 기간 peer 결과 임포트 시 `SHARED_EVALUATION_EXPOSURE`, `OVERLAPPING_MARKET_SAMPLE`, `UNKNOWN_NETWORK_TRIAL_COUNT` 부착 확인.
4. `test_corrupted_import_moved_to_quarantine`: 잘못된 스키마/해시 불일치 파일이 `quarantine_dir`로 격리됨 확인.
5. `test_commit_reveal_verifies_hashes_and_computes_overlap`: commit 후 원문 공개 시 해시 일치 검증.
6. `test_fts_matcher_mvp_classifies_exact_duplicate_and_same_mechanism`: 태그+해시+FTS5 매칭 검증.
7. Attempt 3 추가 필수 테스트: §10.10 전체 목록 (기존 테스트는 §10 계약에 맞게 fixture만 갱신, 삭제 금지).

---

## 8. Exact Verification Commands & Expected Output
```powershell
uv run pytest tests/unit/test_collaboration.py -q
uv run python tools/dev_gate.py --task T3_06
```
- **예상 결과**: 전 테스트 PASS, `dev_gate.py --task T3_06` exit `0`.

---

## 9. Definition of Done (DoD) & Handoff Artifact
- 11개 `owned_paths` 완성, `dev_gate.py --task T3_06` exit `0`, 교차 리뷰어(`codex/6.3 Sol` 또는 `agy/Gemini Neon`) attestation 완료.
- Attempt 3: 구현자 보고서에 §10.8 single-check-removal 표 포함 필수 (표 누락 = 미완료).

---

## 10. Mini-Spec Amendment (Attempt 3)

> **DAG change request: none.** Every change below lands in the existing 11 `owned_paths`. Shared helpers (content scan, strict JSON, path safety) live in `collaboration/schema/export_models.py` and are imported by the exporter, the importer and `commit_reveal.py`. `registry/ledger.py` and `evaluation/exposure.py` are used as they already are, through their public APIs. Neither is modified.
>
> **Attempt 3 assignment (`01 §5.1`)**: the implementer is `codex / gpt-6.2-sol` (openai), building on branch `PJH-02/t3-06-collab`. The reviewer is `claude / claude-opus-5-5` (anthropic). The reviewer judges against this section first. Where §10 conflicts with §§4–7, §10 wins.
>
> **Closed, do not reopen**: M3, M4, M7, M8, and the Attempt 2 specification judgments. Those judgments are: publishing a valid ineligible record is allowed once all checks pass; WQ reuses the development scope names; artifact stores stay commented out by default, which refuses artifact-bearing records; the code digest is format-checked only; historical UNKNOWN stays in the lineage. UD-01..UD-04 and AGENTS.md §4 are unchanged: append-only ledger, no silent fallback, no swallowed exception, no relaxed tolerance.

### 10.1 B1: the content policy as an allow-list

**Rule.** Every string on the wire is either an enumerated value or matches a bounded pattern. One normalized scan, `scan_content`, then runs over every string value and every object key of the record. The surface is closed first; the scan is the second line.

**(a) Wire patterns.** These are defined once in `export_models.py`. Every field is `strict=True`. Lists must not contain duplicates, or the validator raises.

| Pattern name | Regex / type | Fields |
| --- | --- | --- |
| `_PathId` (unchanged) | `^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$`, no trailing `.`, not `.`/`..` | `researcher_id`, `run_id`, `campaign_id`, `hypothesis.id`, `provenance.{data_manifest_id, policy_version, model_manifest_id, skill_version, context_snapshot_id}`, `provenance.exposure_ids[]`, `evaluation_accounting.{hypothesis_root_id, dataset_manifest_id, evaluation_policy_version, cohort_id (nullable)}`, `strategy_lineage[]`, `artifacts[].object_id`, commit `researcher_id`, commit `challenge_id` |
| `_Label` | `^[a-z0-9][a-z0-9_]{0,63}$` | `hypothesis.{family, mechanism, expected_direction, horizon, falsification}`, `hypothesis.inputs[]`, `artifacts[].kind` |
| `_Code` | `^[A-Z][A-Z0-9_]{0,63}$` | `evaluation.scope` (then the existing `SHAREABLE_EVALUATION_SCOPES` check), `evaluation.failure_tags[]` |
| `_Market` | `^[a-z0-9][a-z0-9_-]{0,31}$` | `evidence_scope.markets[]` |
| `_Instrument` | `^[A-Z0-9][A-Z0-9_.-]{0,31}$`, no trailing `.` | `evidence_scope.instruments[]` |
| `_RecordKey` | existing `_RECORD_KEY` regex | `supersedes`, `peer_records_referenced[]`, `peer_evaluation_info_used[]` |
| `_ParentRef` | `_RecordKey` **or** `_PathId` | `provenance.parents[]`, `evaluation_accounting.parent_ids[]` |
| `_BundleRef` | `^[a-z0-9][a-z0-9_-]{0,63}(/[a-z0-9][a-z0-9_-]{0,63}){0,3}\.(json\|jsonl\|csv\|parquet)$` | `evaluation.metrics_ref`, `evaluation.trials_ref`; this replaces `_relative_ref`, so `bundle/./metrics.json` is rejected |
| `StatisticalLimitation` (closed `Literal`) | `SINGLE_HISTORICAL_WINDOW`, `SHORT_SAMPLE`, `SINGLE_MARKET`, `SINGLE_INSTRUMENT`, `LOW_LIQUIDITY_PERIOD`, `OVERLAPPING_PEER_SAMPLE`, `MULTIPLE_TESTING_UNADJUSTED`, `REGIME_DEPENDENT`, `COST_MODEL_UNCERTAIN`, `SURVIVORSHIP_UNCHECKED`, `NETWORK_TRIALS_UNKNOWN` | `evaluation_accounting.statistical_limitations[]` (the old free text goes away; fixtures use `SINGLE_HISTORICAL_WINDOW`) |
| enums (unchanged) | `Literal` / `core.contracts` enums | `schema_version`, `namespace`, `sharing.classification` (a `Literal`, never `str`), statuses, `evidence_class`, `selection_bias_adjustment`, `evidence_warnings`, `windows` keys |

A record key in `peer_records_referenced`, `peer_evaluation_info_used`, `supersedes`, `provenance.parents` or `parent_ids` whose namespace differs from `record.namespace` fails the schema check. This extends the existing check, which covered only `peer_records_referenced`.

**(b) `scan_content(value: Any) -> list[str]`.** It is a pure function and returns sorted `"<CATEGORY>:<marker>"` strings. It runs on every dict key and every `str` value, recursively; other scalars are skipped. Normalization runs exactly in this order:

1. `s = NFKC(s)`.
2. Decode in a bounded loop. `_MAX_DECODE_ROUNDS = 4`. Each round computes `d = html.unescape(urllib.parse.unquote(s))`. If `d == s`, decoding has settled; otherwise `s = d`. If the loop ends without a fixed point, add `RESTRICTED:encoding_obfuscation`.
3. Remove every character whose `unicodedata.category` is `"Cf"`.
4. `s = NFKC(s)`. Then `lowered = s.replace("\\", "/").casefold()` and `compact = re.sub(r"[\W_]+", "", lowered)`.

Each stage must be reachable by a test. Section 10.10 lists the controls.

The scan has three categories. Their needles are matched against `compact` unless a needle is marked as a regex on `lowered`.

| Category | Needles (exact list) | Export exception | Import reason |
| --- | --- | --- | --- |
| `RESTRICTED` | `zoneb`, `sealed`, `unseal`, `unreleased`, `vault`, `prospective`, `restricted`, `encoding_obfuscation` (from step 2) | `RestrictedContentError` | `RESTRICTED_CONTENT` |
| `SECRET` | compact: `password`, `passwd`, `passphrase`, `secret`, `credential`, `fernet`, `cookie`, `apikey`, `privatekey`, `accesstoken`, `refreshtoken`, `idtoken`, `authtoken`, `sessiontoken`, `apitoken`, `bearertoken`; regex on `lowered`: assignment `(^\|[^a-z0-9])[a-z0-9_.-]*(token\|key\|secret\|pass\|pwd\|auth\|session)\s*[:=]`, `bearer\s+[a-z0-9._~+/=-]{8,}`, `\bakia[0-9a-z]{16}\b`, `\bsk-[a-z0-9_-]{20,}` | `SecretDetectedError` (new, a subclass of `ExportBlockedError`) | `SECRET_DETECTED` |
| `PERSONAL` | compact: `email`, `contact`, `phone`, `fullname`, `firstname`, `lastname`, `dateofbirth`, `birthdate`, `nationalid`, `passport`, `socialsecurity`, `homeaddress`, `liveaccount`, `brokeraccount`, `accountnumber`, `accountholder`; regex on `lowered`: `[a-z0-9._%+-]+@[a-z0-9-]+(\.[a-z0-9-]+)+`, `\b[0-9]{6}-[1-4][0-9]{6}\b` | `PersonalDataError` (new, a subclass of `ExportBlockedError`) | `PERSONAL_DATA_DETECTED` |

When several categories hit, the reported reason follows the precedence `RESTRICTED` > `SECRET` > `PERSONAL`. The detail lists every marker.

The field names of the wire schema itself, and every value of the valid default fixture, must scan to `[]`. This is a required test, so a needle that over-matches is caught.

**(c) One function, three call sites.**
- **Export**: `export_research_record` first scans `record.model_dump(mode="json")`, then re-validates with `model_validate`. A hit or a validation error raises before any directory is created or file written. The exchange tree must be byte-identical before and after.
- **Import**: parse (§10.3), envelope, hash, then **scan the raw `record` dict**, then the schema, then the existing restricted scope and stage check, namespace, path identity, ACL and artifacts. Because the scan runs before the schema, pattern-invalid reproductions still quarantine with the scan reason. Every rejection quarantines (§10.2) and appends zero exposure rows.
- **Commit-reveal**: `commit_challenge_hashes` validates `researcher_id` and `challenge_id` as `_PathId`, then scans them. A hit raises the export exception and writes no file. `reveal_and_verify_challenge` scans the strictly parsed commit file (§10.3) and raises `CommitRevealError` naming the reason. It never returns `(True, …)`.

### 10.2 B2 and M2: path safety for the exchange, quarantine and artifact-store roots

**(a) Root set.** `R = {own_exchange_dir, wq_exchange_dir, own_artifact_dir?, wq_artifact_dir?}` from the ACL. The importer adds `quarantine_dir`. Every member must be absolute and have a drive or UNC anchor.

**(b) Disjointness: `roots_disjoint(R)` in `export_models.py`.** For each pair, compare `tuple(PurePath(os.path.normcase(os.path.normpath(p))).parts)`:
- The pair is rejected if the tuples are equal, or if either one is a prefix of the other.
- Parts include the anchor, for example `('c:\\',)`. A drive root is therefore an ancestor of every path on that drive. Appending separators cannot defeat the check, because it compares components and never string prefixes.
- The check runs twice: once on the lexical paths, and once on `Path(p).resolve(strict=False)`.
- It runs at ACL load (`ExchangeRepos` validator and the `PeerImporter.__init__` quarantine check), **and again at every use** (§10.2d).
- On failure, it raises `SchemaValidationError` at load, or `ExchangePathError` at use.

**(c) Redirect detection: one seam.** `export_models.redirect_kind(path: Path) -> str | None` is the only link test in the package. It reads `os.lstat(path)` through the module attribute `_lstat`:
- It returns `"symlink"` if `stat.S_ISLNK(st.st_mode)`.
- On win32, it returns `"reparse_point"` if `st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT`. That flag covers junctions and symlinks in one bit, so junction tests exercise the same branch as symlinks.
- It returns `None` for a missing path. `is_symlink()` and `is_junction()` calls elsewhere are removed.

`assert_no_redirect(root, target)` calls `redirect_kind` on `root` and on every component from `root` down to and including `target`. That includes the final artifact file and the final destination file if it exists.

**(d) Validation at use time.** Immediately before **every** write, whether an export file, challenge commit, quarantine data file or sidecar, the writer must:
1. reload the ACL with `load_peer_acl`, and rebuild `R` with the importer's quarantine;
2. re-run `roots_disjoint`;
3. check containment by component ancestry, both lexical and resolved, that the destination's root is the expected root;
4. run `assert_no_redirect`.

Artifact verification on both export and import runs steps 1–4 against the store before it reads. A cached resolved path from construction is never trusted. A failure raises `ExchangePathError` (export or challenge) or `QuarantinePathError` (new, a subclass of `CollaborationPolicyError`, for import). The source file is left intact and byte-identical, and no file appears in any root.

The check-to-write race is outside the threat model, which is a single local operator. Writes still use exclusive create (`open("x")`).

**(e) Windows path limit.** `_MAX_PATH_CHARS = 259` is `MAX_PATH - 1` and is enforced on every platform so tests are deterministic. Every destination is checked with `len(str(path)) <= 259` before the source is read for moving: the export target, commit file, quarantine data file and sidecar. On violation, the export path raises `ExchangePathError` and the import path raises `QuarantinePathError`, with nothing consumed. The import of a source path longer than 259 characters raises `ExchangePathError` and leaves the file in place.

**(f) Quarantine naming.**
- Data file: `<UTC %Y%m%dT%H%M%S%fZ>_<sha256 of bytes[:32]>.quarantine`, exactly 64 characters, independent of the input basename.
- Sidecar: the same stem with `.reason.json`.
- The sidecar records `reason`, `detail`, `source_path` (the original, full), `source_name`, `sha256`, `quarantined_at_utc`, `data_file`.

**(g) Quarantine sequence with failure states.** The sequence is:
1. Validate the destination as in (d) and (e).
2. Write the sidecar with exclusive create.
3. Copy the source bytes to the data file with exclusive create, `flush` and `os.fsync`.
4. Re-hash the copy and require it to equal `sha256`.
5. Unlink the source.

The allowed states after a failure at any step are:
- **S0**: nothing written, source intact.
- **S1**: sidecar only, source intact.
- **S2**: sidecar and a verified copy, source intact.

A partial copy from step 3 or 4 is unlinked before the error propagates. The error is never swallowed. A later import of the same intact source quarantines again under new names. The source may never disappear unless a verified copy and its sidecar exist.

Tests inject failures by replacing the module-level `_write_exclusive` and `_copy_exclusive` seams. This is fault injection, not fake data, and is allowed under AGENTS §4.

**(h) Native symlink test policy (AGENTS §4 decision).** A `pytest.skip` cannot be the only coverage of a check. That would leave a check unverified on this host, which is a §10.8 survivor and violates "Zero Mock / no silent weakening". The coverage is therefore:
- **Mandatory, runs everywhere**: a seam test that sets `_lstat` to return a real `os.stat_result` with `S_IFLNK` mode for one component, and asserts `ExchangePathError`, an intact source and no new files. The same is done for a reparse-point attribute.
- **Supplementary**: a native `os.symlink` test. It may call `pytest.skip("native symlink unavailable: WinError 1314 (SeCreateSymbolicLinkPrivilege)")` **only** when `OSError.winerror == 1314`. Any other error fails the test.
- Real-junction tests (`_link_dir`) remain mandatory.

### 10.3 M1: strict JSON

`loads_strict(data: bytes) -> Any` lives in `export_models.py` and is the only JSON parser for envelopes, records and commit files. It:
- decodes UTF-8 strictly;
- calls `json.loads(..., object_pairs_hook=_unique_members, parse_constant=_reject_constant)`, which rejects duplicate members at **every** nesting level, even when the values are equal, and rejects `NaN`/`Infinity`;
- rejects lone surrogates in keys or values;
- rejects non-finite float overflow;
- rejects nesting deeper than 64.

The importer maps these failures to the existing reasons `DUPLICATE_KEY`, `NONFINITE_NUMBER`, `INVALID_UNICODE`, `NESTING_TOO_DEEP` and `INVALID_JSON`. `reveal_and_verify_challenge` raises `CommitRevealError` for the same failures.

Commit files additionally require:
- `schema_version == "1.1"` (a `Literal`, never `str`);
- `namespace` to be a `Namespace` `Literal`;
- `card_hashes` to be strictly ascending, which is sorted and unique.

A reveal list containing any non-`dict` or empty dict raises `ValueError` and never returns `(False, 0.0)`.

### 10.4 M5: atomic import

The exposure is validated before it becomes durable. This uses **shadow verification**:

1. Under the existing `.peer_import.lock`, read `rows` once (a consistent snapshot) and build the proposed `payload` and `evidence_scope`.
2. Copy the ledger with `sqlite3.Connection.backup` into a `tempfile.TemporaryDirectory(dir=ledger.db_path.parent, prefix="peer_import_verify_")`. Open the copy as an `AppendOnlyLedger` of the same zone, and build `shadow_graph = type(self._graph)(shadow_ledger)`. Insert the proposed row into the shadow, then walk `propagate_system_exposure(record_key, used_artifact_refs=[], parent_card_ids=[])`.
3. Require that the walk contains `exposure_id`, that every **resolved** parent's exposure id is in the walk, and that no step raises. Otherwise raise `ExposureLineageError` or `PolicyViolationError`. The real ledger then has **zero** new rows. The temporary directory is removed by its context manager, and cleanup errors propagate.
4. Only then call `self._ledger.insert_record(...)` once on the real ledger. The returned result, including `inherited_exposure_ids` and `exposure_warnings`, is the shadow walk.

The walk is monotone under append-only storage: rows that other writers append later only add evidence. There is therefore no post-insert check, and a successful insert cannot be followed by a lineage failure.

If the ledger copy or `type(graph)(ledger)` construction fails, the importer raises `LedgerMismatchError` before insertion, failing closed. Storage stays append-only, and no `UPDATE` or `DELETE` is issued anywhere.

### 10.5 M6: parent resolution (a single union rule)

**The union.**

```
parent_record_keys = {supersedes}
                   ∪ {k ∈ provenance.parents             | k matches _RecordKey}
                   ∪ {k ∈ evaluation_accounting.parent_ids | k matches _RecordKey}
                   ∪ set(peer_records_referenced)
                   ∪ set(peer_evaluation_info_used)
```

Every record key in the union must have the record's namespace, per §10.1a. The fields do **not** need to agree with each other. The union is the rule, and repeated keys are de-duplicated.

**Parent exposure ids.**
- `{f"peer_import:{k}" for k in parent_record_keys}` are added whether or not `k` is imported yet.
- An unimported `k` walks to `UNKNOWN_EXPOSURE` in the graph.
- `_PathId` entries in `parents` and `parent_ids`, which are peer-local ids, plus `provenance.exposure_ids`, map to `peer:<researcher_id>:<id>`. They are conservatively unresolved in the graph.

**Network uncertainty.**
- `meta["parent_record_keys"]` stores the sorted union.
- `_network_trials` traverses `parent_record_keys`, replacing `peer_records_referenced` alone.
- Any key in the union that is not imported locally, or any reachable entry with declared UNKNOWN, keeps `network_trial_count == "UNKNOWN"`, `has_unknown_peers == True` and `UNKNOWN_NETWORK_TRIAL_COUNT`.
- Peer-local `_PathId` parents do not affect the network trial count.

**Inherited warnings.** The warnings of every resolved parent in the union are inherited, as today for explicit references. That includes `SHARED_EVALUATION_EXPOSURE`.

**Out-of-order arrival.** Suppose the child is imported first: its result is UNKNOWN and the graph shows `UNKNOWN_EXPOSURE`. Once the parent is imported later, a fresh walk of the child resolves through the stored `peer_import:<k>` edge. The next import's network computation also resolves that key. Nothing is rewritten.

### 10.6 M9: separating the artifact stores into namespaces

- Artifact stores are members of `R` (§10.2a). So OWN store ≠ WQ store, no store is nested in or contains another store, an exchange or the quarantine, and the same holds after resolution: an alias or junction to another root is detected.
- `assert_no_redirect` covers `store/<researcher>/<run>/v<n>/<object_id>`, including the final file.
- A violation found at ACL load fails both `export_research_record` and `PeerImporter.__init__` / `import_peer_file` with `SchemaValidationError`, before any read or write. This is a configuration error, so nothing is quarantined. At use time, it fails with `ExchangePathError` / `ARTIFACT_PATH_INVALID`.
- Stores remain commented out by default, unchanged from Attempt 2.

### 10.7 M10: comparable (closed field set, 07 §§3–4)

`COMPARISON_FIELDS` is the exact tuple below. Each value is normalized and persisted in `meta["comparison_basis"]` at import:

| Field | Source | Normalization |
| --- | --- | --- |
| `code_version` | `provenance.code_hash` | exact lowercase hex |
| `markets` | `evidence_scope.markets` | `sorted(set(NFKC(x).casefold()))` |
| `instruments` | `evidence_scope.instruments` | `sorted(set(NFKC(x).upper()))` |
| `periods_used` | `evaluation_accounting.periods_used` | `(period_bound(start,end=False), period_bound(end,end=True))` as ISO UTC `...Z` |
| `evidence_period` | `evidence_scope.period` | same as above |
| `windows` | `evaluation_accounting.windows` | `{name: normalized period}`; the key sets must be equal too |
| `data_manifest_id` | `provenance.data_manifest_id` | exact |
| `dataset_manifest_id` | `evaluation_accounting.dataset_manifest_id` | exact |
| `policy_version` | `provenance.policy_version` | `NFKC(x).casefold()` |
| `evaluation_policy_version` | `evaluation_accounting.evaluation_policy_version` | `NFKC(x).casefold()` |

- **Counterparts** are the latest version of each *other* run with the same hypothesis, under the existing rule: same `hypothesis_root_id` or `hypothesis.id` or non-null `spec_hash`.
- **Comparable** is true only when there is at least one counterpart, and every counterpart has every field present and equal.
- **Missing evidence**: if a counterpart lacks `comparison_basis` or a field, the field is reported as `"MISSING:<field>"`, and the result is not comparable. No counterpart at all gives `comparable=false` with `comparison.reason="NO_COUNTERPART"`.
- Cost, fill and universe versions (07 §4) are not on the wire. They are not part of this flag and belong to the analyzer.
- **Exposure is unchanged.** `comparable` never adds or removes a warning, an exposure row, a parent or a trial count. Overlap stays `evidence_scopes_overlap`, so different instruments legitimately do not overlap.

### 10.8 M11: root cause and the single-check-removal duty

**Root cause.** Each attempt wrote its tests from its own implementation, one confirming example per check. They did not come from a closed contract. The spec left the content policy, root disjointness, comparability and parent rules open-ended, so every fix patched the reported inputs on an open deny-list surface. 274 passing tests proved only that the code agreed with its own examples. Without removal discipline, many checks had no test that depended on them alone, so the reviewer's fresh inputs and single removals kept finding gaps.

**Duty.** The worker's report must contain a table with one row for **every** guard or check in the 11 owned files. Each row gives the source line, the check, and the **named test** that fails when only that check is removed or relaxed. The full module is run with exit 1 shown, and the row records the command. A check that no test detects (a *survivor*) is a **MAJOR**. Removing or bypassing a check to make it "unreachable" is forbidden: making a check unreachable counts as removing it.

These are the 19 Attempt 2 survivors that must be named in the table:

| # | Attempt 2 location | Removal | Required killing test (§10.10) |
| --- | --- | --- | --- |
| 1–4 | `exporter.py:81,85` | delete needle `authtoken` / `sessiontoken` / `apitoken` / `email` | `test_scan_flags_each_secret_needle_alone` / `test_scan_flags_each_personal_needle_alone` (parametrized: `auth_token=<redacted>`, `session_token=<redacted>`, `api_token=<redacted>`, `email=<redacted>`; asserts the exact marker, export raises, import quarantines) |
| 5 | `exporter.py:105` | drop initial NFKC | `test_scan_normalization_controls[fullwidth_percent]`: `％73ealed/result.json` (fullwidth `%`) must flag `RESTRICTED:sealed`; only step 1 exposes the escape. Controls: `x％252541` must scan to `[]` because it settles within the bound, with no spurious obfuscation, and `x%25252525252541` must flag `encoding_obfuscation` |
| 6 | `exporter.py:107` | drop post-decode NFKC | `test_scan_normalization_controls[encoded_fullwidth]`: `%EF%BC%B0assword=<redacted>` → `SECRET:password` |
| 7 | `exporter.py:116` | drop Cf removal | `test_scan_normalization_controls[zero_width]`: `to\u200bken=<redacted>` (a real U+200B) → `SECRET` assignment |
| 8 | `exporter.py:167` | drop `is_symlink()` | replaced by `redirect_kind`; `test_redirect_seam_symlink_mode_blocks_write` + `test_native_symlink_blocks_write` |
| 9 | `exporter.py:215` | omit final artifact component | `test_linked_final_artifact_component_rejected` (seam + junction to a file's directory) |
| 10 | `commit_reveal.py:42` | widen `schema_version` to `str` | `test_reveal_rejects_recomputed_schema_version_1_0` |
| 11 | `commit_reveal.py:43` | widen namespace to `str` | `test_reveal_rejects_recomputed_invalid_namespace` |
| 12 | `commit_reveal.py:144` | ordering check removed, uniqueness kept | `test_reveal_rejects_reversed_unique_hashes` |
| 13 | `commit_reveal.py:182` | drop `isinstance(card, dict)` | `test_reveal_rejects_non_dict_card` (`["x"]` raises `ValueError`) |
| 14 | `export_models.py:194` | permit dot segment | `test_bundle_ref_rejects_dot_segment` (`bundle/./metrics.json`) |
| 15 | `export_models.py:326` | widen classification to `str` | `test_sharing_classification_rejects_unknown_value` (validates `ExportSharing` directly) |
| 16 | `export_models.py:158` | `{".",".."}` membership | **equivalent (reviewer-accepted)**: the pattern already excludes it; it may stay or go |
| 17 | `export_models.py:208` | `allow_inf_nan=False` | **equivalent (reviewer-accepted)** |
| 18–19 | `commit_reveal.py:35,36` | each `strict=True` | **equivalent (reviewer-accepted)** for JSON input |

The four equivalents (16–19) stay classified as equivalent and need no killing test. Any **new** check that Attempt 3 introduces is subject to the same duty.

### 10.9 Scope guard

- UD-02 is unchanged: only the local ledger and local file lock, with no central or global state. The shadow ledger in §10.4 is a temporary local copy, never shared.
- UD-01..UD-04 and AGENTS.md §4 are unchanged.
- There is no BRAIN submission path and no LLM matcher (D-07 Deferred).
- The matcher in `fts_matcher.py` is not in scope for Attempt 3, apart from fixture updates.

### 10.10 Required Attempt 3 tests (added to `tests/unit/test_collaboration.py`)

Every test asserts an exact reason or exception class, an unchanged destination (the file set of every root before and after), and the exposure row count where an import is involved.

1. **B1: the review's exact reproductions.**
   - Parametrized over the Attempt 1 strings: `access_token=<redacted>`, `api key: <redacted>`, `contact=person@example.invalid`, `data%2Fsealed%2Fresult.json`, `Ｐassword=<redacted>`.
   - Parametrized over the Attempt 2 strings: `ZONE_B/result.json`, `%7Aone%5Fb%2Fresult.json`, `unreleased%2Fresult.json`, `restricted/metrics.json`, `sealed/result.json`, `Zone B unreleased evaluation result`, `id_token=<redacted>`, `full_name=<redacted>`, `date_of_birth=<redacted>`, `live_account_id=<redacted>`.

   Each one is placed in `statistical_limitations` and **also** in one `_Label` field (`hypothesis.mechanism`). Import gives `QUARANTINED` with the reason from the §10.1b precedence (zone/sealed/unreleased/restricted → `RESTRICTED_CONTENT`; `*token*`/password/api key → `SECRET_DETECTED`; contact/full_name/date_of_birth/live_account → `PERSONAL_DATA_DETECTED`) and zero new exposures. On export, `ResearchExport` construction fails (pattern), and the pattern-valid twins `ZONE_B_RESULT`, `UNRELEASED_RESULT`, `ACCESS_TOKEN_REDACTED`, `LIVE_ACCOUNT_ID` placed in `hypothesis.mechanism` (lower-cased) and `failure_tags` raise the matching export exception with the exchange unchanged.
2. **Challenges**: `commit_challenge_hashes` with `challenge_id` `ZONE_B_SEALED` or `access_token_redacted` raises and writes no file. A hand-written commit file with a recomputed commitment and those ids makes reveal raise `CommitRevealError`.
3. `test_scan_valid_fixture_is_clean`: the schema field names plus the default fixture scan to `[]`. Also `test_scan_flags_each_*_needle_alone`: every needle in §10.1b, parametrized.
4. **B2/M2/M9 paths.**
   - A junction replaces the quarantine dir with `wq/export/node_b` **after** `PeerImporter` construction. The result is `QuarantinePathError`, the OWN source is intact, and the WQ tree is unchanged.
   - A drive-root ACL (`own = <drive>\\`, WQ on the same drive) is rejected; so are trailing-separator variants and a nested store, an equal store and a store aliased by a junction. Each fails both export and import closed.
   - Long-path boundaries: quarantine root padded so the sidecar path is exactly 259 characters succeeds, and at 260 it raises with the source intact. The export target is tested at 259 and 260 the same way.
   - A sidecar write failure leaves S0, and a copy failure leaves S1 with no partial data file, via the seams. A source basename of 135 and of 155 `x` succeeds with a bounded name.
   - The redirect seam (symlink mode, reparse-point attribute), and the native symlink test with the WinError 1314-only skip.
5. **M1**: duplicate members at the top level, in a nested record (`evaluation_accounting.search_trials_total`) and deep (`windows.is.start`) quarantine as `DUPLICATE_KEY`. For each commit member (`schema_version`, `namespace`, `researcher_id`, `challenge_id`, `card_hashes`, `committed_at_utc`, `commitment`), a duplicate makes reveal raise `CommitRevealError`, including when the last value equals the original.
6. **M5**: `_DroppingGraph` raises `ExposureLineageError` with an exposure row count delta of 0. A retry with the ordinary graph then returns `IMPORTED`, and a second retry returns `DUPLICATE_IGNORED`. Separately, a graph whose constructor rejects `(ledger)` raises `LedgerMismatchError` with delta 0.
7. **M6**: an UNKNOWN v1 and a numeric v2 are imported. The child references v2 via (a) `provenance.parents` only, (b) `parent_ids` only, (c) `peer_records_referenced` only, and (d) all three. Each case inherits the v1, v2 and child exposure ids, has `SHARED_EVALUATION_EXPOSURE`, and has `network_trial_count == "UNKNOWN"`; (d) equals (c). Out of order: child, then v2, then v1. The child's first result is UNKNOWN with `UNKNOWN_EXPOSURE`. After all three, a fresh walk of the child resolves every id.
8. **M10**: a single-field change for each `COMPARISON_FIELDS` entry (another valid code hash, `ETHUSDT`, narrowed `periods_used`, narrowed `windows.is`, narrowed evidence period, each manifest, each policy) gives `comparable=false` with that field in `mismatches`. Equivalent forms give `comparable=true`: date-only end vs `T23:59:59.999999Z`, reordered markets, and `V4.3.1-E1` vs `v4.3.1-e1`. A missing basis gives `MISSING:<field>`, and no counterpart gives `NO_COUNTERPART`. In every case the warnings and exposure rows are identical to the comparable control.
9. **§10.8 killers**: every test named in the §10.8 table.

**Done for Attempt 3** means §§10.1–10.10 are satisfied, `uv run pytest tests/unit/test_collaboration.py -q` passes, `uv run mypy --strict collaboration tests/unit/test_collaboration.py` passes, `dev_gate.py --task T3_06` exits 0, and the §10.8 table is in the report with zero survivors outside rows 16–19.
