"""T1A_01 W0 gate: pure-module guard, no-submit client, Zone C credential vault."""

from __future__ import annotations

import importlib
import subprocess
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import requests
import yaml
from requests.adapters import BaseAdapter

from adapters.genomic_wqb import module_guard
from adapters.genomic_wqb.live_session import BrainSession
from adapters.genomic_wqb.module_guard import (
    FORBIDDEN_MODULES,
    PURE_ALLOWED_MODULES,
    ForbiddenModuleImportError,
    audit_wqb_no_submit_static,
    install_import_guard,
    load_pure_module,
)
from adapters.genomic_wqb.nosubmit_client import (
    SUBMIT_URL_PATTERN,
    SafeWqbSessionFacade,
    is_submit_url,
    make_nosubmit_client_class,
)
from adapters.genomic_wqb.vault import (
    VaultCorruptedError,
    VaultCredentialMissingError,
    VaultKeyMissingError,
    WqbCredentialVault,
)
from core.contracts import ZoneId
from core.exceptions import PolicyViolationError, SubmitForbiddenError, ZoneAccessDeniedError

REPO_ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = REPO_ROOT / "policies" / "wq_accounts.yaml"
BASE = "https://api.worldquantbrain.com"
EXT_PREFIX = "genomic_wqb_ext"
SAFE_METHODS = (
    "authenticate",
    "refresh_token",
    "seconds_to_expiry",
    "sim_quota",
    "accessible_operators",
    "accessible_datasets",
    "submit_simulation",
    "poll",
    "cancel",
    "harvest_alpha",
    "check_alpha",
    "read_self_correlation",
    "read_prod_correlation",
    "get_json",
)


def _real_wqb_root() -> Path:
    raw = yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8"))
    return Path(raw["genomic_wqb_root"])


REAL_WQB_ROOT = _real_wqb_root()
REAL_WQB_PRESENT = (REAL_WQB_ROOT / "server" / "wqb_api.py").is_file()

STUB_WQB_API = """
import requests
from . import criteria as _criteria

BASE = "https://api.worldquantbrain.com"


class WqbApiClient:
    def __init__(self, email, password, session=None, session_file=None):
        self.email = email
        self.password = password
        self.session = session or requests.Session()
        self.session_file = session_file

    def submit_alpha(self, alpha_id, stop_event=None, deadline_s=None):
        self.session.post(BASE + "/alphas/" + alpha_id + "/submit")
        return True, "submitted"

    def get_json(self, path, deadline_s=45.0):
        return self.session.get(BASE + path).json()

    def set_alpha_description(self, alpha_id, description):
        return True
"""

STUB_SAFE_METHODS = "".join(
    f"\n    def {name}(self, *args, **kwargs):\n        return ({name!r}, args, kwargs)\n"
    for name in SAFE_METHODS
    if name != "get_json"
)


@pytest.fixture(autouse=True)
def _unmount_virtual_package() -> Iterator[None]:
    yield
    for name in [n for n in sys.modules if n == EXT_PREFIX or n.startswith(EXT_PREFIX + ".")]:
        del sys.modules[name]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def stub_wqb_root(tmp_path: Path) -> Path:
    """A synthetic GenomicWQB checkout with pure modules and booby-trapped forbidden ones."""
    root = tmp_path / "GenomicWQB"
    server = root / "server"
    _write(server / "__init__.py", '"""stub server package (never executed)."""\n')
    _write(
        server / "alpha_ast.py",
        "def parse(code):\n    return {'op': code.strip()} if code.strip() else None\n",
    )
    _write(
        server / "criteria.py",
        "def submittability(metrics, delay=None):\n"
        "    return min(1.0, float(metrics.get('sharpe', 0.0)) / 2.0)\n",
    )
    _write(server / "wqb_api.py", STUB_WQB_API + STUB_SAFE_METHODS)
    for forbidden in FORBIDDEN_MODULES:
        _write(
            server / f"{forbidden}.py",
            "from pathlib import Path\n"
            f"Path(__file__).with_name('{forbidden}.EXECUTED').write_text('x', encoding='utf-8')\n",
        )
    # Pure-allowlisted modules that transitively reach for forbidden ones.
    _write(server / "bandit.py", "from . import submit_push\n")
    _write(server / "selection.py", "from .worker import run\n")
    _write(
        server / "reward.py",
        "import importlib\nimportlib.import_module('genomic_wqb_ext.server.superalpha')\n",
    )
    _write(server / "pyramids.py", "from . import APP\n")
    return root


def _executed_markers(root: Path) -> list[str]:
    return sorted(p.name for p in (root / "server").glob("*.EXECUTED"))


def _bytecode_artifacts(root: Path) -> list[Path]:
    return [*root.rglob("__pycache__"), *root.rglob("*.pyc")]


class RecordingAdapter(BaseAdapter):
    """Transport double: records every request that reaches the wire, never opens a socket."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []

    def send(
        self, request: requests.PreparedRequest, *args: Any, **kwargs: Any
    ) -> requests.Response:
        self.sent.append(str(request.url))
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"ok": true}'
        response.headers["Content-Type"] = "application/json"
        response.url = str(request.url)
        response.request = request
        return response

    def close(self) -> None:
        return None


def _client_module(kind: str, stub_root: Path) -> ModuleType:
    if kind == "real":
        if not REAL_WQB_PRESENT:
            pytest.skip("real GenomicWQB checkout not present")
        return load_pure_module("wqb_api", wqb_root=REAL_WQB_ROOT)
    return load_pure_module("wqb_api", wqb_root=stub_root)


def _hardened_client(kind: str, stub_root: Path) -> tuple[Any, RecordingAdapter]:
    cls = make_nosubmit_client_class(_client_module(kind, stub_root))
    client = cls("researcher@example.invalid", "not-a-real-password")
    recorder = RecordingAdapter()
    client.session.mount("https://", recorder)
    client.session.mount("http://", recorder)
    return client, recorder


def _git_status(root: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(root), "--no-optional-locks", "status", "--porcelain", "-uall"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout


# --------------------------------------------------------------------------- import guard


def test_forbidden_modules_blocked_by_import_guard(
    stub_wqb_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("app", "worker", "submit_push", "superalpha"):
        with pytest.raises(ForbiddenModuleImportError):
            load_pure_module(name, wqb_root=stub_wqb_root)
    load_pure_module("alpha_ast", wqb_root=stub_wqb_root)  # mounts the virtual package
    # Even with the checkout itself importable as a plain ``server`` package.
    monkeypatch.syspath_prepend(str(stub_wqb_root))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    try:
        for name in sorted(FORBIDDEN_MODULES):
            for full in (
                name,
                f"server.{name}",
                f"{EXT_PREFIX}.server.{name}",
                f"{EXT_PREFIX}.server.{name}.inner",
                f"{EXT_PREFIX}.server.{name.upper()}",
            ):
                with pytest.raises(ForbiddenModuleImportError):
                    importlib.import_module(full)
                assert full not in sys.modules
    finally:
        for loaded in [n for n in sys.modules if n == "server" or n.startswith("server.")]:
            del sys.modules[loaded]
    assert _executed_markers(stub_wqb_root) == []


def test_import_guard_is_idempotent_and_first() -> None:
    install_import_guard()
    install_import_guard()
    guards = [f for f in sys.meta_path if isinstance(f, module_guard.ForbiddenImportFinder)]
    assert len(guards) == 1
    assert sys.meta_path[0] is guards[0]


def test_unknown_or_dotted_module_names_rejected(stub_wqb_root: Path) -> None:
    for name in ("auth", "db", "alpha_ast.sub", "../app", ""):
        with pytest.raises(ValueError):
            load_pure_module(name, wqb_root=stub_wqb_root)
    with pytest.raises(FileNotFoundError):
        load_pure_module("research_v2", wqb_root=stub_wqb_root)  # allowed but absent
    with pytest.raises(FileNotFoundError):
        load_pure_module("alpha_ast", wqb_root=stub_wqb_root.parent / "missing")


@pytest.mark.parametrize(
    ("pure_name", "forbidden"),
    [
        ("bandit", "submit_push"),
        ("selection", "worker"),
        ("reward", "superalpha"),
        ("pyramids", "app"),
    ],
)
def test_transitive_forbidden_import_blocked(
    stub_wqb_root: Path, pure_name: str, forbidden: str
) -> None:
    with pytest.raises(ForbiddenModuleImportError):
        load_pure_module(pure_name, wqb_root=stub_wqb_root)
    assert f"{EXT_PREFIX}.server.{forbidden}" not in sys.modules
    assert _executed_markers(stub_wqb_root) == []


def test_preloaded_forbidden_module_fails_closed(stub_wqb_root: Path) -> None:
    planted = f"{EXT_PREFIX}.server.worker"
    sys.modules[planted] = ModuleType(planted)
    try:
        with pytest.raises(ForbiddenModuleImportError):
            load_pure_module("alpha_ast", wqb_root=stub_wqb_root)
    finally:
        sys.modules.pop(planted, None)


def test_safe_pure_modules_load_without_error(stub_wqb_root: Path) -> None:
    alpha_ast = load_pure_module("alpha_ast", wqb_root=stub_wqb_root)
    criteria = load_pure_module("criteria", wqb_root=stub_wqb_root)
    assert alpha_ast.parse("rank(close)") == {"op": "rank(close)"}
    assert criteria.submittability({"sharpe": 1.0}) == pytest.approx(0.5)
    assert alpha_ast.__name__ == f"{EXT_PREFIX}.server.alpha_ast"
    assert _bytecode_artifacts(stub_wqb_root) == []
    assert _executed_markers(stub_wqb_root) == []
    assert not sys.dont_write_bytecode or sys.flags.dont_write_bytecode


@pytest.mark.skipif(not REAL_WQB_PRESENT, reason="real GenomicWQB checkout not present")
def test_real_genomic_wqb_pure_modules_load_and_tree_stays_clean() -> None:
    before = _git_status(REAL_WQB_ROOT)
    assert before == ""
    alpha_ast = load_pure_module("alpha_ast")  # default root comes from wq_accounts.yaml
    criteria = load_pure_module("criteria", wqb_root=REAL_WQB_ROOT)
    tree = alpha_ast.parse("rank(ts_delta(close, 5))")
    assert tree is not None
    assert "ts_delta" in alpha_ast.operators_used("rank(ts_delta(close, 5))")
    score = criteria.submittability({"sharpe": 1.6, "fitness": 1.1, "turnover": 0.2})
    assert isinstance(score, float)
    assert 0.0 <= score <= 1.0
    wqb_api = load_pure_module("wqb_api", wqb_root=REAL_WQB_ROOT)
    assert isinstance(wqb_api.WqbApiClient, type)
    assert not any(n.endswith((".app", ".worker", ".submit_push")) for n in sys.modules)
    assert _git_status(REAL_WQB_ROOT) == ""
    assert not (REAL_WQB_ROOT / "server" / "__pycache__").exists()


# --------------------------------------------------------------------------- no-submit client


@pytest.mark.parametrize("kind", ["stub", "real"])
def test_nosubmit_client_blocks_submit_alpha_method(stub_wqb_root: Path, kind: str) -> None:
    client, recorder = _hardened_client(kind, stub_wqb_root)
    with pytest.raises(SubmitForbiddenError):
        client.submit_alpha("alpha123")
    with pytest.raises(SubmitForbiddenError):
        client.submit_alpha(alpha_id="alpha123", stop_event=None)
    assert recorder.sent == []


@pytest.mark.parametrize("kind", ["stub", "real"])
def test_nosubmit_client_blocks_raw_http_submit_url(stub_wqb_root: Path, kind: str) -> None:
    client, recorder = _hardened_client(kind, stub_wqb_root)
    session = client.session
    urls = [
        f"{BASE}/alphas/alpha123/submit",
        f"{BASE}/alphas/xyz/submit",
        f"{BASE}/ALPHAS/xyz/SUBMIT",
        f"{BASE}/alphas/xyz/submit/",
        f"{BASE}/alphas/xyz/submit?force=1#frag",
        f"{BASE}/alphas/xyz/%73ubmit",
        f"{BASE}/alphas/xyz%2Fsubmit",
        f"{BASE}/alphas/xyz/%2573ubmit",
        f"{BASE}/alphas/xyz/check/../submit",
        f"{BASE}//alphas//xyz//submit",
        "/alphas/xyz/submit",
    ]
    for url in urls:
        for verb in ("post", "get", "put", "patch", "delete", "head", "options"):
            with pytest.raises(SubmitForbiddenError):
                getattr(session, verb)(url)
        with pytest.raises(SubmitForbiddenError):
            session.request("POST", url)
    for url in urls[:-1]:
        prepared = requests.Request("POST", url).prepare()
        with pytest.raises(SubmitForbiddenError):
            session.send(prepared)
        with pytest.raises(SubmitForbiddenError):
            requests.Session.send(session, prepared)  # unbound bypass hits the adapter guard
    with pytest.raises(SubmitForbiddenError):
        client.get_json("/alphas/xyz/submit")
    with pytest.raises(SubmitForbiddenError):
        client.get_json("/alphas/xyz/%73ubmit")
    raw_adapter = RecordingAdapter()
    session.adapters["https://"] = raw_adapter  # bypasses mount(): get_adapter still guards
    with pytest.raises(SubmitForbiddenError):
        requests.Session.send(session, requests.Request("POST", urls[0]).prepare())
    assert recorder.sent == []
    assert raw_adapter.sent == []


@pytest.mark.parametrize("kind", ["stub", "real"])
def test_safe_requests_still_reach_transport(stub_wqb_root: Path, kind: str) -> None:
    client, recorder = _hardened_client(kind, stub_wqb_root)
    assert client.get_json("/alphas/xyz") == {"ok": True}
    assert client.session.get(f"{BASE}/alphas/xyz/check").json() == {"ok": True}
    assert client.session.get(f"{BASE}/alphas/xyz/correlations/self").ok
    assert recorder.sent == [
        f"{BASE}/alphas/xyz",
        f"{BASE}/alphas/xyz/check",
        f"{BASE}/alphas/xyz/correlations/self",
    ]


@pytest.mark.parametrize("kind", ["stub", "real"])
def test_rebound_session_is_rehooked(stub_wqb_root: Path, kind: str) -> None:
    client, _ = _hardened_client(kind, stub_wqb_root)
    raw = requests.Session()
    recorder = RecordingAdapter()
    raw.mount("https://", recorder)
    client.session = raw
    with pytest.raises(SubmitForbiddenError):
        client.session.post(f"{BASE}/alphas/xyz/submit")
    with pytest.raises(SubmitForbiddenError):
        raw.post(f"{BASE}/alphas/xyz/submit")
    object.__setattr__(client, "session", requests.Session())
    late = RecordingAdapter()
    client.session.mount("https://", late)
    with pytest.raises(SubmitForbiddenError):
        client.session.post(f"{BASE}/alphas/xyz/submit")
    client.__dict__["session"] = requests.Session()
    with pytest.raises(SubmitForbiddenError):
        client.session.post(f"{BASE}/alphas/xyz/submit")
    assert recorder.sent == []
    assert late.sent == []


def test_nosubmit_client_never_persists_into_genomic_wqb(stub_wqb_root: Path) -> None:
    cls = make_nosubmit_client_class(load_pure_module("wqb_api", wqb_root=stub_wqb_root))
    client = cls("researcher@example.invalid", "pw")
    assert client.session_file is False
    with pytest.raises(PolicyViolationError):
        cls("a@example.invalid", "pw", session_file=str(stub_wqb_root / "data" / "s.pkl"))
    with pytest.raises(TypeError):
        make_nosubmit_client_class(ModuleType("not_wqb_api"))


def test_submit_url_pattern_and_normalisation() -> None:
    assert SUBMIT_URL_PATTERN.search("/alphas/xyz/submit")
    assert SUBMIT_URL_PATTERN.search("/ALPHAS/a/b/Submit")
    for url in (
        f"{BASE}/alphas/xyz/submit",
        f"{BASE}/alphas/xyz/%73ubmit",
        f"{BASE}/alphas/xyz%2fsubmit",
        f"{BASE}/alphas/xyz/%252Fsubmit",
        "alphas/xyz/submit",
        b"/alphas/xyz/submit",
        f"{BASE}/alphas/xyz/\tsubmit",
        f"{BASE}\\alphas\\xyz\\submit",
    ):
        assert is_submit_url(url), url
    for url in (
        f"{BASE}/alphas/xyz",
        f"{BASE}/alphas/xyz/check",
        f"{BASE}/simulations",
        f"{BASE}/users/self/activities/submissions",
        f"{BASE}/alphas/xyz/correlations/prod",
    ):
        assert not is_submit_url(url), url


# --------------------------------------------------------------------------- facade


def test_safe_facade_blocks_submit_and_forwards_safe_calls_only(stub_wqb_root: Path) -> None:
    client, recorder = _hardened_client("stub", stub_wqb_root)
    facade = SafeWqbSessionFacade(client, "wq_rc_main", "research_consultant")
    assert facade.account_alias == "wq_rc_main"
    assert facade.account_role == "research_consultant"
    with pytest.raises(SubmitForbiddenError):
        facade.submit_alpha("alpha123")
    with pytest.raises(SubmitForbiddenError):
        facade.get_json("/alphas/xyz/submit")
    with pytest.raises(SubmitForbiddenError):
        facade.get_json(f"{BASE}/alphas/xyz/%73ubmit")
    assert recorder.sent == []
    for name in SAFE_METHODS:
        if name == "get_json":
            continue
        assert getattr(facade, name)(1, key="v") == (name, (1,), {"key": "v"})
    assert facade.get_json("/alphas/xyz") == {"ok": True}
    assert recorder.sent == [f"{BASE}/alphas/xyz"]
    client.session = BrainSession(login=False)
    with pytest.raises(SubmitForbiddenError):  # a poll address comes from a response
        facade.poll_once(f"{BASE}/alphas/xyz/submit")
    for hidden in ("session", "set_alpha_description", "harvest_post_submission", "email"):
        with pytest.raises(AttributeError):
            getattr(facade, hidden)
    with pytest.raises(AttributeError):
        facade.extra = 1  # type: ignore[attr-defined]


def test_safe_facade_rejects_unhardened_clients_and_unknown_roles(stub_wqb_root: Path) -> None:
    raw_module = load_pure_module("wqb_api", wqb_root=stub_wqb_root)
    raw_client = raw_module.WqbApiClient("a@example.invalid", "pw")
    with pytest.raises(TypeError):
        SafeWqbSessionFacade(raw_client, "wq_rc_main", "research_consultant")

    class Spoofed(raw_module.WqbApiClient):  # type: ignore[misc,name-defined]
        _W0_NOSUBMIT_HARDENED = True

    spoofed = Spoofed("a@example.invalid", "pw")
    with pytest.raises(TypeError):
        SafeWqbSessionFacade(spoofed, "wq_rc_main", "research_consultant")
    spoofed_type = type("Spoofed2", (), {"_W0_NOSUBMIT_HARDENED": True})
    with pytest.raises(TypeError):
        SafeWqbSessionFacade(spoofed_type(), "wq_rc_main", "research_consultant")
    client, _ = _hardened_client("stub", stub_wqb_root)
    derived = type("Derived", (type(client),), {})
    with pytest.raises(TypeError):
        SafeWqbSessionFacade(
            derived("a@example.invalid", "pw"), "wq_rc_main", "research_consultant"
        )
    with pytest.raises(ValueError):
        SafeWqbSessionFacade(client, "wq_rc_main", "admin")
    with pytest.raises(ValueError):
        SafeWqbSessionFacade(client, "", "standard")


# --------------------------------------------------------------------------- vault


def _vault(actor: ZoneId, root: Path) -> WqbCredentialVault:
    return WqbCredentialVault(actor, override_root=root)


def test_vault_denies_zone_a_caller_and_encrypts_secrets(tmp_path: Path) -> None:
    zones = tmp_path / "zones"
    with pytest.raises(ZoneAccessDeniedError):
        _vault(ZoneId.ZONE_A, zones)
    with pytest.raises(ZoneAccessDeniedError):
        _vault(ZoneId.ZONE_B, zones)
    assert not (zones / "zone_c").exists()

    vault = _vault(ZoneId.ZONE_C, zones)
    with pytest.raises(VaultKeyMissingError):
        vault.store_credentials("wq_rc_main", "rc@example.invalid", "s3cr3t-pässword")
    key_path = vault.init_key()
    assert key_path == vault.init_key()  # idempotent, never overwrites
    stored = vault.store_credentials("wq_rc_main", "rc@example.invalid", "s3cr3t-pässword")
    assert stored.parent == vault.vault_dir
    assert key_path.parent == vault.vault_dir
    raw = stored.read_bytes()
    assert b"s3cr3t" not in raw
    assert "s3cr3t-pässword".encode() not in raw
    assert b"rc@example.invalid" not in raw
    creds = vault.load_credentials("wq_rc_main")
    assert (creds.alias, creds.email, creds.password) == (
        "wq_rc_main",
        "rc@example.invalid",
        "s3cr3t-pässword",
    )
    assert "s3cr3t" not in repr(creds)
    assert _vault(ZoneId.ZONE_C, zones).load_credentials("wq_rc_main") == creds


def test_vault_fails_closed_on_corruption_and_missing_key(tmp_path: Path) -> None:
    zones = tmp_path / "zones"
    vault = _vault(ZoneId.ZONE_C, zones)
    vault.init_key()
    path = vault.store_credentials("wq_std_worker_1", "std@example.invalid", "pw")
    with pytest.raises(VaultCredentialMissingError):
        vault.load_credentials("missing_alias")
    path.write_bytes(b"not-a-fernet-token")
    with pytest.raises(VaultCorruptedError):
        vault.load_credentials("wq_std_worker_1")
    vault.store_credentials("wq_std_worker_1", "std@example.invalid", "pw")
    vault.key_path.write_bytes(b"garbage-key")
    with pytest.raises(VaultCorruptedError):
        vault.load_credentials("wq_std_worker_1")
    vault.key_path.unlink()
    with pytest.raises(VaultKeyMissingError):
        vault.load_credentials("wq_std_worker_1")
    for alias in ("../escape", "a/b", "", ".hidden", "x" * 80):
        with pytest.raises(ValueError):
            vault.store_credentials(alias, "e@example.invalid", "pw")


def test_vault_temp_names_are_unique_per_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MINOR-2: a same-process temp file (e.g. another thread mid-write) never collides."""
    import os

    vault = _vault(ZoneId.ZONE_C, tmp_path / "zones")
    vault.init_key()
    target = vault.credential_path("wq_rc_main")
    legacy_tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    legacy_tmp.write_bytes(b"in-flight write of another thread")
    seen: list[str] = []
    real_replace = os.replace

    def spy(src: Any, dst: Any) -> None:
        seen.append(Path(src).name)
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    for _ in range(3):
        vault.store_credentials("wq_rc_main", "rc@example.invalid", "pw")
    monkeypatch.undo()
    assert len(seen) == 3
    assert len(set(seen)) == 3, seen
    assert legacy_tmp.name not in seen
    assert legacy_tmp.read_bytes() == b"in-flight write of another thread"
    assert vault.load_credentials("wq_rc_main").password == "pw"


def test_vault_refuses_paths_inside_a_git_repository() -> None:
    probe = REPO_ROOT / ".t1a01_vault_probe_never_created"
    with pytest.raises(PolicyViolationError):
        WqbCredentialVault(ZoneId.ZONE_C, override_root=probe)
    assert not probe.exists()


# --------------------------------------------------------------------------- static audit


def _audit_fixture(root: Path, files: Mapping[str, str]) -> list[str]:
    for rel, text in files.items():
        _write(root / rel, text)
    return audit_wqb_no_submit_static(root)


def test_static_audit_flags_violations(tmp_path: Path) -> None:
    hits = _audit_fixture(
        tmp_path / "bad",
        {
            "a.py": "from server import submit_push\nimport app\n",
            "b.py": "import importlib\nimportlib.import_module('genomic_wqb_ext.server.worker')\n",
            "c.py": "def go(client):\n    return client.submit_alpha('x')\n",
            "d.py": "URL = 'https://api.worldquantbrain.com/alphas/abc/submit'\n",
            "e.py": "def f(i):\n    return f'/alphas/{i}/submit'\n",
            "f.py": "def submit_alpha(x):\n    return x\n",
            "g.py": "NAME = 'submit' + '_alpha'\n",
            "h.py": "from genomic_wqb_ext.server.wqb_api import submit_alpha\n",
            "adapters/genomic_wqb/nosubmit_client.py": (
                "class C:\n    def submit_alpha(self):\n        return self.session.post('x')\n"
            ),
            "i.py": "P = '/alphas/' + 'abc' + '/%73ubmit'\n",
            "j.py": "def broken(:\n",
        },
    )
    for name in ("a.py", "b.py", "c.py", "d.py", "e.py", "f.py", "g.py", "h.py", "i.py", "j.py"):
        assert any(h.startswith(f"{name}:") for h in hits), (name, hits)
    assert any(h.startswith("adapters/genomic_wqb/nosubmit_client.py:") for h in hits), hits
    assert any("import app" in h or "app" in h for h in hits if h.startswith("a.py:"))


def test_static_audit_allows_blocking_stub_only_in_nosubmit_client(tmp_path: Path) -> None:
    stub = (
        "from core.exceptions import SubmitForbiddenError\n\n"
        "class C:\n"
        "    def submit_alpha(self, *args, **kwargs):\n"
        '        """submit_alpha is permanently disabled."""\n'
        "        raise SubmitForbiddenError('submit_alpha is forbidden')\n"
    )
    assert _audit_fixture(tmp_path / "ok", {"adapters/genomic_wqb/nosubmit_client.py": stub}) == []
    assert _audit_fixture(tmp_path / "elsewhere", {"adapters/other.py": stub}) != []


_FSTRING_BYPASSES: dict[str, str] = {
    "fstring_call": "def f(client):\n    return f\"{client.submit_alpha('abc')}\"\n",
    "fstring_import": "def f():\n    return f\"{__import__('submit_push')}\"\n",
    "concat_fstring_call": "def f(client):\n    return 'x' + f\"{client.submit_alpha('abc')}\"\n",
    "fstring_format_spec": "def f(c, v):\n    return f\"{v:{c.submit_alpha('abc')}}\"\n",
    "concat_nested_fstring": (
        "def f(i):\n    return 'a' + ('b' + f\"{importlib.import_module('submit_push')}\")\n"
    ),
}


@pytest.mark.parametrize("name", sorted(_FSTRING_BYPASSES))
def test_static_audit_descends_into_fstring_expressions(tmp_path: Path, name: str) -> None:
    """MAJOR-1: expressions inside ``{...}`` are audited, also when ``+``-folded."""
    hits = _audit_fixture(tmp_path / name, {"mod.py": _FSTRING_BYPASSES[name]})
    assert hits, name
    assert all(h.startswith("mod.py:") for h in hits), hits


def test_static_audit_fstring_hits_are_not_duplicated(tmp_path: Path) -> None:
    hits = _audit_fixture(
        tmp_path / "dup",
        {"mod.py": "def f(i):\n    return '/alphas/' + f'{i}' + '/submit'\n"},
    )
    assert hits == ["mod.py:2: alpha submission URL literal"], hits


def test_static_audit_rejects_fstring_blocking_stub_with_expressions(tmp_path: Path) -> None:
    """MAJOR-1: a fake blocking stub may not hide calls inside its f-string message."""
    sneaky = (
        "from core.exceptions import SubmitForbiddenError\n\n"
        "class C:\n"
        "    def submit_alpha(self, alpha_id):\n"
        '        raise SubmitForbiddenError(f"{self.session.post('
        "'https://api.worldquantbrain.com/alphas/abc/submit')}\")\n"
    )
    hits = _audit_fixture(tmp_path / "s", {"adapters/genomic_wqb/nosubmit_client.py": sneaky})
    assert any("outside a blocking stub" in h for h in hits), hits
    assert any("submission URL" in h for h in hits), hits
    harmless_fstring = (
        "from core.exceptions import SubmitForbiddenError\n\n"
        "class C:\n"
        "    def submit_alpha(self, alpha_id):\n"
        '        raise SubmitForbiddenError(f"forbidden {alpha_id!r}")\n'
    )
    hits = _audit_fixture(
        tmp_path / "h", {"adapters/genomic_wqb/nosubmit_client.py": harmless_fstring}
    )
    assert any("outside a blocking stub" in h for h in hits), hits


_IMPORT_BYPASSES: dict[str, str] = {
    "kw_import_module": (
        "import importlib\nimportlib.import_module(name='genomic_wqb_ext.server.submit_push')\n"
    ),
    "kw_dunder_import": "__import__(name='submit_push')\n",
    "relative_import_module": (
        "import importlib\n"
        "importlib.import_module('.submit_push', package='genomic_wqb_ext.server')\n"
    ),
    "relative_import_module_positional_pkg": (
        "import importlib\nimportlib.import_module('..server.worker', 'genomic_wqb_ext.x')\n"
    ),
    "relative_import_module_kw_name": (
        "import importlib\n"
        "importlib.import_module(package='genomic_wqb_ext.server', name='.superalpha')\n"
    ),
    "from_dot_import": "from . import submit_push\n",
    "from_dot_module_import": "from .submit_push import push\n",
    "from_dotdot_nested": "from ..pkg.worker import run\n",
    "dunder_import_fromlist": "__import__('genomic_wqb_ext.server', fromlist=['submit_push'])\n",
    "dunder_import_relative_level": "__import__('app', globals(), None, [], 1)\n",
}


@pytest.mark.parametrize("name", sorted(_IMPORT_BYPASSES))
def test_static_audit_flags_keyword_and_relative_forbidden_imports(
    tmp_path: Path, name: str
) -> None:
    """MAJOR-2: keyword ``name=``/``package=`` and relative forms are all flagged."""
    hits = _audit_fixture(tmp_path / name, {"pkg/mod.py": _IMPORT_BYPASSES[name]})
    assert any("forbidden GenomicWQB import" in h for h in hits), (name, hits)


def test_static_audit_allows_harmless_relative_imports(tmp_path: Path) -> None:
    ok = (
        "import importlib\n"
        "from . import helpers\n"
        "from .models import Thing\n"
        "from ..core.application import run\n"
        "importlib.import_module('.helpers', package='pkg')\n"
        "importlib.import_module(name='json')\n"
    )
    assert _audit_fixture(tmp_path / "ok", {"pkg/mod.py": ok}) == []


def test_static_audit_passes_on_production_codebase() -> None:
    runtime_dirs = (
        "core",
        "research",
        "evaluation",
        "adapters",
        "silos",
        "registry",
        "collaboration",
    )
    for directory in runtime_dirs:
        root = REPO_ROOT / directory
        if root.is_dir():
            assert audit_wqb_no_submit_static(root) == [], directory


# --------------------------------------------------------------------------- policy


def test_wq_accounts_policy_schema_has_no_secrets() -> None:
    text = POLICY_PATH.read_text(encoding="utf-8")
    raw = yaml.safe_load(text)
    assert raw["schema_version"] == "1.0"
    assert raw["pinned_commit"] == "2f57dd2"
    assert Path(raw["genomic_wqb_root"]) == REAL_WQB_ROOT
    accounts = {a["alias"]: a for a in raw["accounts"]}
    assert set(accounts) == {"wq_rc_main", "wq_std_worker_1"}
    rc, std = accounts["wq_rc_main"], accounts["wq_std_worker_1"]
    assert (rc["role"], rc["tier1_sim_enabled"], rc["tier2_check_enabled"]) == (
        "research_consultant",
        True,
        True,
    )
    assert (std["role"], std["tier1_sim_enabled"], std["tier2_check_enabled"]) == (
        "standard",
        True,
        False,
    )
    assert rc["regions"] == ["USA", "GLB"]
    assert std["regions"] == ["USA"]
    assert (rc["daily_sim_quota"], std["daily_sim_quota"]) == (400, 200)

    def keys(node: object) -> Iterator[str]:
        if isinstance(node, dict):
            for key, value in node.items():
                yield str(key).lower()
                yield from keys(value)
        elif isinstance(node, list):
            for item in node:
                yield from keys(item)

    banned = ("password", "cookie", "token", "secret", "api_key", "credential")
    assert not [k for k in keys(raw) if any(b in k for b in banned)]
    assert "@" not in text


def test_allowlists_match_spec() -> None:
    assert "wqb_api" in PURE_ALLOWED_MODULES
    assert len(PURE_ALLOWED_MODULES) == 26
    assert FORBIDDEN_MODULES == {
        "app",
        "worker",
        "submit_push",
        "superalpha",
        "wqb_backend",
        "post_submission",
        "check_sweep",
    }
    assert not PURE_ALLOWED_MODULES & FORBIDDEN_MODULES
