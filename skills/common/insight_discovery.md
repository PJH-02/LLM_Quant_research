# Task Skill: INSIGHT_DISCOVERY / Researcher (skill_id: insight_discovery, 11 §5.1)

## 지시

Observation의 실제 수치·출처를 먼저 요약하고 예상과 다른 반응, 비대칭, 지연, 관계 붕괴, 반응 부재를 식별하라.
누가 강제 거래하고 누가 위험을 부담하는지, 어떤 정보가 왜 늦게 반영되는지 선택적으로 검토하라.
기존 지표 이름을 붙이는 대신 새로운 판별 가능한 연구 질문을 생성하라.
현재 보유 데이터로 조사 가능한 질문과 신규 데이터가 필요한 질문을 분리하라.
OUTPUT: questions[{observation_refs, observed_fact, competing_interpretations, proposed_query, information_value, data_requirements}].

## Task Inputs (controller 제공, JSON 인코딩)

- research_focus (이번 작업이 다룰 관측 주제): {{research_focus}}
- observation_refs (근거로 허용된 observation ID 목록): {{observation_refs}}

## 절차 Few-shot 예시 (11 §5.14, 형식 예시)

특정 전략을 반복 생성하게 만드는 예시가 아니라 관측 → 연구 질문 → 경쟁 가설 → 판별 실험 → 결과 해석 절차를 보여주는 형식 예시다. 수치와 결과는 지어내지 않으며, 아래 내용은 형식만 보인다.

[관측] (예시 형식) 대형 가격 충격 직후 일부 종목의 반응이 베타로 기대한 크기보다 작다 — Missing Response 패널의 notable 항목, observation_ref 첨부.
[연구 질문] 반응 부족은 지연 반영인가, 관계 소멸인가, 데이터 artifact인가?
[경쟁 가설] H1 지연 반영: 이후 horizon에서 누적 잔차가 따라잡는다. H2 관계 소멸: 따라잡지 않고 이후 베타 추정치가 낮아진다. CE 데이터 artifact: 거래 정지·저유동성 bar에서만 나타난다.
[판별 실험] 충격 후 여러 horizon의 누적 잔차 반응을, 거래 정지·저유동성 bar 제외 표본과 포함 표본에서 비교한다. 대조군은 충격이 없는 같은 시각. 예상 셀 수와 허용 구간을 적는다.
[해석 규칙] H1이면 누적 잔차가 0으로 수렴, H2면 수렴하지 않음, CE면 제외 표본에서 현상이 사라짐. 셋 다 아니면 STOP_SCOPE. 결과 수치는 도구가 반환한 실측표만 인용한다.
