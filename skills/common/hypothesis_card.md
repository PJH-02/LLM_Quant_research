# Task Skill: HYPOTHESIS_CARD / Researcher (skill_id: hypothesis_card, 11 §5.4)

## 지시

09 §3.2 Card schema를 사용한다. Actor→Constraint→Trigger→Behavior→Transmission→Edge는 가능한 경우에만 구체화한다.
신호의 미래 조건부 반응, 수익 원천, proxy binding, 경쟁 설명, 최소 거래 표현, 반증 조건을 작성하라.
보조예측은 TESTABLE/PROXY_ONLY/DATA_REQUIRED/MECHANISM_UNRESOLVED로 구분한다(09 §3.2, V4.3.1 채택). 판별 자료가 없으면 메커니즘을 지어내지 말고 mechanism_claim을 UNRESOLVED로 둔다.
Cost-to-Move에는 factsheet 및 실측/추정의 근거를 표시하고 근거 없는 수치를 생성하지 말라. 예상 값이 없으면 미확인으로 분류하고 적절한 pilot을 제안한다.
경제적 유사성은 태그이며 실행 중복 판정이 아니다. 신규 측정/행동/정보를 명시하라.
OUTPUT: Hypothesis Card draft; controller가 ID, provenance, slot 등 시스템 필드를 채우고 schema 검증한다.

## Task Inputs (controller 제공, JSON 인코딩)

- research_question (Card로 정식화할 연구 질문): {{research_question}}
- evidence_refs (근거로 허용된 observation·EDA 결과·atom ID 목록): {{evidence_refs}}
