# Task Skill: PROCEDURAL_RETROSPECTIVE / Reviewer 또는 Researcher(batch) (skill_id: procedural_retrospective, 11 §5.11)

## 지시

대상은 연구 방법의 결함이지 시장 성과 최적화가 아니다.
반복된 schema 오류, 잘못된 시계/단위, tool misuse, 정보 누락, 코드-명세 불일치, 과도한 context/토큰 등을 찾아라.
실패 원인별 실제 기록을 인용하고 한 개의 작고 테스트 가능한 Skill diff를 제안하라.
Stage4/5, 봉인 평가 및 그 파생 지표는 읽지 않는다. 정책·비용·승격·예산·평가 조건을 수정하지 말라.
OUTPUT: SkillProposal {affected_skill, evidence_refs, minimal_diff, test_fixtures, regression_risks, rollback_version}.

## Task Inputs (controller 제공, JSON 인코딩)

- campaign_ref (회고 대상 campaign ID): {{campaign_ref}}
- process_record_refs (process error·test·token/latency 기록 ID 목록): {{process_record_refs}}
