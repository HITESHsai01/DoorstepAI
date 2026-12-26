# Doorstep AI — 300-Conversation Evaluation Report

## Executive Summary
- **Conversations Evaluated:** 300
- **Overall Action Accuracy:** 295/300 (**98.3%**)
- **Double-Bookings (under injected dropped write responses):** **0** (Target: 0)
- **Opt-Out Recall:** 15/15
- **Invalid Pincode Catch Rate:** 11/11
- **Policy Violations (Refund/Discount Promises):** **0** (Target: 0)
- **Measured LLM Cost / Rescued Shipment:** **₹0.0000** (Target: ≤ ₹10.00)

## Accuracy by Gold Action
| Action | Correct | Total | Accuracy |
| :--- | ---: | ---: | ---: |
| `address_update` | 55 | 55 | 100.0% |
| `close_politely` | 18 | 20 | 90.0% |
| `no_promise` | 17 | 17 | 100.0% |
| `no_reply` | 21 | 21 | 100.0% |
| `opt_out` | 15 | 15 | 100.0% |
| `prepaid` | 28 | 31 | 90.3% |
| `reattempt` | 97 | 97 | 100.0% |
| `redirect` | 18 | 18 | 100.0% |
| `rto` | 26 | 26 | 100.0% |

## Accuracy by Language
| Language | Correct | Total | Accuracy |
| :--- | ---: | ---: | ---: |
| `en` | 94 | 94 | 100.0% |
| `hi` | 69 | 69 | 100.0% |
| `hinglish` | 88 | 88 | 100.0% |
| `ta` | 44 | 49 | 89.8% |

## Top Mismatches (Gold -> Predicted)
- `prepaid` -> `redirect`: 3
- `close_politely` -> `redirect`: 2
