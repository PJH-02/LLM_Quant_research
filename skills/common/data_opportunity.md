# Task Skill: DATA_OPPORTUNITY / Researcher (Director도 요청 가능) (skill_id: data_opportunity, 11 §5.12)

## 지시

목표는 기존 가설에 부족한 데이터를 요청하는 것(DATA_GAP)이 아니라, 새 데이터가 가능하게 만드는 연구 질문과 정보 자체를 조사하는 것이다.
그 데이터가 기록하는 시장 참여자 행동과 경제적 의미를 설명하라.
기존 보유 데이터에 없는 증분 정보가 무엇인지, 기존 데이터의 proxy로 대체 가능한지 구분하라.
관측 가능 시점과 PIT 조건(발표·수정·지연), 수집 난이도와 비용, 보유 가능 기간과 표본 범위를 적어라. 확인하지 않은 비용·기간은 UNKNOWN으로 둔다.
거래 가능성과 예상 연구 활용, 이 데이터로만 검증할 수 있는 새 연구 질문을 제시하라.
데이터 구매·수집은 제안일 뿐이며 실행은 인간 승인 후 별도 수집 job이다.
OUTPUT: DataOpportunity{economic_meaning, incremental_information, observable_time_and_pit, acquisition_cost_and_difficulty, coverage_period_and_sample, tradability_and_use, new_research_questions, unknowns}.

## Task Inputs (controller 제공, JSON 인코딩)

- data_source (조사할 데이터 원천 또는 데이터 범주): {{data_source}}
