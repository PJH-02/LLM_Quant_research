"""Cross-family review attestation (02_DEV_LOOP_ENGINEERING §3)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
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
        raise RuntimeError(f"git {' '.join(args)} failed: {msg}")
    return proc


def git_text(repo_root: Path, *args: str, check: bool = True) -> str:
    return git_bytes(repo_root, *args, check=check).stdout.decode("utf-8", errors="replace")


def resolve_base(repo_root: Path, base_ref: str) -> str:
    """Merge-base of ``base_ref`` and HEAD; falls back to ``base_ref`` then the empty tree."""
    if git_bytes(repo_root, "rev-parse", "--verify", "--quiet", base_ref, check=False).returncode:
        return EMPTY_TREE_SHA
    mb = git_bytes(repo_root, "merge-base", base_ref, "HEAD", check=False)
    if mb.returncode == 0 and mb.stdout.strip():
        return mb.stdout.decode("utf-8").strip()
    return base_ref


def _excluded(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path.startswith(p) for p in prefixes)


def compute_worktree_diff_sha256(
    repo_root: Path,
    base_ref: str = "main",
    exclude_prefixes: tuple[str, ...] = ("reviews/",),
) -> str:
    """SHA-256 over committed diff, uncommitted tracked diff and untracked file contents."""
    base = resolve_base(repo_root, base_ref)
    specs = [f":(exclude){p.rstrip('/')}" for p in exclude_prefixes]
    h = hashlib.sha256()
    committed = git_bytes(repo_root, "diff", "--binary", f"{base}..HEAD", "--", ".", *specs)
    h.update(b"COMMITTED\0" + committed.stdout)
    pending = git_bytes(repo_root, "diff", "--binary", "HEAD", "--", ".", *specs)
    h.update(b"PENDING\0" + pending.stdout)
    listing = git_bytes(repo_root, "ls-files", "-z", "--others", "--exclude-standard")
    names = sorted(n for n in listing.stdout.decode("utf-8").split("\0") if n)
    for name in names:
        if _excluded(name, exclude_prefixes):
            continue
        h.update(b"UNTRACKED\0" + name.encode("utf-8") + b"\0")
        h.update((repo_root / name).read_bytes())
    return h.hexdigest()


def parse_review_frontmatter(review_path: Path) -> dict[str, Any]:
    text = review_path.read_text(encoding="utf-8").lstrip("\ufeff")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"{review_path}: missing YAML frontmatter")
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            data = yaml.safe_load("\n".join(lines[1:i]))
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
    except (OSError, json.JSONDecodeError) as exc:
        return False, [f"cannot read attestation: {exc}"]
    if data.get("task_id") != task_id:
        errors.append(f"task_id mismatch: {data.get('task_id')!r} != {task_id!r}")
    impl, rev = str(data.get("implementer_family")), str(data.get("reviewer_family"))
    try:
        _check_families(impl, rev)
    except ValueError as exc:
        errors.append(str(exc))
    if data.get("verdict") != "PASS" or data.get("blocker_count") != 0:
        errors.append("attestation verdict is not PASS with blocker_count == 0")
    if isinstance(data.get("blocker_count"), bool):
        errors.append("attestation blocker_count must be an integer")

    review_file = repo_root / "reviews" / f"{task_id}_review.md"
    if review_file.is_file():
        try:
            fm = parse_review_frontmatter(review_file)
            validate_review_frontmatter(fm, task_id, impl, rev)
            for key in ("reviewer_agent", "reviewer_model"):
                if str(fm.get(key, "")) != str(data.get(key)):
                    errors.append(f"{key} differs between review and attestation")
        except ValueError as exc:
            errors.append(f"review file invalid: {exc}")

    try:
        tasks = yaml.safe_load(dag_path.read_text(encoding="utf-8"))["tasks"]
        spec = tasks[task_id]
        dag_family = spec["primary_agent"]["family"]
        if impl != dag_family:
            errors.append(f"implementer_family {impl} != DAG primary family {dag_family}")
        allowed = {c["family"] for c in spec.get("reviewer_candidates", [])}
        if rev not in allowed:
            errors.append(f"reviewer_family {rev} not in DAG reviewer_candidates {sorted(allowed)}")
    except (OSError, KeyError, TypeError, yaml.YAMLError) as exc:
        errors.append(f"cannot cross-check DAG for {task_id}: {exc!r}")

    if not review_file.is_file():
        errors.append(f"review file missing: {review_file}")
    elif _sha256_file(review_file) != data.get("review_sha256"):
        errors.append("review_sha256 mismatch (review edited after attestation)")

    current = compute_worktree_diff_sha256(repo_root, base_ref)
    if current != data.get("diff_sha256"):
        errors.append("diff_sha256 mismatch: code changed after review; re-review required")

    attested_head = str(data.get("git_head_sha", ""))
    anc = git_bytes(repo_root, "merge-base", "--is-ancestor", attested_head, "HEAD", check=False)
    if anc.returncode != 0:
        errors.append("attested git_head_sha is not an ancestor of HEAD")
    return not errors, errors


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
