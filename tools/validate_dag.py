"""Static validation of ``plans/TASK_DAG.yaml`` (02_DEV_LOOP_ENGINEERING §4)."""

from __future__ import annotations

import argparse
import posixpath
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tools.review_attest import VALID_FAMILIES

_GLOB_CHARS = "*?["
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True)
class DagValidationResult:
    ok: bool
    task_count: int
    errors: list[str]


def load_dag(dag_path: Path) -> dict[str, Any]:
    with dag_path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), dict):
        raise TypeError(f"{dag_path}: missing top-level 'tasks' mapping")
    return data


def _ancestors_map(tasks: dict[str, Any]) -> dict[str, set[str]]:
    """Transitive ``depends_on`` closure. Cycle-safe (visited set)."""
    result: dict[str, set[str]] = {}
    for tid, spec in tasks.items():
        seen: set[str] = set()
        stack = list(spec.get("depends_on") or [])
        while stack:
            dep = stack.pop()
            if dep in seen or dep not in tasks:
                continue
            seen.add(dep)
            stack.extend(tasks[dep].get("depends_on") or [])
        result[tid] = seen
    return result


def is_ancestor(ancestors_map: dict[str, set[str]], a: str, b: str) -> bool:
    """True when ``a`` is a (transitive) dependency of ``b``."""
    return a in ancestors_map.get(b, set())


def normalize_repo_path(path: str) -> str:
    """Canonical repo-relative form: POSIX separators, no ``.``/``..``, lower-cased.

    Lower-casing mirrors the case-insensitive Windows host. Absolute paths and paths
    escaping the repository raise ``ValueError``. Filename whitespace is significant.
    """
    p = path.replace("\\", "/")
    if p.startswith("/") or any(_DRIVE_RE.match(part) for part in p.split("/")):
        raise ValueError(f"absolute path not allowed: {path!r}")
    norm = posixpath.normpath(p) if p else "."
    if norm == ".." or norm.startswith("../"):
        raise ValueError(f"path escapes repository root: {path!r}")
    return "" if norm == "." else norm.lower()


def paths_overlap(path_a: str, path_b: str) -> bool:
    """True when the normalized paths are equal or one is a directory prefix of the other."""

    def glob_prefix(path: str) -> str:
        norm = normalize_repo_path(path)
        for i, ch in enumerate(norm):
            if ch in _GLOB_CHARS:
                return norm[:i].rpartition("/")[0]
        return norm

    a, b = glob_prefix(path_a), glob_prefix(path_b)
    if a == "" or b == "":
        return True  # the repo root (or a root-level glob) overlaps everything
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def _find_cycles(tasks: dict[str, Any]) -> list[str]:
    """Kahn topological sort; returns the tasks left over when a cycle exists."""
    indeg = {t: 0 for t in tasks}
    children: dict[str, list[str]] = {t: [] for t in tasks}
    for tid, spec in tasks.items():
        for dep in spec.get("depends_on") or []:
            if dep in tasks:
                indeg[tid] += 1
                children[dep].append(tid)
    queue = [t for t, d in indeg.items() if d == 0]
    while queue:
        node = queue.pop()
        for child in children[node]:
            indeg[child] -= 1
            if indeg[child] == 0:
                queue.append(child)
    return sorted(t for t, d in indeg.items() if d > 0)


def validate_dag(dag_path: Path, repo_root: Path) -> DagValidationResult:
    errors: list[str] = []
    try:
        dag = load_dag(dag_path)
    except (OSError, TypeError, yaml.YAMLError) as exc:
        return DagValidationResult(False, 0, [f"cannot load DAG: {exc}"])
    tasks: dict[str, Any] = dag["tasks"]

    # 1. spec files exist, and every plans/tasks/T*.md is registered.
    spec_owner: dict[str, str] = {}
    for tid, spec in tasks.items():
        spec_file = spec.get("spec_file")
        if not isinstance(spec_file, str) or not spec_file:
            errors.append(f"{tid}: missing spec_file")
            continue
        try:
            key = normalize_repo_path(spec_file)
            location = repo_root / posixpath.normpath(spec_file.replace("\\", "/"))
            if not location.resolve().is_relative_to(repo_root.resolve()):
                raise ValueError(f"path escapes repository root: {spec_file!r}")
        except (OSError, RuntimeError, ValueError) as exc:
            errors.append(f"{tid}: invalid spec_file: {exc}")
            continue
        if key in spec_owner:
            errors.append(f"{tid}: spec_file {spec_file} already used by {spec_owner[key]}")
        else:
            spec_owner[key] = tid
        if not location.is_file():
            errors.append(f"{tid}: spec_file not found: {spec_file}")
        for dep in spec.get("depends_on") or []:
            if dep not in tasks:
                errors.append(f"{tid}: depends_on unknown task {dep}")
    tasks_dir = repo_root / "plans" / "tasks"
    if tasks_dir.is_dir():
        for md in sorted(tasks_dir.glob("T*.md")):
            rel = md.relative_to(repo_root).as_posix()
            if normalize_repo_path(rel) not in spec_owner:
                errors.append(f"unregistered task spec: {rel}")

    # 2. cycles.
    cyclic = _find_cycles(tasks)
    if cyclic:
        errors.append(f"cycle detected among tasks: {', '.join(cyclic)}")

    # 3. parallel tasks must own disjoint paths (normalized, repo-confined).
    anc = _ancestors_map(tasks)
    owned: dict[str, list[str]] = {}
    for tid, spec in tasks.items():
        owned[tid] = []
        for raw in spec.get("owned_paths") or []:
            try:
                normalize_repo_path(str(raw))
            except ValueError as exc:
                errors.append(f"{tid}: invalid owned_path: {exc}")
            else:
                owned[tid].append(str(raw))
    ids = sorted(tasks)
    for i, a in enumerate(ids):
        for b in ids[i + 1 :]:
            if is_ancestor(anc, a, b) or is_ancestor(anc, b, a):
                continue
            for pa in owned[a]:
                for pb in owned[b]:
                    if paths_overlap(pa, pb):
                        errors.append(
                            f"owned_paths overlap between parallel {a} and {b}: {pa} / {pb}"
                        )

    # 4. families are valid, and reviewers differ from the implementer.
    for tid, spec in tasks.items():
        fam = (spec.get("primary_agent") or {}).get("family")
        if fam not in VALID_FAMILIES:
            errors.append(f"{tid}: invalid primary_agent.family {fam!r}")
        fallback = spec.get("fallback_agent")
        if fallback is not None and fallback.get("family") not in VALID_FAMILIES:
            errors.append(f"{tid}: invalid fallback_agent.family {fallback.get('family')!r}")
        cands = spec.get("reviewer_candidates") or []
        if not cands:
            errors.append(f"{tid}: no reviewer_candidates")
        for cand in cands:
            cfam = cand.get("family")
            if cfam not in VALID_FAMILIES:
                errors.append(f"{tid}: reviewer {cand.get('agent')} has invalid family {cfam!r}")
            elif cfam == fam:
                errors.append(f"{tid}: reviewer candidate {cand.get('agent')} shares family {fam}")

    return DagValidationResult(not errors, len(tasks), errors)


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Validate plans/TASK_DAG.yaml")
    parser.add_argument("--dag", type=Path, default=root / "plans" / "TASK_DAG.yaml")
    parser.add_argument("--repo-root", type=Path, default=root)
    args = parser.parse_args(argv)
    result = validate_dag(args.dag, args.repo_root)
    if result.ok:
        print(f"OK ({result.task_count} tasks)")
        return 0
    for err in result.errors:
        print(f"ERROR: {err}", file=sys.stderr)
    print(f"FAILED ({len(result.errors)} errors)", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
