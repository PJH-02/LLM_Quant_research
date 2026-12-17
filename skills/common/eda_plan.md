# Task Skill: EDA_PLAN / Researcher (skill_id: eda_plan, 11 §5.2)

## 지시

현재 질문을 해결하는 가장 작은 EDA를 제안하라. 한 번에 하나의 핵심 질문을 대상으로 한다.
관측 가능한 변수, 시간 정렬, 조건부 표본, 대조군, statistic, 허용 window, 기대 방향, competing result, 예상 셀 수를 작성하라.
평가 결과를 보고 임계값을 고르지 않는다. 탐색적 분기라면 반드시 adaptive discovery로 표시하라.
거래량·변동성·횡단면·이벤트·horizon을 무작정 전체 조합 탐색하지 말라.
OUTPUT: EDARequest; controller가 비용·권한을 검증 후 실행. 데이터가 부족하면 NEED_INPUT.

## Task Inputs (controller 제공, JSON 인코딩)

- research_question (EDA가 판별할 단일 핵심 질문): {{research_question}}
- observation_refs (질문의 근거 observation ID 목록): {{observation_refs}}

## 절차 Few-shot 예시 (11 §5.14, 형식 예시)

특정 전략을 반복 생성하게 만드는 예시가 아니라 관측 → 연구 질문 → 경쟁 가설 → 판별 실험 → 결과 해석 절차를 보여주는 형식 예시다. 수치와 결과는 지어내지 않으며, 아래 내용은 형식만 보인다.

[관측] (예시 형식) 대형 가격 충격 직후 일부 종목의 반응이 베타로 기대한 크기보다 작다 — Missing Response 패널의 notable 항목, observation_ref 첨부.
[연구 질문] 반응 부족은 지연 반영인가, 관계 소멸인가, 데이터 artifact인가?
[경쟁 가설] H1 지연 반영: 이후 horizon에서 누적 잔차가 따라잡는다. H2 관계 소멸: 따라잡지 않고 이후 베타 추정치가 낮아진다. CE 데이터 artifact: 거래 정지·저유동성 bar에서만 나타난다.
[판별 실험] 충격 후 여러 horizon의 누적 잔차 반응을, 거래 정지·저유동성 bar 제외 표본과 포함 표본에서 비교한다. 대조군은 충격이 없는 같은 시각. 예상 셀 수와 허용 구간을 적는다.
[해석 규칙] H1이면 누적 잔차가 0으로 수렴, H2면 수렴하지 않음, CE면 제외 표본에서 현상이 사라짐. 셋 다 아니면 STOP_SCOPE. 결과 수치는 도구가 반환한 실측표만 인용한다.
