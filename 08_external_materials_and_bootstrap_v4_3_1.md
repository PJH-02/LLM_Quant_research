# 08. 인계 자료 체크리스트 / Bootstrap / 참고 레포 (V4.3.1)

## 1. 전달할 것
이 패키지 canonical 10개 문서(00, 00A, 01~08)와 archive 8개 원문. `README.md`부터 읽는다. 원문 파일이 없으면 아래 항목을 별도 전달/접근 부여. 개인/시장 데이터 라이선스, 인터뷰 공유 동의 및 민감정보 확인. 실제 연구 결과/원천 PDF/녹음/시장 데이터는 이 패키지에 포함되지 않았다. 본 명세는 파일 원문을 바탕으로 한 설계이며 그 외 원천의 내용·현황을 재검증하지 않았다. **[V4.3.1-E1]** 패키지는 `README.md`(인계 체크리스트 포함), 정본 14개(`00`, `00A`, `01`~`11`, `A_appendix_archive_v4_1_reference_v4_3_1.md`; 그중 `10_changelog_v4_3_1.md`는 변경 이력), 통합본 `V4.3.1_Canonical_Research_OS.md`, `V4.3.1_Freeze_Report.md`(E1판), archive 8개 원문(`archive_v4_1/`), 이전 정본 사본(`history/v4_3/`, `history/v4_3_1/`)과 정오표 diff로 구성한다. 문서 계층·검색 범위는 00 §7. `Alpha_Research_Guideline.md`와 VibeQuant 게시글 원문은 받지 못했다.

## 2. 필수 외부 자료 (구현/연구 착수 전)
| 파일/자산 | 용도/상태 |
|---|---|
| `다양한 알파 팁.md` | Pool B 원천. 별도 첨부 필요 |
| `퀀트선만(임진철_선배님).pdf` | 면담 필기 원문. 별도 첨부/공유권한 확인 |
| `퀀트팀선만 Q&A 답변 정리.pdf` | 녹취 기반 Q&A. 별도 첨부. 위 필기와 동일 세션 중복 증거 금지 |
| `임진철 선배님(한화투자증권 MM)(1).pdf` | 시장조성 실무 참고. 별도 첨부 |
| `Alpha_Research_Guideline.md` | 이전 면담/알파 팁 통합 가이드, 보유 시 함께 전달. 원문 대체 아님 |
| `finding-alphas-a-quantitative-approach-to-building-trading-strategies(20261213-061010).pdf` | Finding Alphas 2nd ed. 정당한 접근 권한으로 열람. TAP, turnover/correlation, robustness, automated search |
| [PJH-02/crypto_research](https://github.com/PJH-02/crypto_research) | 비공개 repo 접근 권한 또는 frozen snapshot. AGENTS.md, docs/constitution.md, ledger_v2.md, status.md, data_rules.md, lanes.md, improvement_protocol.md, lessons.md, incidents.md, src/alpha, tests. 정확한 파일 존재 여부 checkout 확인 |
| [Arcosium/GenomicWQB](https://github.com/Arcosium/GenomicWQB) | WQ typed AST/genome/GA/research/reward/API, 실제 checkout pin. [V4.3.1] 사용자 제공 README 수령(05 §1, 06 §8.0). 소스·모듈 목록은 checkout으로 확인 |
| 데이터 manifest 및 Drive 공유 권한 | Binance USD-M OHLCV, funding/상폐/PIT/tick, 최신 2025~26 추가분, 보유 Korea 및 기타 data. 전체 5TB를 무조건 복제하지 않음 |
| WQ 계정별 현재 공식 제출 검사/설정/필드 카탈로그/보상 기록 | 사용자 확인 자료 또는 플랫폼 권한 내 export. 계정 비밀/토큰 전송 금지 |
| 외부 Trading System의 Strategy Export interface | read-only 명세/API schema, instrument IDs/capabilities/cost/state requirements, 예제 package 및 paper/parity test. 실거래 key 불필요. **[E1] 초기 연구 가동의 선행조건 아님(UD-03)** |

## 3. 후속 연구 원천(사용 시만)
CEX/DEX·AMM 및 funding/basis 연구, 기존 crypto failure/ledger, 국내 지수·선물·FX/KTB 연구, ETF_iNAV 및 ETF fair value 연구, TNIC 동적 peer 연구의 보고서/코드/데이터 설명/노출 이력. DataGuide 엑셀/Parquet는 재배포 권한 확인. `데이터_설명.txt`, `데이터가이드_설명.txt` 등 실제 보유 설명서. 기존 Alpha Research Guideline의 원문 목록 확인. 이름이 특정되지 않은 Bellman 정리본, 면담 음성/필기, 데이터 경로는 사용자가 보유한 경우만 추가(파일 존재 미검증). 초기 corpus는 필요한 몇 개의 논문/시장 facts부터, 전체 문헌을 확보할 때까지 첫 캠페인을 지연하지 않음.

## 4. 원문 링크 및 활용 판정
V4.1 `archive_v4_1/00_project_context...` §6~7에 Bellman 3편의 정확한 링크와 AQR, Finding Alphas, 학술 문헌, 기존 자산을 보존했다. 핵심 추가 링크:
| Repository / 연구 | 적용 |
|---|---|
| https://github.com/0xemmkty/QuantMuse | registry/data/execution separation 참고; 전체 C++/DB/dashboard 이식 안 함 |
| https://github.com/shiyu-coder/Kronos | frozen financial TSFM challenger, 모델 버전/학습 overlap/비용·라이선스 확인 |
| https://github.com/Yeachan-Heo/oh-my-claudecode | bounded task delegation, coding orchestration; 무한 retry/하네스 의존 금지 |
| https://github.com/google-research/timesfm | TSFM benchmark; weights license/version 확인, 초기 의존성 아님 |
| https://github.com/NousResearch/hermes-agent | procedural skill/FTS5/batch memory 참고, 자기 평가 정책 자동 수정 금지 |
| https://github.com/virattt/ai-hedge-fund | 역할/ledger/paper research 아이디어, persona votes 실증 아님 |
| https://github.com/QuantConnect/HandsOnAITradingBook | AI research/backtest examples; 전체 LEAN 전환 금지 |
| https://github.com/freqtrade/freqtrade | lookahead/recursive/streaming parity, 운영 시스템 이식 불필요 |
| https://github.com/jung-min-seo/A-Roadmap-for-the-quant-beginner | 경험적 체크리스트, 일반 법칙 아님 |
| https://github.com/666ghj/MiroFish | participant scenarios/competing hypotheses, simulation 성과 증거 금지 |
| https://github.com/lm-sys/RouteLLM | 비용/성능 routing 방법론 참고 |
| https://arxiv.org/abs/2407.21787 | Large Language Monkeys, repeated sampling 근거 및 한계 |
| https://arxiv.org/abs/1504.04909 | MAP-Elites / Quality-Diversity |
| https://rclone.org/drive/ | Drive 연결/권한 |
| https://rclone.org/commands/rclone_mount/ | VFS 캐시 및 mount |
| https://duckdb.org/docs/stable/data/parquet/overview | Parquet pushdown |
| https://developers.google.com/workspace/drive/api/guides/manage-downloads | partial download |

이전 대화의 10개 레포 검토는 README 및 일부 문서 수준이며 전체 소스 감사 아님. AI Hedge Fund 일부 과거 source path는 당시 404. 모델 가중치/실행 속도/라이선스 실제 채택 시 재확인. 모든 링크의 최신성을 이번 문서 생성 과정에서 재검증한 것은 아니다. 사용자 결정으로 WQ 자체의 계약/GenomicWQB 이용 검토는 재논의 제외.

**[V4.3] 외부 레포 README 재확인(2026-12-15 검토, fetch 서비스 저장본 기준, 소스 감사 아님)**
| 대상 | 확인 결과 | V4.3 판정 |
|---|---|---|
| GenomicWQB | [V4.3.1] 사용자 제공 README 확인(소스 미감사): GA·typed genome·정향 변이·novelty·Thompson·병렬 sim·cache·auto-resume·Gemini 생성·자동 Submit(임계 충족 시). 디렉터리 목록이 V4.1 archive 모듈 목록과 다름 | 06 §8 baseline, D-16(no-submit), R-22 |
| Hermes Agent | MIT. FTS5 세션 검색+LLM 요약 회상, 에이전트 큐레이션 메모리, 자율 skill 생성·사용 중 개선 표방(방식 미기재) | FTS5+배치 요약 패턴만 차용. skill 자기개선은 제안·승인 큐(04 §2) |
| RouteLLM | 2모델(strong/weak) 라우팅, 채팅 선호 데이터로 학습, 임계값은 자체 트래픽으로 보정 권고 | R-13 |
| Kronos | MIT. mini 4.1M(ctx 2048)·small 24.7M·base 102.3M 공개, large 비공개, 사전학습 기간 미기재, fine-tune은 multi-GPU 기준 | 학습 overlap 판정 불가. 후속 challenger |
| TimesFM | 최신 3.0(2026-08). 코드 Apache-2.0, 2.5까지 가중치 Apache-2.0, 3.0 가중치는 비상업·비프로덕션 라이선스 | R-14. 후보는 2.5 |
| oh-my-claudecode | MIT. Team·Autopilot·verify/fix 루프, 루프 재시도 한도 미명시, autoresearch는 max-runtime으로만 종료 | R-16. bounded delegation만 참고 |
| QuantMuse | MIT, Python+C++17, 커밋 9개, "production-ready"는 자체 주장 | R-17 |
| ai-hedge-fund | MIT, 교육·연구용·실거래 없음 명시, 에이전트 목록 README에 없음 | R-17 |
| MiroFish | AGPL-3.0, OASIS 기반, 정확도 검증 자료 없음, 고비용 | R-15, Deferred |
| HandsOnAITradingBook | QuantConnect 플랫폼에서 실행, 라이선스 미기재 | 코드 차용 전 라이선스 확인 |
| Freqtrade | README에 lookahead-analysis·recursive-analysis 한 줄 설명뿐 | 세부 미확인, 자체 Prefix/warmup 검사 구현 |
| Large Language Monkeys | 검증기가 있으면 반복 샘플링 coverage가 실성능으로 이어지고, 없으면 다수결·보상모델 선택이 수백 샘플 후 정체 | P14 근거 |
| A-Roadmap, MAP-Elites | 미fetch | 일반 개념만 사용 |

## 5. Sprint 0(E1: Day-1·W0·O0, 05 §7) 필수 입력값 및 차단 조건
| 입력/실사 | 처리 |
|---|---|
| 월 AI/compute/storage 비용 한도와 researcher별 모델/구독/API 접근 | 실제 값 확인, campaign envelope 승인. 예산 미정 캠페인 자동 실행 금지 |
| WQ account settings, current checks/quotas, approved submit policy | 실측 결과 정본; 미확인 submit 차단 |
| actual repo checkout/commit, legacy regression tests, frozen guard | 원본 변경 금지, parity 실패 adapter 정지 |
| 데이터 파일 inventory/기간/columns/universe/delist/funding/available times/권한 | 2025~26 추가분/노출 확인, manifest, missing data status |
| Drive 계정 유형/ACL/owner/quota 및 rclone cold/warm benchmark | 공유 안전과 반복 I/O 검증, 선택 cache 방식 채택 |
| peer agreement + 권한 + evaluator 접근 경계 | 참여자 추가 전 필수; 혼자 independent sessions는 먼저 가능 |
| 실제 비용/MaxDD/성과/표본·gate 기준, 시계/거래 조건 | 캠페인 시작 전 사전등록, 기존 Legacy 값 유지 |
| prospective data ingestion 및 coverage | 수집 가능 시장부터 시작, 평가 구역 격리 |
| external strategy import/compatibility | 실운용 전달 전에 확인, 연구 시작을 차단하지 않음 |
| [V4.3] 외부 실행 시스템의 실행 가능 시장(Crypto 거래소·KRX 선물·USDKRW 등) | Korea·Crypto 수익 경로 판정. 실행 불가 시장은 BLOCKED_EXECUTION |
| [V4.3] LIVE_PILOT 자본 cap·kill rule 승인 경로 | [E1] 초기 범위 밖, 실운용 연동 시(UD-03) |
| [V4.3] 구독 CLI worker의 약관상 자동화 허용 여부 | cli_worker 활성 조건(07 §1) |
| [V4.3] 비용 Factsheet 비관치(시장·상품별) | Stage 3 primary 판정 활성 조건(03 §3.1) |
| [V4.3] aarch64 패키지 스모크 테스트 | Oracle ARM worker 활성 조건 |
| [V4.3.1] archive 부록 A 이관 | 완료(Appendix A). 원 파일·발췌 SHA-256 대조로 확인 |
| [V4.3.1-E1] GenomicWQB checkout pin·README 대비 기능·자동 제출 비활성화 또는 호출 경로 제거 확인(D-16, UD-04) | WQ W0.5 가동 조건(05 §7.2) |
| [V4.3.1] GenomicWQB 공개 터널·자격증명 저장 방식 | Zone C 운용 시 접근 통제 확인(06 §8.7) |
| [V4.3.1] 외부 시스템의 ExportRiskContract 수용·ack | [E1] 실운용 연동 시 참고(UD-03), 초기 조건 아님 |
| [V4.3.1] 사용 모델 provider ID·환경·CLI/API | Prompt Compiler adapter 활성 조건(11 §9) |

필요한 값이 없는 상태로 실제 API submit/실험/권한 변경/거래를 수행하지 않는다. 단, 문서 설계 확정에는 위 운영값이 모두 필요하지 않다.

## 6. 새 연구자/AI에게 전달할 실행 지침
1. README 및 canonical 읽기(00 → 00A → 09 → 11 → 01~08 → Appendix A → 10). V4.1 archive는 배경과 참조 카탈로그이며 Appendix A §A.2 판정에 따라 쓴다. V4.3.1의 superseding rules 우선.
2. P1~P20, UD-01~UD-04 및 R-01~R-30 재논쟁 금지. (P13~P20은 설계 규칙이며 00A §5 변경관리로만 바꾼다.) 실제 결함이 발견되면 issue로 기록하고 승인된 변경 절차 적용.
3. Sprint 0(Day-1·W0·O0)에서 existing repo와 데이터·비용·권한을 실사하고 결과를 정형 manifest로 기록. 기존 레포 main 수정 금지.
4. WQ는 W0 → W0.5(기존 GenomicWQB baseline, 05 §7.2), Own은 O0 → EVRL-Lite(05 §7.3)로 가장 저비용인 연구를 먼저 가동. 설계 문서의 모든 후기 기능을 미리 구현하지 않는다.
5. Dev 결과 성공/실패 전부 export; sealed data/keys 금지. 다른 연구자의 기록을 통한 새 가설은 parent/exposure를 상속한다.
6. 동결·OOS 평가 승인 전제 준수, Own은 LIVE_PILOT_READY 보고에서 종료, WQ 제출은 사용자 수동. 수익을 보장하지 않으며 무효/경제 실패/증거 부족을 구별한다.
