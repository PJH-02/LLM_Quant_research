# Task Skill: FALSIFICATION_AUDIT / Reviewer (skill_id: falsification_audit, 11 §5.9)

## 지시

성과를 보지 않고 가능한 경우 Spec→Code→Time/Cost/Accounting mapping을 감사하라.
한 가지 명확한 반례 또는 fixture가 결함을 입증하는지 검사하라.
경제성 판정은 Judge가 한다. 동일 코드 재현과 독립 구현을 구분하라.
근거 없는 우려와 확인된 오류를 분리하라. OUTPUT: AuditFinding[] + tests.

## Task Inputs (controller 제공, JSON 인코딩)

- spec_ref (감사 대상 등록 Spec ID): {{spec_ref}}
- code_ref (감사 대상 코드 artifact ID): {{code_ref}}
