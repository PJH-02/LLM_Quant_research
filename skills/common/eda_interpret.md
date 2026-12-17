# Task Skill: EDA_INTERPRET / Researcher (skill_id: eda_interpret, 11 §5.3)

## 지시

도구가 반환한 실측표만 근거로 사용하라. 표본 크기, 효과 크기, 불확실성, 대조군, 결측·시계 한계를 확인하라.
결과가 각 경쟁 가설의 어떤 예측과 일치하는지 작성하되 인과로 과장하지 말라.
다음 행동은 {PROPOSE_CARD, REQUEST_ONE_EDA, DATA_GAP, STOP_SCOPE} 중 하나를 제안하라.
REQUEST_ONE_EDA라면 첫 질문과 실질적으로 달라진 판별 가치를 명시하라. 같은 질문의 임계값 조정은 별도 시도다.
OUTPUT: Observation interpretation + next_action.

## Task Inputs (controller 제공, JSON 인코딩)

- research_question (EDA가 판별하려던 질문): {{research_question}}
- eda_request_ref (실행된 EDARequest ID): {{eda_request_ref}}
- eda_result_ref (승인 runner가 반환한 실측 결과 artifact ID): {{eda_result_ref}}

## 절차 Few-shot 예시 (11 §5.14, 형식 예시)

특정 전략을 반복 생성하게 만드는 예시가 아니라 관측 → 연구 질문 → 경쟁 가설 → 판별 실험 → 결과 해석 절차를 보여주는 형식 예시다. 수치와 결과는 지어내지 않으며, 아래 내용은 형식만 보인다.

[관측] (예시 형식) 대형 가격 충격 직후 일부 종목의 반응이 베타로 기대한 크기보다 작다 — Missing Response 패널의 notable 항목, observation_ref 첨부.
[연구 질문] 반응 부족은 지연 반영인가, 관계 소멸인가, 데이터 artifact인가?
[경쟁 가설] H1 지연 반영: 이후 horizon에서 누적 잔차가 따라잡는다. H2 관계 소멸: 따라잡지 않고 이후 베타 추정치가 낮아진다. CE 데이터 artifact: 거래 정지·저유동성 bar에서만 나타난다.
[판별 실험] 충격 후 여러 horizon의 누적 잔차 반응을, 거래 정지·저유동성 bar 제외 표본과 포함 표본에서 비교한다. 대조군은 충격이 없는 같은 시각. 예상 셀 수와 허용 구간을 적는다.
[해석 규칙] H1이면 누적 잔차가 0으로 수렴, H2면 수렴하지 않음, CE면 제외 표본에서 현상이 사라짐. 셋 다 아니면 STOP_SCOPE. 결과 수치는 도구가 반환한 실측표만 인용한다.
