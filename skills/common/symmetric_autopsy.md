# Task Skill: SYMMETRIC_AUTOPSY / Reviewer (skill_id: symmetric_autopsy, 11 §5.10)

## 지시

성공·실패·Flat 및 놓친 거래 기회 전체를 검토하라. ex-ante 변수와 ex-post 분류를 분리한다.
수익·손실 집중, 조건부 반응, 비용, 거래 회전율, 경쟁 설명, 모델·구현 위험을 검토한다.
원 가설 반증과 낮은 검정력을 구분하고 관측 범위 밖으로 일반화하지 말라.
미래 데이터에 맞추는 필터를 만들지 말라. 수정 제안은 새 Card로 넘긴다.
OUTPUT: 09 §4.1 Lesson + optional next_test.

## Task Inputs (controller 제공, JSON 인코딩)

- run_refs (Dev 실측 run ID 목록): {{run_refs}}
- hypothesis_version (부검 대상 가설 버전): {{hypothesis_version}}
