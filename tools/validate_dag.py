"""Static validation of ``plans/TASK_DAG.yaml`` (02_DEV_LOOP_ENGINEERING §4)."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_GLOB_CHARS = "*?["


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


def _normalize(path: str) -> str:
    p = path.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    # A glob owns everything below its non-glob directory prefix.
    for i, ch in enumerate(p):
        if ch in _GLOB_CHARS:
            p = p[:i].rsplit("/", 1)[0] if "/" in p[:i] else ""
            break
    return p.rstrip("/")


def paths_overlap(path_a: str, path_b: str) -> bool:
    """True when the paths are equal or one is a directory prefix of the other."""
    a, b = _normalize(path_a), _normalize(path_b)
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
    registered: set[str] = set()
    for tid, spec in tasks.items():
        spec_file = spec.get("spec_file")
        if not spec_file:
            errors.append(f"{tid}: missing spec_file")
            continue
        registered.add(str(spec_file).replace("\\", "/"))
        if not (repo_root / spec_file).is_file():
            errors.append(f"{tid}: spec_file not found: {spec_file}")
        for dep in spec.get("depends_on") or []:
            if dep not in tasks:
                errors.append(f"{tid}: depends_on unknown task {dep}")
    tasks_dir = repo_root / "plans" / "tasks"
    if tasks_dir.is_dir():
        for md in sorted(tasks_dir.glob("T*.md")):
            rel = md.relative_to(repo_root).as_posix()
            if rel not in registered:
                errors.append(f"unregistered task spec: {rel}")

    # 2. cycles.
    cyclic = _find_cycles(tasks)
    if cyclic:
        errors.append(f"cycle detected among tasks: {', '.join(cyclic)}")

    # 3. parallel tasks must own disjoint paths.
    anc = _ancestors_map(tasks)
    ids = sorted(tasks)
    for i, a in enumerate(ids):
        for b in ids[i + 1 :]:
            if is_ancestor(anc, a, b) or is_ancestor(anc, b, a):
                continue
            for pa in tasks[a].get("owned_paths") or []:
                for pb in tasks[b].get("owned_paths") or []:
                    if paths_overlap(pa, pb):
                        errors.append(
                            f"owned_paths overlap between parallel {a} and {b}: {pa} / {pb}"
                        )

    # 4. reviewers come from a different family than the implementer.
    for tid, spec in tasks.items():
        fam = (spec.get("primary_agent") or {}).get("family")
        cands = spec.get("reviewer_candidates") or []
        if not cands:
            errors.append(f"{tid}: no reviewer_candidates")
        for cand in cands:
            if cand.get("family") == fam:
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
