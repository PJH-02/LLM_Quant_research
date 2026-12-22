"""Validate a skill-only unified diff and access trusted local skill paths."""

from __future__ import annotations

import os
import re
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Final

from core.exceptions import PolicyViolationError
from core.prompt_compiler import (
    InvalidSkillProposalError,
    SkillApprovalError,
    _placeholders,
    normalized_sha256,
)

PATCH_GUARD_CODES: Final[frozenset[str]] = frozenset(
    {
        "P_DIFF_ENCODING",
        "P_DIFF_EMPTY",
        "P_DIFF_META",
        "P_DIFF_TARGET",
        "P_DIFF_HEADER",
        "P_DIFF_HUNK",
        "P_DIFF_MULTI_FILE",
        "P_DIFF_POLICY_EDIT",
        "P_DIFF_APPLY",
        "P_DIFF_NOOP",
        "P_DIFF_PLACEHOLDER",
        "FS_LINK",
        "FS_ALIAS",
        "FS_SUFFIX",
        "FS_PROTECTED",
        "FS_TOCTOU",
        "FS_ENCODING",
        "FS_HASH",
    }
)
GUARD_CODES: Final[frozenset[str]] = PATCH_GUARD_CODES
POLICY_LEVER_TOKENS = frozenset(
    {
        "fee",
        "fees",
        "slippage",
        "commission",
        "cost",
        "costs",
        "threshold",
        "thresholds",
        "drawdown",
        "leverage",
        "risk",
        "budget",
        "quota",
        "judge",
        "judges",
        "attest",
        "attestation",
        "release",
        "promotion",
        "promote",
        "holdout",
        "policy",
        "policies",
        "evaluation",
        "evaluator",
        "significance",
        "pvalue",
        "p_value",
        "deflated",
        "multiple_testing",
        "bonferroni",
        "fdr",
        "sharpe",
    }
)
POLICY_PATH_MARKERS = (
    "policies/",
    "evaluation/",
    "skills/roles/",
    "global_policy_digest",
    "skill_manifest",
    "trust_anchors",
    "model_adapters/",
    "registry/",
)
_TOKEN_SPLIT = re.compile(r"[^0-9a-z]+")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f]")
_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?")
_INDEX = re.compile(r"index [0-9a-fA-F]{7,64}\.\.[0-9a-fA-F]{7,64}")
_METADATA = (
    "old mode ",
    "new mode ",
    "deleted file mode ",
    "new file mode ",
    "similarity index ",
    "dissimilarity index ",
    "rename from ",
    "rename to ",
    "copy from ",
    "copy to ",
    "Binary files ",
    "index ",
)
_NO_NEWLINE = r"\ No newline at end of file"
_RESERVED = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])")
_PROTECTED = frozenset({"policies", "evaluation", "skills", "registry"})


class SkillPatchError(InvalidSkillProposalError):
    def __init__(self, *, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


class TrustedPathError(SkillApprovalError):
    def __init__(self, *, code: str, detail: str = "") -> None:
        super().__init__(code=code, detail=detail)


@dataclass(frozen=True)
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: tuple[str, ...]
    _no_newline: frozenset[int] = field(default=frozenset(), repr=False, compare=False)


@dataclass(frozen=True)
class SkillPatch:
    target: str
    hunks: tuple[Hunk, ...]
    diff_sha256: str


def _tokens(text: str) -> tuple[str, ...]:
    split = _CAMEL_BOUNDARY.sub("_", text).lower()
    return tuple(token for token in _TOKEN_SPLIT.split(split) if token)


def validate_skill_target(target: object) -> str:
    """Return an exact POSIX path under one of the two skill directories."""
    if isinstance(target, str):
        parts = target.split("/")
        if (
            len(parts) == 3
            and parts[0] == "skills"
            and parts[1] in ("common", "wq")
            and "\\" not in target
            and ":" not in target
            and PurePosixPath(parts[2]).suffix == ".md"
        ):
            return target
    raise SkillApprovalError(
        f"affected_skill must name Markdown under skills/common/ or skills/wq/: {target!r}"
    )


def _metadata(line: str) -> bool:
    return line == "GIT binary patch" or line.startswith(_METADATA)


def _read_hunk(lines: list[str], cursor: int) -> tuple[Hunk, int]:
    match = _HUNK.fullmatch(lines[cursor])
    if match is None:
        raise SkillPatchError(code="P_DIFF_HUNK")
    try:
        old_start, old_count, new_start, new_count = (
            int(match[i] if match[i] is not None else "1") for i in range(1, 5)
        )
    except ValueError as exc:
        raise SkillPatchError(code="P_DIFF_HUNK") from exc
    if (old_count and old_start == 0) or (new_count and new_start == 0):
        raise SkillPatchError(code="P_DIFF_HUNK")
    old = new = 0
    cursor += 1
    body: list[str] = []
    no_newline: set[int] = set()
    while old < old_count or new < new_count:
        if cursor >= len(lines) or lines[cursor][:1] not in (" ", "-", "+"):
            raise SkillPatchError(code="P_DIFF_HUNK")
        line = lines[cursor]
        old += line[0] != "+"
        new += line[0] != "-"
        if old > old_count or new > new_count:
            raise SkillPatchError(code="P_DIFF_HUNK")
        if line[0] != " " and (
            set(_tokens(line[1:])) & POLICY_LEVER_TOKENS
            or any(marker in line[1:].lower() for marker in POLICY_PATH_MARKERS)
            or re.search(r"(?<!\w)(?:p_value|multiple_testing)(?!\w)", line[1:], re.IGNORECASE)
        ):
            raise SkillPatchError(code="P_DIFF_POLICY_EDIT", detail=line)
        body.append(line)
        cursor += 1
        if cursor < len(lines) and lines[cursor] == _NO_NEWLINE:
            no_newline.add(len(body) - 1)
            cursor += 1
    return Hunk(
        old_start, old_count, new_start, new_count, tuple(body), frozenset(no_newline)
    ), cursor


def parse_single_target_diff(diff: str, affected_skill: str) -> SkillPatch:
    target = validate_skill_target(affected_skill)
    text = diff.replace("\r\n", "\n")
    if _CONTROLS.search(text):
        raise SkillPatchError(code="P_DIFF_ENCODING")
    if not text.strip():
        raise SkillPatchError(code="P_DIFF_EMPTY")
    lines = text.split("\n")
    cursor = 0
    if lines[0].startswith("diff --git "):
        if lines[0] != f"diff --git a/{target} b/{target}":
            raise SkillPatchError(code="P_DIFF_TARGET")
        cursor += 1
        if cursor < len(lines) and _INDEX.fullmatch(lines[cursor]):
            cursor += 1
    for marker, expected in (("--- ", f"a/{target}"), ("+++ ", f"b/{target}")):
        if cursor >= len(lines):
            raise SkillPatchError(code="P_DIFF_HEADER")
        line = lines[cursor]
        if _metadata(line):
            raise SkillPatchError(code="P_DIFF_META")
        if not line.startswith(marker):
            raise SkillPatchError(code="P_DIFF_HEADER")
        path, _, timestamp = line[len(marker) :].partition("\t")
        if path != expected or (line.endswith("\t") and not timestamp):
            raise SkillPatchError(code="P_DIFF_TARGET")
        cursor += 1

    hunks: list[Hunk] = []
    while cursor < len(lines) and lines[cursor].startswith("@@"):
        hunk, cursor = _read_hunk(lines, cursor)
        start = _coordinate(hunk.old_start, hunk.old_count)
        if hunks:
            prev = hunks[-1]
            prev_start = _coordinate(prev.old_start, prev.old_count)
            if start <= prev_start or start < prev_start + prev.old_count:
                raise SkillPatchError(code="P_DIFF_HUNK", detail="overlapping or unordered hunks")
        hunks.append(hunk)
    if not hunks:
        if cursor < len(lines) and _metadata(lines[cursor]):
            raise SkillPatchError(code="P_DIFF_META")
        raise SkillPatchError(code="P_DIFF_HUNK")
    if any(lines[cursor:]):
        extra = lines[cursor]
        if (
            extra == _NO_NEWLINE
            or extra.startswith((" ", "+", "-"))
            and not extra.startswith(("--- ", "+++ "))
        ):
            raise SkillPatchError(code="P_DIFF_HUNK", detail="stray hunk line")
        raise SkillPatchError(code="P_DIFF_MULTI_FILE")
    return SkillPatch(target, tuple(hunks), normalized_sha256(text))


def _coordinate(start: int, count: int) -> int:
    return start - 1 if count else start


def apply_skill_patch(baseline_text: str, patch: SkillPatch) -> str:
    baseline = baseline_text.replace("\r\n", "\n")
    lines = baseline.split("\n")
    source = [line + "\n" for line in lines[:-1]]
    if lines[-1]:
        source.append(lines[-1])
    output: list[str] = []
    offset = 0
    for hunk in patch.hunks:
        start = _coordinate(hunk.old_start, hunk.old_count)
        if not offset <= start <= len(source):
            raise SkillPatchError(code="P_DIFF_APPLY")
        output.extend(source[offset:start])
        if len(output) != _coordinate(hunk.new_start, hunk.new_count):
            raise SkillPatchError(code="P_DIFF_APPLY")
        offset = start
        for i, line in enumerate(hunk.lines):
            content = line[1:] + ("" if i in hunk._no_newline else "\n")
            if line[0] != "+":
                if offset >= len(source) or source[offset] != content:
                    raise SkillPatchError(code="P_DIFF_APPLY", detail=f"baseline line {offset + 1}")
                offset += 1
            if line[0] != "-":
                output.append(content)
    output.extend(source[offset:])
    if any(not line.endswith("\n") for line in output[:-1]):
        raise SkillPatchError(code="P_DIFF_APPLY", detail="unterminated line before end of file")
    result = "".join(output)
    if result == baseline:
        raise SkillPatchError(code="P_DIFF_NOOP")
    try:
        before = _placeholders(baseline, "baseline")
        after = _placeholders(result, "candidate")
    except PolicyViolationError as exc:
        raise SkillPatchError(code="P_DIFF_PLACEHOLDER") from exc
    if before != after:
        raise SkillPatchError(code="P_DIFF_PLACEHOLDER")
    return result


def is_link_like(st: os.stat_result) -> bool:
    return stat.S_ISLNK(st.st_mode) or (
        sys.platform == "win32"
        and bool(getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    )


def check_trusted_path(root: Path, path: Path, *, suffix: str, must_exist: bool) -> Path:
    candidate = path.absolute()
    if not candidate.is_relative_to(root.absolute()):
        raise TrustedPathError(code="FS_ALIAS", detail=str(candidate))
    current = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        if (
            "~" in part
            or ":" in part
            or part.endswith((".", " "))
            or _RESERVED.fullmatch(part.split(".", 1)[0].rstrip(" "))
        ):
            raise TrustedPathError(code="FS_ALIAS", detail=part)
        current /= part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            continue
        if is_link_like(info) or current.is_junction():
            raise TrustedPathError(code="FS_LINK", detail=str(current))
    if not candidate.name.endswith(suffix) or candidate.name == suffix:
        raise TrustedPathError(code="FS_SUFFIX", detail=str(candidate))
    if suffix != ".md" and any(part.lower() in _PROTECTED for part in candidate.parts):
        raise TrustedPathError(code="FS_PROTECTED", detail=str(candidate))
    if candidate.parent.is_dir():
        with os.scandir(candidate.parent) as entries:
            names = {
                entry.name
                for entry in entries
                if entry.name.casefold() == candidate.name.casefold()
            }
        if names and candidate.name not in names:
            raise TrustedPathError(code="FS_ALIAS", detail=str(candidate))
    resolved = candidate.resolve(strict=must_exist)
    if os.path.normcase(str(resolved)) != os.path.normcase(str(candidate)):
        raise TrustedPathError(code="FS_ALIAS", detail=str(candidate))
    return candidate


def _checked_bytes(path: Path) -> bytes:
    before = os.lstat(path)
    if is_link_like(before) or path.is_junction():
        raise TrustedPathError(code="FS_LINK", detail=str(path))
    if not stat.S_ISREG(before.st_mode):
        raise TrustedPathError(code="FS_ALIAS", detail=str(path))
    with path.open("rb") as handle:
        after = os.fstat(handle.fileno())
        if (before.st_dev, before.st_ino, before.st_size) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
        ):
            raise TrustedPathError(code="FS_TOCTOU", detail=str(path))
        return handle.read()


def read_trusted_text(root: Path, relative: str, *, suffix: str) -> tuple[Path, str]:
    path = check_trusted_path(root, root / relative, suffix=suffix, must_exist=True)
    content = _checked_bytes(path)
    try:
        return path, content.decode("utf-8", errors="strict").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        raise TrustedPathError(code="FS_ENCODING", detail=str(path)) from exc
