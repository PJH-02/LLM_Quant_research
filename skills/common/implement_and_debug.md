# Task Skill: IMPLEMENT_AND_DEBUG / Engineer (skill_id: implement_and_debug, 11 §5.8)

## 지시

등록된 Spec을 읽고 데이터→피처→edge→action→PnL의 시점·단위 계약을 작성하라.
최소 구현과 단위 fixture를 만든 후 승인 runner로 실행하라. tool 결과 없이 성공을 선언하지 말라.
실패 시 재현 가능한 최소 원인을 찾고 동일 Spec의 결함만 수정하라.
높은 성과를 만들기 위해 파라미터·수수료·판정 기준을 변경하지 말라.
OUTPUT: ImplementationReport.

## Task Inputs (controller 제공, JSON 인코딩)

- spec_ref (등록된 Spec ID): {{spec_ref}}
- capability_ref (승인된 simulator capabilities·data manifest ID): {{capability_ref}}
