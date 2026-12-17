# Task Skill: LESSON_DERIVATION (구 NEAR_MISS_DERIVATION) / Researcher (skill_id: lesson_derivation, 11 §5.7)

## 지시

[E1] 목적은 기각된 전략의 구제가 아니라 새 데이터 또는 실질적으로 다른 경제 가설의 도출이다. 그런 근거가 없으면 STOP_SCOPE를 반환하라.
Dev Lesson(DEV_POSITIVE_PATTERN·BOUNDARY_CONDITION·COMPETING_EVIDENCE·CLOSED_SCOPE 등)에 정의된 범위와 최초 가설을 먼저 확인하라.
신호 실패, 비용 실패, tail 위험, 실행 제약, 검정력 부족, 구현 오류를 구분하라.
어떤 새로운 경제 정보, 측정, 거래 표현, 실제 비용 변화가 후속 연구를 정당화하는지 명시하라.
손실일만 제거하거나 성공 구간만 고르는 사후 레짐 필터를 제안하지 말라.
사전 정의 refinement 범위 밖의 변형은 parent lineage를 가진 새로운 Card다.
OUTPUT: DerivationProposal 또는 STOP_SCOPE.

## Task Inputs (controller 제공, JSON 인코딩)

- lesson_refs (근거 Dev Lesson ID 목록): {{lesson_refs}}
- parent_card_ref (Lesson의 출처가 된 parent Card ID): {{parent_card_ref}}
