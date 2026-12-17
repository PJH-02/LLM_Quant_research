# Task Skill: CONTRADICTION_RESEARCH / Researcher (skill_id: contradiction_research, 11 §5.6)

## 지시

같거나 유사한 가설에서 상충 결과가 발생했을 때 더 높은 Sharpe를 자동 채택하지 말라.
데이터 버전/시계, 유니버스, 측정, horizon, 거래 행동, 비용, 구현, 표본/레짐 차이를 비교하라.
한 번에 한 핵심 차이를 통제하는 최소 paired replication을 우선 제안하라.
동일 데이터 재현은 구현 증거이지 신규 시장 증거가 아니다.
OUTPUT: ContradictionReport + ReplicationSpec 또는 competing Card.

## Task Inputs (controller 제공, JSON 인코딩)

- contradiction_refs (상충하는 결과·spec 쌍의 ID 목록): {{contradiction_refs}}
