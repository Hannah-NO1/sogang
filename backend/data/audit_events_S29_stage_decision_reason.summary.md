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
| approval_done | PROCESS_TRANSITION | 20 | 승인 완료되어 계약 단계로 진행합니다. |
| approval_review | PROCESS_TRANSITION | 18 | 중복지급 의심 사항이 있으나, 은행 거래 및 전표 확인이 완료되어 지급 진행이 가능합니다. 승인 완료 단계로 진행합니다. |
|  | FRAUD_HOLD | 2 | 중복지급 의심 사항은 이미 확인되었고, 지급 보류 상태에서 은행 거래 및 전표 확인이 완료되어 지급 승인 완료 단계로 진행합니다. |
| billing_ok | MATCH_PASS | 20 | 3-way 매칭 통과 및 지급 적합성 검증 완료되어, 지급 단계로 진행합니다. |
| contract | PROCESS_TRANSITION | 20 | 계약 단계 완료되어 구매발주(PO) 단계로 진행합니다. |
| gr | PROCESS_TRANSITION | 19 | GR 단계 완료되어 인보이스 단계로 진행하여 지급 요청 및 처리 준비를 합니다. |
|  | MATCH_PASS | 1 | GR 단계 완료 및 모든 검증 통과하여 정상적으로 인보이스 단계로 진행합니다. |
| invoice | MATCH_PASS | 20 | 인보이스 단계 완료되어 3-way 매칭 단계로 진행하여 지급 적합성 검증을 합니다. |
| payment | PROCESS_TRANSITION | 16 | 중복지급 의심 사항은 이미 은행 거래 및 전표 확인을 거쳐 해결되었으며, 모든 지급 조건이 충족되어 최종 지급 완료 단계로 진행합니다. |
|  | DOCS_COMPLETE | 4 | 중복지급 의심 사항은 이미 확인 및 검토되었고, 모든 지급 관련 서류가 완비되어 최종 지급 단계로 진행할 수 있으므로 지급 완료 단계로 진행합니다. |
| po | PROCESS_TRANSITION | 20 | 구매발주(PO) 단계 완료되어 공급업체 결제 단계로 진행합니다. |
| receiving | PROCESS_TRANSITION | 20 | 물품 수령 완료 및 검수 정상으로 확인되어, 물품대금 지급을 위한 GR 단계로 진행합니다. |
| request | FRAUD_HOLD | 20 | 중복지급 의심으로 인해 지급 보류 상태입니다. 은행 거래 및 전표 확인 후 진행해야 하므로 승인 검토 단계로 진행합니다. |
| vendor | PROCESS_TRANSITION | 20 | 공급업체 결제 단계 완료되어 물품 수령(receiving) 단계로 진행합니다. |