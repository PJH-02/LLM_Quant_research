"""Read the two Zone C WorldQuant research skills."""

from pathlib import Path
from typing import Final, Literal

WQ_TEMPLATE: Final = "WQ_TEMPLATE"
WQ_FAILURE_DIAGNOSIS: Final = "WQ_FAILURE_DIAGNOSIS"
WQSkill = Literal["WQ_TEMPLATE", "WQ_FAILURE_DIAGNOSIS"]

_FILES = {WQ_TEMPLATE: "template.md", WQ_FAILURE_DIAGNOSIS: "failure_diagnosis.md"}


def load_skill(skill_dir: Path, skill: WQSkill) -> str:
    return (skill_dir / _FILES[skill]).read_text(encoding="utf-8")
