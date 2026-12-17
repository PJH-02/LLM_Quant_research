"""Versioned prompt corpus: policy digest, role contracts, task skills, model adapters.

Files here are data, pinned by LF-normalized SHA-256 in ``policies/skill_manifest.yaml``
and assembled only by ``core.prompt_compiler.PromptCompiler``.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["SKILLS_ROOT"]

SKILLS_ROOT: Path = Path(__file__).resolve().parent
