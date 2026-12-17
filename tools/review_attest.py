"""Cross-family review attestation (02_DEV_LOOP_ENGINEERING §3)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

VALID_FAMILIES: frozenset[str] = frozenset({"google", "anthropic", "openai"})
EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


@dataclass(frozen=True)
class AttestationPayload:
    task_id: str
    implementer_family: str
    reviewer_family: str
    reviewer_agent: str
    reviewer_model: str
    verdict: str
    blocker_count: int
    git_head_sha: str
    diff_sha256: str
    review_sha256: str
    created_at_utc: str


def git_bytes(
    repo_root: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[bytes]:
    """Run git with UTF-8 forced and paths left unquoted (non-ASCII safe)."""
    env = {**os.environ, "PYTHONUTF8": "1", "LC_ALL": "C.UTF-8"}
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=repo_root,
        env=env,
        capture_output=True,
        check=False,
    )
    if check and proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args)} failed (exit {proc.returncode}): {msg}")
    return proc


def git_text(repo_root: Path, *args: str, check: bool = True) -> str:
    return git_bytes(repo_root, *args, check=check).stdout.decode("utf-8", errors="replace")


def resolve_base(repo_root: Path, base_ref: str, head: str = "HEAD") -> str:
    """Resolve the merge base for the given commit, with an empty tree for a missing base."""
    if git_bytes(repo_root, "rev-parse", "--verify", "--quiet", base_ref, check=False).returncode:
        return EMPTY_TREE_SHA
    mb = git_bytes(repo_root, "merge-base", base_ref, head, check=False)
    if mb.returncode == 0 and mb.stdout.strip():
        return mb.stdout.decode("utf-8").strip()
    return base_ref


def _pathspecs(prefixes: tuple[str, ...]) -> list[str]:
    return [".", *(f":(exclude,literal){p.rstrip('/')}" for p in prefixes)]


def _diff(repo_root: Path, *args: str, paths: list[str]) -> bytes:
    return git_bytes(
        repo_root,
        "diff",
        "--binary",
        "--no-ext-diff",
        "--no-textconv",
        "--ignore-submodules=none",
        *args,
        "--",
        *paths,
    ).stdout


def _diff_sha256(
    committed: bytes,
    staged: bytes = b"",
    unstaged: bytes = b"",
    untracked: Iterable[tuple[bytes, bytes]] | None = None,
) -> str:
    # Preserve existing attestations of clean trees.
    if not (staged or unstaged or untracked):
        return hashlib.sha256(b"COMMITTED\0" + committed + b"PENDING\0").hexdigest()
    h = hashlib.sha256()
    h.update(b"DIRTY\0")
    for part in (committed, staged, unstaged):
        h.update(len(part).to_bytes(8, "big"))
        h.update(part)
    for name, content in untracked or ():
        h.update(len(name).to_bytes(8, "big"))
        h.update(name)
        h.update(len(content).to_bytes(8, "big"))
        h.update(content)
    return h.hexdigest()


def git_file_bytes(path: Path) -> bytes:
    """Read a symlink as Git sees it, without following its target."""
    if path.is_symlink():
        return os.readlink(path).encode("utf-8")
    if not path.is_file():
        raise OSError(f"expected a regular file or symlink: {path}")
    return path.read_bytes()


def compute_worktree_diff_sha256(
    repo_root: Path,
    base_ref: str = "main",
    exclude_prefixes: tuple[str, ...] = ("reviews/",),
) -> str:
    """Hash committed, staged, unstaged and untracked changes outside the exclusions."""
    base = resolve_base(repo_root, base_ref)
    paths = _pathspecs(exclude_prefixes)
    committed = _diff(repo_root, f"{base}..HEAD", paths=paths)
    staged = _diff(repo_root, "--cached", "HEAD", paths=paths)
    unstaged = _diff(repo_root, paths=paths)
    listing = git_bytes(repo_root, "ls-files", "-z", "--others", "--exclude-standard", "--", *paths)
    names = sorted(n for n in listing.stdout.split(b"\0") if n)
    untracked = (
        ((n, git_file_bytes(repo_root / n.decode("utf-8"))) for n in names) if names else None
    )
    return _diff_sha256(committed, staged, unstaged, untracked)


class _UniqueKeyLoader(yaml.SafeLoader):
    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        self.flatten_mapping(node)
        mapping: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in mapping
            except TypeError as exc:
                raise ValueError(f"unhashable YAML frontmatter key: {key!r}") from exc
            if duplicate:
                raise ValueError(f"duplicate YAML frontmatter key: {key!r}")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def parse_review_frontmatter(review_path: Path) -> dict[str, Any]:
    text = review_path.read_text(encoding="utf-8").lstrip("\ufeff")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"{review_path}: missing YAML frontmatter")
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            try:
                data = yaml.load("\n".join(lines[1:i]), Loader=_UniqueKeyLoader)
            except yaml.YAMLError as exc:
                raise ValueError(f"{review_path}: invalid YAML frontmatter: {exc}") from exc
            if not isinstance(data, dict):
                raise ValueError(f"{review_path}: frontmatter is not a mapping")
            return data
    raise ValueError(f"{review_path}: unterminated YAML frontmatter")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _check_families(implementer: str, reviewer: str) -> None:
    for fam in (implementer, reviewer):
        if fam not in VALID_FAMILIES:
            raise ValueError(f"invalid family {fam!r}; expected one of {sorted(VALID_FAMILIES)}")
    if implementer == reviewer:
        raise ValueError(
            f"implementer_family == reviewer_family ({implementer}); cross-family required"
        )


def validate_review_frontmatter(
    fm: dict[str, Any], task_id: str, implementer_family: str, reviewer_family: str
) -> None:
    """Shared by creation and verification; raises ``ValueError`` on any violation."""
    _check_families(implementer_family, reviewer_family)
    if fm.get("task_id") != task_id:
        raise ValueError(f"review task_id {fm.get('task_id')!r} != {task_id!r}")
    if fm.get("implementer_family") != implementer_family:
        raise ValueError("review implementer_family does not match attested implementer_family")
    if fm.get("reviewer_family") != reviewer_family:
        raise ValueError("review reviewer_family does not match attested reviewer_family")
    if fm.get("verdict") != "PASS":
        raise ValueError(f"review verdict is {fm.get('verdict')!r}, not PASS")
    blockers = fm.get("blocker_count")
    if not isinstance(blockers, int) or isinstance(blockers, bool) or blockers != 0:
        raise ValueError(f"blocker_count must be integer 0, got {blockers!r}")


def create_attestation(
    task_id: str,
    implementer_family: str,
    reviewer_family: str,
    review_file: Path,
    out_file: Path,
    repo_root: Path,
    base_ref: str = "main",
) -> AttestationPayload:
    fm = parse_review_frontmatter(review_file)
    validate_review_frontmatter(fm, task_id, implementer_family, reviewer_family)
    payload = AttestationPayload(
        task_id=task_id,
        implementer_family=implementer_family,
        reviewer_family=reviewer_family,
        reviewer_agent=str(fm.get("reviewer_agent", "")),
        reviewer_model=str(fm.get("reviewer_model", "")),
        verdict="PASS",
        blocker_count=0,
        git_head_sha=git_text(repo_root, "rev-parse", "HEAD").strip(),
        diff_sha256=compute_worktree_diff_sha256(repo_root, base_ref),
        review_sha256=_sha256_file(review_file),
        created_at_utc=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(
        json.dumps(asdict(payload), indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return payload


def verify_attestation(
    task_id: str,
    attest_file: Path,
    repo_root: Path,
    dag_path: Path,
    base_ref: str = "main",
) -> tuple[bool, list[str]]:
    errors: list[str] = []
    try:
        data = json.loads(attest_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, [f"cannot read attestation: {exc}"]
    if not isinstance(data, dict):
        return False, ["attestation must be a JSON mapping"]
    if data.get("task_id") != task_id:
        errors.append(f"task_id mismatch: {data.get('task_id')!r} != {task_id!r}")
    impl, rev = str(data.get("implementer_family")), str(data.get("reviewer_family"))
    try:
        _check_families(impl, rev)
    except ValueError as exc:
        errors.append(str(exc))
    if data.get("verdict") != "PASS" or data.get("blocker_count") != 0:
        errors.append("attestation verdict is not PASS with blocker_count == 0")
    if type(data.get("blocker_count")) is not int:
        errors.append("attestation blocker_count must be an integer")

    review_file = repo_root / "reviews" / f"{task_id}_review.md"
    if review_file.is_file():
        try:
            fm = parse_review_frontmatter(review_file)
            validate_review_frontmatter(fm, task_id, impl, rev)
            for key in ("reviewer_agent", "reviewer_model"):
                if str(fm.get(key, "")) != str(data.get(key)):
                    errors.append(f"{key} differs between review and attestation")
        except (OSError, ValueError) as exc:
            errors.append(f"review file invalid: {exc}")

    try:
        dag = yaml.safe_load(dag_path.read_text(encoding="utf-8"))
        spec = dag["tasks"][task_id]
        matrix = dag.get("review_matrix") or {}
        if impl in matrix and rev not in {entry["family"] for entry in matrix[impl]}:
            errors.append(f"reviewer_family {rev} not allowed by DAG review_matrix for {impl}")
        if impl == spec["primary_agent"]["family"]:
            allowed = {c["family"] for c in spec.get("reviewer_candidates", [])}
            if rev not in allowed:
                errors.append(
                    f"reviewer_family {rev} not in DAG reviewer_candidates {sorted(allowed)}"
                )
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        errors.append(f"cannot cross-check DAG for {task_id}: {exc!r}")

    if not review_file.is_file():
        errors.append(f"review file missing: {review_file}")
    elif _sha256_file(review_file) != data.get("review_sha256"):
        errors.append("review_sha256 mismatch (review edited after attestation)")

    paths = _pathspecs(("reviews/",))
    status = git_bytes(
        repo_root,
        "--no-optional-locks",
        "status",
        "--porcelain=v1",
        "-z",
        "-uall",
        "--no-renames",
        "--ignore-submodules=none",
        "--",
        *paths,
    ).stdout
    if status:
        errors.append("implementation index or worktree has staged, unstaged or untracked changes")
    current = compute_worktree_diff_sha256(repo_root, base_ref)
    if current != data.get("diff_sha256"):
        errors.append("diff_sha256 mismatch: code changed after review; re-review required")

    attested_head = str(data.get("git_head_sha", ""))
    if not _is_ancestor_commit(repo_root, attested_head):
        errors.append("attested git_head_sha must be a valid commit SHA and ancestor of HEAD")
    else:
        if _diff(repo_root, f"{attested_head}..HEAD", paths=paths):
            errors.append("HEAD differs from the attested implementation tree")
        base = resolve_base(repo_root, base_ref, attested_head)
        attested_diff = _diff(repo_root, f"{base}..{attested_head}", paths=paths)
        if _diff_sha256(attested_diff) != data.get("diff_sha256"):
            errors.append("diff_sha256 mismatch at attested git_head_sha")
    return not errors, errors


def _is_ancestor_commit(repo_root: Path, sha: str) -> bool:
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha) is None:
        return False
    if git_bytes(repo_root, "cat-file", "-t", sha, check=False).stdout.strip() != b"commit":
        return False
    return (
        git_bytes(repo_root, "merge-base", "--is-ancestor", sha, "HEAD", check=False).returncode
        == 0
    )


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parents[1]
    p = argparse.ArgumentParser(description="Create or verify a review attestation")
    p.add_argument("--task", required=True)
    p.add_argument("--implementer-family")
    p.add_argument("--reviewer-family")
    p.add_argument("--review-file", type=Path)
    p.add_argument("--base-ref", default="main")
    p.add_argument("--verify", action="store_true")
    p.add_argument("--repo-root", type=Path, default=root)
    p.add_argument("--dag", type=Path)
    args = p.parse_args(argv)
    repo: Path = args.repo_root
    out = repo / "reviews" / f"{args.task}.attest.json"
    try:
        if args.verify:
            dag = args.dag or repo / "plans" / "TASK_DAG.yaml"
            ok, errors = verify_attestation(args.task, out, repo, dag, args.base_ref)
            for e in errors:
                print(f"ERROR: {e}", file=sys.stderr)
            print("VERIFIED" if ok else "VERIFY FAILED")
            return 0 if ok else 1
        if not (args.implementer_family and args.reviewer_family and args.review_file):
            p.error("--implementer-family, --reviewer-family and --review-file are required")
        payload = create_attestation(
            args.task,
            args.implementer_family,
            args.reviewer_family,
            args.review_file,
            out,
            repo,
            args.base_ref,
        )
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"attestation written: {out} (diff_sha256={payload.diff_sha256[:12]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
