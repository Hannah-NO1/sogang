## Stage별 전체 건수(Decision 포함)

| stage | total | PROCEED |
|---|---:|---:|
| approval_done | 20 | 20 |
| approval_review | 20 | 20 |
| billing_ok | 20 | 20 |
| contract | 20 | 20 |
| gr | 20 | 20 |
| invoice | 20 | 20 |
| payment | 20 | 20 |
| po | 20 | 20 |
| receiving | 20 | 20 |
| request | 20 | 20 |
| vendor | 20 | 20 |

## Stage별 reason 카테고리화 + 카운트

| stage | category | count | example |
|---|---|---:|---|
| approval_done | PROCESS_TRANSITION | 9 | 승인 완료되어 계약 단계로 진행합니다. |
|  | MATCH_PASS | 8 | 승인 완료 및 3자 일치 검증 통과로 계약 단계로 진행합니다. |
|  | FRAUD_HOLD | 3 | 승인 완료 및 3자 일치 검증 통과, 지급 보류 사유 해소되어 계약 단계로 진행 가능 |
| approval_review | FRAUD_HOLD | 10 | 모든 승인 완료 및 3자 일치 검증 통과, 지급 보류 사유 해소되어 결제 단계로 진행 가능 |
|  | PROCESS_TRANSITION | 9 | 승인 절차 완료되어 다음 단계인 approval_done으로 진행합니다. |
|  | MATCH_PASS | 1 | 모든 승인 완료 및 3자 대조 통과, 지급 단계로 진행 가능 |
| billing_ok | FRAUD_HOLD | 17 | 3자 일치 검증 통과 및 지급 보류 사유 해소되어, 지급 단계로 정상 진행 가능합니다. |
|  | MATCH_PASS | 3 | 3자 일치 매칭 통과 및 지급 관련 서류 완비되어 결제 승인 단계 완료, 지급 단계로 진행합니다. |
| contract | PROCESS_TRANSITION | 19 | 계약 단계 완료되어 구매 주문서(PO) 단계로 진행합니다. |
|  | FRAUD_HOLD | 1 | 계약 단계 완료되어 구매발주(PO) 단계로 진행 가능하며, 사기 위험 관련 지급 보류는 별도 내부 정책에 따라 별도 처리 필요 |
| gr | PROCESS_TRANSITION | 14 | 물품검수(GR) 단계 완료되어 송장(invoice) 단계로 진행합니다. |
|  | MATCH_PASS | 5 | 수령 완료 및 3자 일치 검증 통과되어 인보이스 단계로 정상 진행합니다. |
|  | FRAUD_HOLD | 1 | 수령확인(GR) 단계 완료되어 송장(invoice) 단계로 진행 가능하며, 사기 위험 관련 지급 보류는 별도 내부 정책에 따라 별도 처리 필요 |
| invoice | MATCH_PASS | 19 | 송장 단계 완료 및 3자 일치 검증 통과 상태로, 다음 단계인 3자 일치 검증(match_3way) 단계로 진행합니다. |
|  | FRAUD_HOLD | 1 | 송장 단계 완료되어 3자 일치(match_3way) 단계로 진행 가능하며, 사기 위험 관련 지급 보류는 별도 내부 정책에 따라 별도 처리 필요 |
| payment | FRAUD_HOLD | 15 | 모든 승인 및 3자 일치 검증 통과, 지급 보류 사유 해소되어 최종 완료 단계로 진행합니다. |
|  | PROCESS_TRANSITION | 3 | 모든 지급 관련 검증 및 승인 절차가 완료되어 정상적으로 지급 처리 완료 단계로 진행합니다. |
|  | MATCH_PASS | 1 | 모든 승인 및 3자 일치 검증 통과, 지급 관련 서류 완비되어 최종 지급 완료 단계로 진행합니다. |
|  | DOCS_COMPLETE | 1 | 모든 지급 관련 검증 완료 및 문서 완비되어 지급 단계에서 최종 완료 단계로 진행합니다. |
| po | PROCESS_TRANSITION | 15 | 구매 주문서(PO) 단계 완료되어 벤더 단계로 진행합니다. |
|  | FRAUD_HOLD | 5 | 결제 단계에서 사기 위험 및 계좌 불일치 문제로 인해 2채널 검증 및 변경 승인 로그 확보 전까지 지급 보류가 필요하므로 벤더 검증 단계로 진행합니다. |
| receiving | PROCESS_TRANSITION | 11 | 수령 완료되어 다음 단계인 검수 및 입고(GR) 단계로 진행합니다. |
|  | MATCH_PASS | 8 | 수령 완료 및 3자 일치 검증 통과되어 물품검수(GR) 단계로 진행합니다. |
|  | FRAUD_HOLD | 1 | 수령 단계 완료되어 수령확인(GR) 단계로 진행 가능하며, 사기 위험 관련 지급 보류는 별도 내부 정책에 따라 별도 처리 필요 |
| request | FRAUD_HOLD | 20 | 사기 위험 및 계좌 불일치 문제로 인해 2채널 검증 및 변경 승인 로그 확보 전까지 지급 보류 필요 |
| vendor | PROCESS_TRANSITION | 17 | 벤더 단계 완료되어 수령(receiving) 단계로 진행합니다. |
|  | MATCH_PASS | 2 | 모든 승인 완료 및 3자 일치 검증 통과, 수령 완료 상태로 결제 진행을 위해 수령 단계로 진행합니다. |
|  | FRAUD_HOLD | 1 | 벤더 단계 완료되어 수령(receiving) 단계로 진행 가능하며, 사기 위험 관련 지급 보류는 별도 내부 정책에 따라 처리 필요 |