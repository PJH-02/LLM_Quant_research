from __future__ import annotations

import ast
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import requests
import yaml
from requests.adapters import BaseAdapter

from adapters.genomic_wqb.headless_runner import HeadlessGenomicRunner, WQCandidateSpec
from adapters.genomic_wqb.module_guard import audit_wqb_no_submit_static, load_pure_module
from adapters.genomic_wqb.nosubmit_client import SafeWqbSessionFacade, make_nosubmit_client_class
from core.budget import BudgetManager
from core.cli_adapters import CliInvocationResult, sha256_hex
from core.contracts import CliProvider, SiloId, ZoneId
from core.exceptions import SubmitForbiddenError, ZoneAccessDeniedError
from core.model_gateway import ModelGateway
from registry.ledger import AppendOnlyLedger
from research.knowledge.atom_loader import load_atoms_from_yaml
from silos.worldquant.account_router import WQAccountRouter
from silos.worldquant.ledger_mirror import WQZoneCLedgerMirror
from silos.worldquant.manual_submit_cli import main as manual_submit_main
from silos.worldquant.w05_baseline import W05BaselineEngine
from silos.worldquant.w1_seeder import (
    W1KnowledgeSeeder,
    ZoneIsolationFilterError,
    filter_public_atoms_for_wq,
)
from tests.wq_official import correlation_body

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "wq"
RESPONSES = json.loads((FIXTURES / "mock_wqb_responses.json").read_text(encoding="utf-8-sig"))


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


_SUBMIT_VERB = "".join(map(chr, (115, 117, 98, 109, 105, 116)))
_SUBMIT_METHOD = _SUBMIT_VERB + "_alpha"
_SENTINEL = "SYNTHETIC_BASE_SUBMIT_REACHED"
_BASE_URL = "https://api.worldquantbrain.invalid"
_TYPE_CATALOG: dict[str, Any] = RESPONSES["type_catalog"]

_TYPED_LINT_SOURCE = r"""
import re

CATALOG = __CATALOG__
_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?)|([A-Za-z_][A-Za-z0-9_]*)|(.))")


class _Syntax(Exception):
    pass


def _tokens(code):
    out = []
    pos = 0
    code = code.strip()
    while pos < len(code):
        match = _TOKEN.match(code, pos)
        if match is None:
            break
        pos = match.end()
        if match.group(1):
            out.append(("num", match.group(1)))
        elif match.group(2):
            out.append(("id", match.group(2)))
        else:
            out.append(("sym", match.group(3)))
    return out


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0
        self.issues = []

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else ("end", "")

    def take(self):
        token = self.peek()
        self.pos += 1
        return token

    def expect(self, symbol):
        token = self.take()
        if token != ("sym", symbol):
            raise _Syntax("SYNTAX_ERROR: expected " + repr(symbol) + " got " + repr(token[1]))

    def expr(self):
        kind, text = self.take()
        if kind == "num":
            return "SCALAR"
        if kind != "id":
            raise _Syntax("SYNTAX_ERROR: unexpected token " + repr(text))
        if self.peek() == ("sym", "("):
            self.take()
            args = []
            if self.peek() != ("sym", ")"):
                args.append(self.expr())
                while self.peek() == ("sym", ","):
                    self.take()
                    args.append(self.expr())
            self.expect(")")
            return self.call(text, args)
        if text not in CATALOG["fields"]:
            self.issues.append("UNREGISTERED_FIELD: " + text)
            return None
        return CATALOG["fields"][text]

    def call(self, name, args):
        signature = CATALOG["operators"].get(name)
        if signature is None:
            self.issues.append("UNREGISTERED_OPERATOR: " + name)
            return None
        expected = signature["args"]
        if len(args) != len(expected):
            self.issues.append("ARITY_MISMATCH: " + name + " expects " + str(len(expected)))
            return signature["returns"]
        for index, (want, got) in enumerate(zip(expected, args), 1):
            if got is not None and got != want:
                self.issues.append(
                    "FIELD_TYPE_MISMATCH: " + name + " argument " + str(index)
                    + " expects " + want + ", got " + got
                )
        return signature["returns"]


def validate_alpha(code):
    if not code.strip():
        return ["empty expression"]
    parser = _Parser(_tokens(code))
    try:
        parser.expr()
        if parser.peek()[0] != "end":
            raise _Syntax("SYNTAX_ERROR: trailing tokens")
    except _Syntax as exc:
        return parser.issues + [str(exc)]
    return parser.issues
"""


def _stub_wqb_root(root: Path) -> Path:
    server = root / "server"
    _write(server / "__init__.py", '"""offline package"""\n')
    api_source = (
        "import requests\nBASE = "
        + repr(_BASE_URL)
        + "\nclass WqbApiClient:\n    def __init__(self, email, password, session=None, session_file=None):\n"
        + "        self.session = session or requests.Session()\n    def "
        + _SUBMIT_METHOD
        + "(self, alpha_id):\n        raise RuntimeError("
        + repr(_SENTINEL)
        + ")\n"
    )
    _write(server / "wqb_api.py", api_source)
    _write(
        server / "alpha_lint.py",
        _TYPED_LINT_SOURCE.replace("__CATALOG__", repr(_TYPE_CATALOG)),
    )
    _write(
        server / "research_v2.py",
        """
def canonicalize(expression, settings, delay):
    return {'canonical_key': expression + '|' + str(sorted(settings.items())) + '|' + str(delay)}
""",
    )
    _write(server / "genome_models.py", "def generate_population(**kwargs):\n    return []\n")
    _write(
        server / "bandit.py",
        """
def select_slots(*args, **kwargs): return []
def decay_to_bucket(value): return str(value)
def arm_keys_for_assignment(value): return ['offline-arm']
""",
    )
    _write(
        server / "directed_mutation.py",
        "def route(*args, **kwargs): return {'strategy': 'offline'}\n",
    )
    return root


class _NeverWire(BaseAdapter):
    def send(
        self, request: requests.PreparedRequest, *args: Any, **kwargs: Any
    ) -> requests.Response:
        raise AssertionError(f"unexpected transport send: {request.url}")

    def close(self) -> None:
        return None


class _TransportReached(Exception):
    """Raised by the counting transport so a control request visibly reaches the wire layer."""


class _CountingRejectingAdapter(BaseAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.invocations = 0

    def send(
        self, request: requests.PreparedRequest, *args: Any, **kwargs: Any
    ) -> requests.Response:
        self.invocations += 1
        raise _TransportReached(str(request.url))

    def close(self) -> None:
        return None


class _ScriptedBrain:
    def __init__(self, root: Path) -> None:
        api = load_pure_module("wqb_api", wqb_root=root)
        self.client_type = make_nosubmit_client_class(api)
        # (account_alias, alpha_id, call_kind) for every simulation and every Tier-2 check.
        self.events: list[tuple[str, str, str]] = []
        self.counter = 0
        self.check_response = RESPONSES["submittable"]
        self.metrics = RESPONSES["tier1_passing"]["harvest"]

    @property
    def calls(self) -> list[tuple[str, str, str]]:
        return self.events

    def attach(self, alias: str, role: str) -> Any:
        client = self.client_type(f"{alias}@example.invalid", "offline")
        client.session.mount("https://", _NeverWire())

        client.submit_simulation = lambda expression, settings: self._simulate(alias)
        client.poll = lambda progress_url: {
            "status": "COMPLETE",
            "alpha": {"id": progress_url.split(":", 1)[1]},
        }
        client.harvest_alpha = lambda alpha_id: self.metrics
        client.get_json = lambda path, *a: self._read(alias, path)
        return client

    def _simulate(self, alias: str) -> str:
        self.counter += 1
        alpha_id = f"alpha{self.counter}"
        self.events.append((alias, alpha_id, "simulate"))
        return f"progress:{alpha_id}"

    def _read(self, alias: str, path: str) -> dict[str, Any]:
        if path.endswith("/check"):
            return self._check(alias, path.split("/")[2])
        return correlation_body(0.24 if "self" in path else 0.35)

    def _check(self, alias: str, alpha_id: str) -> dict[str, Any]:
        self.events.append((alias, alpha_id, "check"))
        return dict(self.check_response)


class _DeterministicCliRunner:
    def __init__(self, artifact: dict[str, Any]) -> None:
        self._stdout = json.dumps({"status": "OK", "artifact": artifact})
        self.prompts: list[str] = []

    def invoke(
        self,
        provider: CliProvider,
        model_name: str,
        prompt_text: str,
        *,
        timeout_sec: float,
        work_dir: Path,
        effort: str = "medium",
    ) -> CliInvocationResult:
        del timeout_sec, work_dir, effort
        self.prompts.append(prompt_text)
        return CliInvocationResult(
            cli_provider=provider,
            model_name=model_name,
            raw_stdout=self._stdout,
            raw_stderr="",
            exit_code=0,
            wall_time_sec=0.05,
            prompt_sha256=sha256_hex(prompt_text),
            output_sha256=sha256_hex(self._stdout),
            quota_exhausted=False,
        )


def _offline_context(tmp_path: Path) -> tuple[Any, ...]:
    response_file = tmp_path / "wq_responses.json"
    response_file.write_text(json.dumps(RESPONSES), encoding="utf-8")
    responses = json.loads(response_file.read_text(encoding="utf-8"))
    account_doc = {
        "accounts": [
            {
                "alias": "standard",
                "role": "standard",
                "tier1_sim_enabled": True,
                "tier2_check_enabled": False,
                "regions": ["USA"],
                "default_universe": "TOP3000",
                "default_delay": 1,
                "daily_sim_quota": 20,
            },
            {
                "alias": "research_consultant",
                "role": "research_consultant",
                "tier1_sim_enabled": False,
                "tier2_check_enabled": True,
                "regions": ["USA"],
                "default_universe": "TOP3000",
                "default_delay": 1,
                "daily_sim_quota": 20,
            },
        ]
    }
    account_file = tmp_path / "accounts.yaml"
    account_file.write_text(yaml.safe_dump(account_doc), encoding="utf-8")
    budget = BudgetManager(tmp_path / "budget.sqlite", ROOT / "policies" / "budget_defaults.yaml")
    router = WQAccountRouter(account_file, budget)
    (tmp_path / "zone_c").mkdir(parents=True, exist_ok=True)
    ledger = AppendOnlyLedger(tmp_path / "zone_c" / "zone_c_ledger.sqlite", ZoneId.ZONE_C)
    ledger.initialize()
    mirror = WQZoneCLedgerMirror(ledger)
    stub_root = _stub_wqb_root(tmp_path / "GenomicWQB")
    brain = _ScriptedBrain(stub_root)
    roles = {"standard": "standard", "research_consultant": "research_consultant"}
    runner = HeadlessGenomicRunner(
        router,
        lambda alias: SafeWqbSessionFacade(brain.attach(alias, roles[alias]), alias, roles[alias]),
        budget,
        mirror,
        wqb_root=stub_root,
        refuse_settings=lambda _: None,
    )
    return responses, budget, router, ledger, mirror, runner, brain, stub_root


_SCOPE_ROOTS = (
    "src/core",
    "src/research",
    "skills",
    "src/evaluation",
    "src/adapters",
    "src/silos",
    "src/registry",
    "src/collaboration",
    "policies",
    "knowledge",
    "scripts",
    "strategies",
    "tools",
)
_REQUIRED_PY_ROOTS = frozenset(
    {
        "src/core",
        "src/research",
        "skills",
        "src/evaluation",
        "src/adapters",
        "src/silos",
        "src/registry",
        "src/collaboration",
        "knowledge",
        "strategies",
        "tools",
    }
)
_EXCLUDED_ROOTS = frozenset({"tests", "archive_v4_1", "history", "venv", "node_modules"})


def _discover_python_roots() -> set[str]:
    roots: set[str] = set()
    for entry in ROOT.iterdir():
        if not entry.is_dir() or entry.name.startswith(".") or entry.name in _EXCLUDED_ROOTS:
            continue
        if entry.name == "src":
            roots.update(
                f"src/{child.name}"
                for child in entry.iterdir()
                if child.is_dir() and next(child.rglob("*.py"), None) is not None
            )
        elif next(entry.rglob("*.py"), None) is not None:
            roots.add(entry.name)
    return roots


_GATE_DETECTOR_LINE = 58
_GATE_DETECTOR_MESSAGE = "string names the submission method"


def _is_gate_detector_constant(finding: str, root: Path) -> bool:
    """Match only ``tools/dev_gate.py``'s top-level detector assignment at its pinned line."""
    location, _, message = finding.partition(": ")
    path, _, line = location.rpartition(":")
    if path != "dev_gate.py" or message != _GATE_DETECTOR_MESSAGE or not line.isdigit():
        return False
    if int(line) != _GATE_DETECTOR_LINE:
        return False
    # read_text normalizes \r\n and \r to \n, matching ast's physical line numbering.
    # Split on \n only: splitlines() also breaks on \f, \v, \x85, \u2028 and \u2029.
    text = (root / "tools" / path).read_text(encoding="utf-8")
    lines = text.split("\n")
    if len(lines) < _GATE_DETECTOR_LINE:
        return False
    if lines[_GATE_DETECTOR_LINE - 1] != f'SUBMIT_METHOD = "{_SUBMIT_METHOD}"':
        return False
    intersecting = [
        stmt
        for stmt in ast.parse(text).body
        if stmt.lineno <= _GATE_DETECTOR_LINE <= (stmt.end_lineno or stmt.lineno)
    ]
    if len(intersecting) != 1:
        return False
    stmt = intersecting[0]
    return (
        isinstance(stmt, ast.Assign)
        and stmt.lineno == _GATE_DETECTOR_LINE
        and stmt.end_lineno == _GATE_DETECTOR_LINE
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
        and stmt.targets[0].id == "SUBMIT_METHOD"
        and isinstance(stmt.value, ast.Constant)
        and stmt.value.value == _SUBMIT_METHOD
    )


def _filter_gate_detector(findings: list[str], root: Path) -> list[str]:
    """Exempt at most one finding; every other finding must survive."""
    matches = [f for f in findings if _is_gate_detector_constant(f, root)]
    if len(matches) != 1:
        return findings
    remaining = list(findings)
    remaining.remove(matches[0])
    return remaining


def _audit_roots(root: Path, directories: list[str]) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for directory in directories:
        findings = audit_wqb_no_submit_static(root / directory)
        if directory == "tools":
            findings = _filter_gate_detector(findings, root)
        result[directory] = findings
    return result


def _probe_method_level_block(tmp_path: Path) -> None:
    """The base ``submit`` method raises a sentinel: only the method override can stop it."""
    stub_root = _stub_wqb_root(tmp_path / "method_stub")
    api = load_pure_module("wqb_api", wqb_root=stub_root)
    with pytest.raises(RuntimeError, match=_SENTINEL):  # control: the sentinel is reachable
        getattr(api.WqbApiClient("base@example.invalid", "offline"), _SUBMIT_METHOD)("alpha-1")
    client = make_nosubmit_client_class(api)("offline@example.invalid", "offline")
    client.session.mount("https://", _NeverWire())
    with pytest.raises(SubmitForbiddenError):
        getattr(client, _SUBMIT_METHOD)("alpha-1")
    facade = SafeWqbSessionFacade(client, "standard", "standard")
    with pytest.raises(SubmitForbiddenError):
        getattr(facade, _SUBMIT_METHOD)("alpha-1")


def _probe_http_level_block(tmp_path: Path) -> None:
    """Raw HTTP submissions are refused before any transport invocation (reserved host)."""
    stub_root = _stub_wqb_root(tmp_path / "http_stub")
    api = load_pure_module("wqb_api", wqb_root=stub_root)
    client = make_nosubmit_client_class(api)("offline@example.invalid", "offline")
    transport = _CountingRejectingAdapter()
    client.session.mount("https://", transport)
    base = f"{_BASE_URL}/alphas/alpha-1"
    blocked = (
        f"{base}/{_SUBMIT_VERB}",
        f"{base}/%73ubmit",
        f"{base}/%2573ubmit",
        f"{_BASE_URL}/alphas/alpha-1/{_SUBMIT_VERB}/",
    )
    for url in blocked:
        with pytest.raises(SubmitForbiddenError):
            client.session.post(url)
    assert transport.invocations == 0
    with pytest.raises(_TransportReached):  # control: a non-submission call does reach transport
        client.session.get(base)
    assert transport.invocations == 1


def test_w0_static_and_runtime_nosubmit_gate(tmp_path: Path) -> None:
    discovered = _discover_python_roots()
    assert _REQUIRED_PY_ROOTS <= discovered, sorted(_REQUIRED_PY_ROOTS - discovered)
    assert discovered <= set(_SCOPE_ROOTS), sorted(discovered - set(_SCOPE_ROOTS))
    assert not list(ROOT.glob("*.py")), "top-level python files escape the no-submit audit"
    assert not list((ROOT / "src").glob("*.py")), (
        "loose src python files escape the no-submit audit"
    )
    for directory, findings in _audit_roots(ROOT, sorted(discovered)).items():
        assert findings == [], directory
    _probe_method_level_block(tmp_path)
    _probe_http_level_block(tmp_path)


def _synthetic_gate_tree(tmp_path: Path, tail: str) -> Path:
    tree = tmp_path / "synthetic_tree"
    pad = "\n".join(f"# pad {i}" for i in range(_GATE_DETECTOR_LINE - 1))
    _write(
        tree / "tools" / "dev_gate.py",
        pad + f'\nSUBMIT_METHOD = "{_SUBMIT_METHOD}"\n' + tail,
    )
    return tree


def test_gate_detector_exemption_is_pinned_to_single_top_level_line(tmp_path: Path) -> None:
    detector = f'SUBMIT_METHOD = "{_SUBMIT_METHOD}"'
    only = _synthetic_gate_tree(tmp_path / "only", "")
    assert _audit_roots(only, ["tools"])["tools"] == []
    tail = f'def probe(client):\n    {detector}\n    getattr(client, SUBMIT_METHOD)("t")\n'
    dup = _synthetic_gate_tree(tmp_path / "dup", tail)
    raw = audit_wqb_no_submit_static(dup / "tools")
    assert [f.split(": ")[0] for f in raw] == ["dev_gate.py:58", "dev_gate.py:60"]
    survivors = _audit_roots(dup, ["tools"])["tools"]
    assert [f.split(": ")[0] for f in survivors] == ["dev_gate.py:60"]
    moved = tmp_path / "moved"
    _write(moved / "tools" / "dev_gate.py", f"\n{detector}\n")
    assert _audit_roots(moved, ["tools"])["tools"] != []
    nested = tmp_path / "nested"
    _write(nested / "tools" / "sub" / "dev_gate.py", "\n" * 57 + detector + "\n")
    assert _audit_roots(nested, ["tools"])["tools"] != []
    indented = _synthetic_gate_tree(tmp_path / "ind", "")
    gate = indented / "tools" / "dev_gate.py"
    lines = gate.read_text(encoding="utf-8").splitlines()
    lines[57] = " " + lines[57]
    lines[0] = "if True:"
    gate.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert _audit_roots(indented, ["tools"])["tools"] != []


_NON_NEWLINE_BREAKS = ("\f", "\u2028", "\v", "\x85", "\u2029")


def _gate_tree_from_source(tmp_path: Path, source: str) -> Path:
    tree = tmp_path / "synthetic_tree"
    _write(tree / "tools" / "dev_gate.py", source)
    return tree


@pytest.mark.parametrize("sep", _NON_NEWLINE_BREAKS)
def test_gate_detector_exemption_rejects_comment_line_shift(tmp_path: Path, sep: str) -> None:
    """A separator inside a comment must not shift the detector text onto physical line 58."""
    source = (
        "\n" * 56
        + f'#{sep}SUBMIT_METHOD = "{_SUBMIT_METHOD}"\n'
        + f'OTHER = "{_SUBMIT_METHOD}"\n'
        + "def probe(client):\n"
        + '    getattr(client, OTHER)("test")\n'
    )
    tree = _gate_tree_from_source(tmp_path, source)
    physical = (tree / "tools" / "dev_gate.py").read_text(encoding="utf-8").split("\n")
    assert physical[_GATE_DETECTOR_LINE - 1] == f'OTHER = "{_SUBMIT_METHOD}"'
    raw = audit_wqb_no_submit_static(tree / "tools")
    assert [f.split(": ")[0] for f in raw] == ["dev_gate.py:58"]
    assert not _is_gate_detector_constant(raw[0], tree)
    assert _audit_roots(tree, ["tools"])["tools"] == raw


@pytest.mark.parametrize("sep", ("\f", "\u2028"))
def test_gate_detector_exemption_rejects_same_line_suffix(tmp_path: Path, sep: str) -> None:
    """Extra code on the detector's physical line must keep the finding alive."""
    source = (
        "\n" * 57
        + f'SUBMIT_METHOD = "{_SUBMIT_METHOD}"{sep}; getattr(client, SUBMIT_METHOD)("test")\n'
    )
    tree = _gate_tree_from_source(tmp_path, source)
    text = (tree / "tools" / "dev_gate.py").read_text(encoding="utf-8")
    if sep == "\f":  # form feed is legal whitespace: the line holds two top-level statements
        stmts = [
            s
            for s in ast.parse(text).body
            if s.lineno <= _GATE_DETECTOR_LINE <= (s.end_lineno or s.lineno)
        ]
        assert len(stmts) == 2
    else:  # U+2028 is not legal outside comments and strings: the source cannot parse
        with pytest.raises(SyntaxError):
            ast.parse(text)
    raw = audit_wqb_no_submit_static(tree / "tools")
    assert raw, "control: the auditor must flag the synthetic line"
    assert all(not _is_gate_detector_constant(f, tree) for f in raw)
    assert _audit_roots(tree, ["tools"])["tools"] == raw


def test_gate_detector_exemption_rejects_other_ast_on_line_58(tmp_path: Path) -> None:
    """Exact line text is not enough: the sole top-level statement must be the detector."""
    detector = f'SUBMIT_METHOD = "{_SUBMIT_METHOD}"'
    wrapped = _gate_tree_from_source(
        tmp_path / "wrapped", "\n" * 56 + "OTHER = dict(\n" + detector + "\n)\n"
    )
    wrapped_text = (wrapped / "tools" / "dev_gate.py").read_text(encoding="utf-8")
    assert wrapped_text.split("\n")[_GATE_DETECTOR_LINE - 1] == detector
    raw = audit_wqb_no_submit_static(wrapped / "tools")
    assert raw, "control: the auditor must flag the wrapped string"
    assert all(not _is_gate_detector_constant(f, wrapped) for f in raw)
    assert _audit_roots(wrapped, ["tools"])["tools"] == raw
    annotated = _gate_tree_from_source(
        tmp_path / "annotated", "\n" * 57 + f'SUBMIT_METHOD: str = "{_SUBMIT_METHOD}"\n'
    )
    raw = audit_wqb_no_submit_static(annotated / "tools")
    assert raw, "control: the auditor must flag the annotated assignment"
    assert _audit_roots(annotated, ["tools"])["tools"] == raw
    crlf = tmp_path / "crlf" / "tools" / "dev_gate.py"
    crlf.parent.mkdir(parents=True)
    crlf.write_bytes(("\r\n" * 57 + detector + "\r\n").encode("utf-8"))
    assert _audit_roots(tmp_path / "crlf", ["tools"])["tools"] == []


_ZONE_FILES = ("zone_a", "zone_b", "zone_c")


def _write_zone_config(zone_root: Path, db_path: Path, cfg_path: Path) -> None:
    for name in _ZONE_FILES:
        _write(zone_root / name / "placeholder.txt", "offline\n")
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "zones": {
                    "ZONE_A": {
                        "root": str(zone_root / "zone_a"),
                        "ledger_db": str(zone_root / "zone_a" / "zone_a_ledger.sqlite"),
                        "os_account": "qa_a",
                    },
                    "ZONE_B": {
                        "root": str(zone_root / "zone_b"),
                        "ledger_db": str(zone_root / "zone_b" / "zone_b_ledger.sqlite"),
                        "os_account": "qa_b",
                    },
                    "ZONE_C": {
                        "root": str(zone_root / "zone_c"),
                        "ledger_db": str(db_path),
                        "os_account": "qa_c",
                    },
                }
            }
        ),
        encoding="utf-8",
    )


def _record_manual(zone_root: Path, db_path: Path, cfg_path: Path, alpha_id: str) -> int:
    return manual_submit_main(
        [
            "record",
            "--alpha-id",
            alpha_id,
            "--account",
            "research_consultant",
            "--zones-config",
            str(cfg_path),
            "--override-root",
            str(zone_root),
            "--ledger-db",
            str(db_path),
        ]
    )


def test_w05_to_w1_full_round_with_two_tier_routing(tmp_path: Path) -> None:
    responses, budget, router, ledger, mirror, runner, brain, stub_root = _offline_context(tmp_path)
    atom_records = load_atoms_from_yaml(FIXTURES / "public_pool_a_sample.yaml")
    assert len(atom_records) == 4
    atoms = [atom.model_dump() for atom in atom_records]
    safe_atoms = [
        {key: value for key, value in atom.items() if key != "raw_payload"} for atom in atoms[:3]
    ]
    public_atoms = filter_public_atoms_for_wq(atoms[:3])
    assert len(public_atoms) == 3
    with pytest.raises(ZoneIsolationFilterError):
        filter_public_atoms_for_wq(atoms)

    model_response = {
        "templates": [
            {
                "economic_idea": "Liquidity pressure can affect short horizon returns.",
                "fields": ["close"],
                "operators": ["rank", "ts_delta"],
                "expression_template": "rank(ts_delta(close, {window}))",
                "parameter_slots": {"window": [5]},
                "expected_behavior": "Capture short horizon price pressure.",
                "family": "liquidity",
                "source_atom_ids": ["PUB-A-001"],
            }
        ]
    }
    cli_runner = _DeterministicCliRunner(model_response)
    transcript_dir = tmp_path / "zone_c" / "transcripts"
    gateway = ModelGateway(
        ROOT / "policies" / "model_routing.yaml",
        cli_runner,
        budget,
        ledger,
        transcript_dir=transcript_dir,
        silo=SiloId.WQ,
    )
    seeder = W1KnowledgeSeeder(gateway, mirror)
    seeds = seeder.propose_templates(
        region="USA",
        universe="TOP3000",
        delay=1,
        public_atoms=safe_atoms,
        allowed_fields={"close", "volume"},
        allowed_ops={"rank", "ts_delta"},
        recent_families=[],
        campaign_id="offline-wq",
        field_categories={"close": "price"},
    )
    assert len(seeds) == 1 and seeds[0].source_tag == "w1_knowledge"
    assert len(cli_runner.prompts) == 1
    assert "PRIVATE-OWN-001" not in cli_runner.prompts[0]
    assert list(transcript_dir.glob("*.json"))

    engine = W05BaselineEngine(runner, wqb_root=stub_root, reports_dir=tmp_path / "reports")
    brain.check_response = responses["submittable"]
    result = engine.run_round(campaign_id="offline-wq", round_num=1, extra_seeds=seeds)
    assert result["state_counts"] == {"SUBMITTABLE": 1}
    assert len(result["submittable_reports"]) == 1

    # Exact call identities: standard sim -> consultant sim -> exactly one consultant check.
    assert len(brain.events) == 3, brain.events
    standard_sim, consultant_sim, consultant_check = brain.events
    assert standard_sim[0] == "standard" and standard_sim[2] == "simulate"
    assert consultant_sim[0] == "research_consultant" and consultant_sim[2] == "simulate"
    assert consultant_check[0] == "research_consultant" and consultant_check[2] == "check"
    alpha_id_consultant = consultant_sim[1]
    assert consultant_check[1] == alpha_id_consultant != standard_sim[1]
    assert [e for e in brain.events if e[2] == "check" and e[0] == "standard"] == []
    assert [e for e in brain.events if e[2] == "check" and e[1] == standard_sim[1]] == []
    assert router.remaining_sim_quota("standard") == 19

    report_json = Path(result["submittable_reports"][0]).with_suffix(".json")
    report = json.loads(report_json.read_text(encoding="utf-8"))
    assert [entry["alpha_id"] for entry in report["submittable"]] == [alpha_id_consultant]
    assert report["submittable"][0]["account_alias"] == "research_consultant"
    check_rows = ledger.query_events(table="wq_checks")
    assert len(check_rows) == 1
    assert check_rows[0]["alpha_id"] == alpha_id_consultant
    assert check_rows[0]["account"] == "research_consultant"
    assert check_rows[0]["status"] == "SUBMITTABLE" and check_rows[0]["source"] == "OFFICIAL"

    # Manual handoff through the CLI against the SAME Zone C database and the reported alpha id.
    db_path = tmp_path / "zone_c" / "zone_c_ledger.sqlite"
    cfg_path = tmp_path / "zones.yaml"
    _write_zone_config(tmp_path, db_path, cfg_path)
    assert _record_manual(tmp_path, db_path, cfg_path, report["submittable"][0]["alpha_id"]) == 0
    history = ledger.query_events(table="wq_submission_history")
    assert len(history) == 1
    assert history[0]["alpha_id"] == alpha_id_consultant
    assert history[0]["account"] == "research_consultant"
    assert history[0]["submission_status"] == "SUBMITTED"
    assert history[0]["submission_method"] == "MANUAL"
    assert len(ledger.query_events(table="wq_checks")) == 1
    assert len(brain.events) == 3  # the manual record triggered no further BRAIN calls


def test_wq_field_type_mismatch_rejected_before_sim(tmp_path: Path) -> None:
    from silos.worldquant.w1_seeder import WQTemplateDraft, draft_to_candidates

    responses, _budget, router, _ledger, _mirror, runner, brain, _stub_root = _offline_context(
        tmp_path
    )
    catalog = responses["type_catalog"]
    mismatch = responses["type_mismatch_error"]
    assert catalog["fields"][mismatch["field"]] == mismatch["actual_type"] == "VECTOR"
    assert catalog["operators"][mismatch["operator"]]["args"][0] == mismatch["expected_type"]
    assert responses["unregistered_field_error"]["error"] == "UNREGISTERED_FIELD"

    def build(
        template: str, fields: list[str], operators: list[str], slots: dict[str, list[int]]
    ) -> list[WQCandidateSpec]:
        draft = WQTemplateDraft(
            economic_idea="Probe registered-field type validation",
            fields=fields,
            operators=operators,
            expression_template=template,
            parameter_slots=slots,
            expected_behavior="Type mismatches are rejected before simulation",
            family="typing",
            source_atom_ids=["PUB-A-001"],
        )
        return draft_to_candidates(
            draft,
            allowed_fields={"close", "anl_eps_vector"},
            allowed_ops={"rank", "ts_delta", "vec_avg"},
            settings={"region": "USA", "delay": 1},
            source_atom_ids={"PUB-A-001"},
        )

    # Registered VECTOR field into a MATRIX-only operator: passes the allowlist, must fail lint.
    invalid = build(
        "rank(ts_delta(anl_eps_vector, {window}))",
        ["anl_eps_vector"],
        ["rank", "ts_delta"],
        {"window": [5]},
    )
    assert len(invalid) == 1
    controls = [
        build("rank(vec_avg(anl_eps_vector))", ["anl_eps_vector"], ["rank", "vec_avg"], {}),
        build("rank(ts_delta(close, {window}))", ["close"], ["rank", "ts_delta"], {"window": [5]}),
    ]
    assert all(len(control) == 1 for control in controls)

    quota_before = router.remaining_sim_quota("standard")
    ok, issues, _key = runner.lint_and_canonicalize(invalid[0])
    assert not ok
    assert len(issues) == 1
    assert issues[0].startswith("FIELD_TYPE_MISMATCH: ts_delta argument 1")
    assert "expects MATRIX, got VECTOR" in issues[0]
    outcomes = runner.run_batch(invalid, campaign_id="offline-wq")
    assert len(outcomes) == 1
    assert outcomes[0].sim_slots_consumed == 0 and outcomes[0].tier1_account == "-"
    assert outcomes[0].tier1_metrics["lint_issues"] == issues
    assert brain.events == []
    assert router.remaining_sim_quota("standard") == quota_before == 20

    for control in controls:
        control_ok, control_issues, _ = runner.lint_and_canonicalize(control[0])
        assert control_ok and control_issues == []
    unregistered = WQCandidateSpec(
        "rank(unknown_field_xyz)", {"region": "USA", "delay": 1}, None, "typing", "w1_knowledge"
    )
    assert runner.lint_and_canonicalize(unregistered)[1] == [
        "UNREGISTERED_FIELD: unknown_field_xyz"
    ]
    assert brain.events == [] and router.remaining_sim_quota("standard") == 20


_NEGATIVE_CASES = (
    ("pass_6_capping_fallback", "CHECK_UNVERIFIED", "FALLBACK"),
    ("pending", "CHECKS_PENDING", "OFFICIAL"),
    ("error", "CHECK_UNVERIFIED", "UNVERIFIED"),
    ("corr_blocked", "CORR_BLOCKED", "OFFICIAL"),
)


def _seed() -> WQCandidateSpec:
    return WQCandidateSpec(
        "rank(ts_delta(close, 5))", {"region": "USA", "delay": 1}, None, "liquidity", "w1_knowledge"
    )


def _real_round(tmp_path: Path, response_key: str) -> tuple[dict[str, Any], Any, Any, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    responses, _budget, _router, ledger, _mirror, runner, brain, stub_root = _offline_context(
        tmp_path
    )
    brain.check_response = responses[response_key]
    reports = tmp_path / "reports"
    engine = W05BaselineEngine(runner, wqb_root=stub_root, reports_dir=reports)
    result = engine.run_round(campaign_id="offline-wq", round_num=1, extra_seeds=[_seed()])
    return result, ledger, brain, reports


@pytest.mark.parametrize(("response_key", "state", "source"), _NEGATIVE_CASES)
def test_pending_error_fallback_blocked_from_submittable(
    tmp_path: Path, response_key: str, state: str, source: str
) -> None:
    result, ledger, brain, reports = _real_round(tmp_path / response_key, response_key)
    assert result["state_counts"] == {state: 1}
    assert result["submittable_reports"] == []
    assert not list(reports.glob("*"))
    rows = ledger.query_events(table="wq_checks")
    assert len(rows) == 1
    assert rows[0]["status"] == state and rows[0]["source"] == source
    assert rows[0]["status"] != "SUBMITTABLE"
    assert [e[2] for e in brain.events] == ["simulate", "simulate", "check"]
    assert brain.events[2][0] == "research_consultant"


def test_submittable_positive_control_through_real_round(tmp_path: Path) -> None:
    result, ledger, brain, reports = _real_round(tmp_path, "submittable")
    assert result["state_counts"] == {"SUBMITTABLE": 1}
    assert len(result["submittable_reports"]) == 1
    rows = ledger.query_events(table="wq_checks")
    assert len(rows) == 1
    assert rows[0]["status"] == "SUBMITTABLE" and rows[0]["source"] == "OFFICIAL"
    assert rows[0]["alpha_id"] == brain.events[2][1]
    assert len(list(reports.glob("*.json"))) == 1


def test_manual_submit_and_append_only_immutability(tmp_path: Path) -> None:
    zone_root = tmp_path / "zones"
    db_path = zone_root / "zone_c" / "zone_c_ledger.sqlite"
    zone_cfg = tmp_path / "zones.yaml"
    _write_zone_config(zone_root, db_path, zone_cfg)
    assert _record_manual(zone_root, db_path, zone_cfg, "offline-alpha") == 0
    ledger = AppendOnlyLedger(db_path, ZoneId.ZONE_C)
    ledger.initialize()
    ledger.initialize()
    rows = ledger.query_events(table="wq_submission_history")
    assert len(rows) == 1 and rows[0]["submission_status"] == "SUBMITTED"
    with sqlite3.connect(db_path) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append_only_table_mutation_forbidden"):
            connection.execute(
                "UPDATE wq_submission_history SET account='mutated' WHERE alpha_id='offline-alpha'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="append_only_table_mutation_forbidden"):
            connection.execute("DELETE FROM wq_submission_history WHERE alpha_id='offline-alpha'")
    with pytest.raises(ZoneAccessDeniedError):
        AppendOnlyLedger(zone_root / "zone_a" / "zone_a_ledger.sqlite", ZoneId.ZONE_C)
    with pytest.raises(ZoneAccessDeniedError):
        WQZoneCLedgerMirror(
            AppendOnlyLedger(zone_root / "zone_a" / "zone_a_ledger.sqlite", ZoneId.ZONE_A)
        )
