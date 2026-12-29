# Synthetic policy diagnosis

The December PDF only gives aggregate post-fix counts. Its 24 IDs cannot be inferred. This compares the local pre-change retrieval with the revised implementation, including regressions. Both runs use PostgreSQL, hashed_bow_384, no LLM. Rows without fixture facts test citation or refusal only. The evaluator accepts a parenthetical qualifier after an expected heading. The first baseline run used exact headings, so the two Hybrid cases below were rescored against the saved citations.

| Case | Expected document and section | Baseline failure and returned sections | Missing facts before | Revised result and returned sections | Missing facts now |
|---|---|---|---|---|---|
| hb-04 | 01-employee-handbook 2.2 Probation | Incomplete extract / 1.4 Probation and resignation, 2.2 Probation | extended | Pass | All present |
| hb-06 | 01-employee-handbook 6.3 Whistleblowing | Incomplete extract / 6.3 Whistleblowing, 5. Anti-bribery and fraud | integrity@nilebloom.example | Pass | All present |
| leave-01 | 02-leave-and-attendance 2.1 Entitlement | Incomplete extract / 4.4 Unpaid leave, 2.1 Entitlement | 24 working days | Pass | All present |
| leave-02 | 02-leave-and-attendance 2.1 Entitlement | Incomplete extract / 2.2 Carry-over, 2.1 Entitlement | 27 working days | Pass | All present |
| leave-05 | 02-leave-and-attendance 4.1 Parental leave | Incomplete extract / 4.1 Parental leave | 15 working days | Pass | All present |
| leave-07 | 02-leave-and-attendance 1.2 How to request leave | Wrong citation / 2.3 Payment instead of leave, 2.1 Entitlement | ten working days | Wrong citation / 2.3 Bonus on leaving, 2.1 Entitlement | ten working days |
| leave-08 | 02-leave-and-attendance 4.3 Marriage leave | Wrong citation / 2.3 Payment instead of leave | Five working days | Pass | All present |
| leave-09 | 02-leave-and-attendance 4.5 Public holidays | Incomplete extract / 4.5 Public holidays | following working day | Pass | All present |
| remote-04 | 03-remote-and-hybrid-work 3.1 Company equipment | Incomplete extract / 3.1 Company equipment, 2.4 Hotel limits | 250 USD | Pass | All present |
| remote-07 | 03-remote-and-hybrid-work 5. When hybrid does not work | Incomplete extract / 5. When hybrid does not work, 4.2 Compassionate and bereavement leave | eight weeks | Pass | All present |
| remote-08 | 03-remote-and-hybrid-work 1.2 Fully remote | Incomplete extract / 1.2 Fully remote | two days per quarter | Pass | All present |
| exp-01 | 04-expenses-and-travel 2.4 Hotel limits | Incomplete extract / 2.4 Hotel limits | 180 USD | Pass | All present |
| exp-04 | 04-expenses-and-travel 2.3 Flight class | Refused / rarest_term_absent | 9 hours, department head | Pass | All present |
| exp-05 | 04-expenses-and-travel 2.6 Ground transport | Refused / coverage_below_threshold | 0.35 USD per kilometre | Pass | All present |
| exp-06 | 04-expenses-and-travel 3.2 Training and courses | Wrong citation / 5.1 Learning budget, 5.1 Mental health | 500 USD | Pass | All present |
| exp-07 | 04-expenses-and-travel 2.1 Approval | Incomplete extract / 2.1 Approval | ten working days | Pass | All present |
| cond-01 | 05-code-of-conduct 3.3 Gifts and hospitality | Refused / coverage_below_threshold | 50 USD | Pass | All present |
| cond-02 | 05-code-of-conduct 3.2 Outside work | Incomplete extract / 3.1 Standard hours, 3.2 Outside work | eight hours per week | Pass | All present |
| cond-06 | 05-code-of-conduct 3.1 What to declare | Incomplete extract / 3.1 What to declare, 3.3 Gifts and hospitality | ten working days | Pass | All present |
| ben-05 | 06-benefits-and-insurance 5.1 Learning budget | Incomplete extract / 2.1 Cover, 5.1 Learning budget | 1,000 USD | Pass | All present |
| perf-04 | 07-performance-and-promotion 3.2 Process | Incomplete extract / 3.2 Process | 30 days | Pass | All present |
| perf-05 | 07-performance-and-promotion 4.1 Improvement plan | Incomplete extract / 4.1 Improvement plan, 4.3 Support | 30 to 90 days | Pass | All present |
| perf-07 | 07-performance-and-promotion 3.3 Outcomes | Incomplete extract / 3.3 Outcomes, 3.2 Process | two quarters | Pass | All present |
| griev-02 | 08-grievance-and-discipline 1.3 Investigation | Wrong citation / 2.5 Suspension | 20 working days | Pass | All present |
| griev-05 | 08-grievance-and-discipline 2.4 Meeting rights | Incomplete extract / 2.4 Meeting rights, 1.2 Formal stage | three working days | Pass | All present |
| griev-07 | 08-grievance-and-discipline 2.3 Gross misconduct | Incomplete extract / 2.3 Gross misconduct, 2.2 Stages | dismissal without notice | Pass | All present |
| res-02 | 09-resignation-and-offboarding 1.2 Notice periods | Wrong citation / 2.2 Probation | 30 days | Pass | All present |
| res-06 | 09-resignation-and-offboarding 1.3 Garden leave | Incomplete extract / 1.3 Garden leave, 2.1 What is paid | notice period | Pass | All present |
| priv-02 | 10-data-protection-and-privacy 2.2 Who can see what | Incomplete extract / 2.2 Who can see what, 1. Principles | recruiter | Pass | All present |
| priv-05 | 10-data-protection-and-privacy 5. Your rights | Wrong citation / 2.3 Retention, 3.2 Access | 30 days | Pass | All present |
| no-02 | Refuse | False answer / 3.3 Home office, 1.2 Formal stage | No fixture facts | Pass | No fixture facts |
| no-04 | Refuse | False answer / 2.2 Carry-over, 4.2 Vesting | No fixture facts | Pass | No fixture facts |
| no-10 | Refuse | False answer / 2.5 Meals and incidentals | No fixture facts | Pass | No fixture facts |
| no-12 | Refuse | False answer / 3.1 Client entertainment, 3.3 Home office | No fixture facts | Pass | No fixture facts |
| leave-en-1 | 02-leave-and-attendance 2.1 Entitlement | Wrong citation / 2.2 Carry-over, 2.3 Payment instead of leave | 21 working days, 24 working days | Pass | All present |
| leave-en-2 | 02-leave-and-attendance 2.1 Entitlement | Incomplete extract / 2.2 Carry-over, 2.1 Entitlement | working days | Pass | All present |
| leave-ar-1 | 02-leave-and-attendance 2.1 Entitlement | Incomplete extract / 2.2 Carry-over, 2.1 Entitlement | working days | Pass | All present |
| leave-ar-2 | 02-leave-and-attendance 2.1 Entitlement | Wrong citation / 4.4 Unpaid leave, 2.3 Payment instead of leave | working days | Pass | All present |
| remote-en-3 | 03-remote-and-hybrid-work 3.2 Home internet | Wrong citation / 4.2 Deductions and errors | No fixture facts | Pass | No fixture facts |
| conduct-en-1 | 05-code-of-conduct 3.3 Gifts and hospitality | Refused / coverage_below_threshold | No fixture facts | Pass | No fixture facts |
| conduct-ar-1 | 05-code-of-conduct 3.3 Gifts and hospitality | Wrong citation / 4.2 Sharing with third parties, 3.1 What to declare | No fixture facts | Pass | No fixture facts |
| resign-ar-1 | 09-resignation-and-offboarding 1.2 Notice periods | Wrong citation / 1.4 Probation and resignation, 1.3 Garden leave | No fixture facts | Pass | No fixture facts |
| resign-ar-3 | 09-resignation-and-offboarding 5. References | Refused / coverage_below_threshold | No fixture facts | Pass | No fixture facts |
| privacy-en-2 | 10-data-protection-and-privacy 3.2 Access | Pass | No fixture facts | Wrong citation / 1. Principles, 5. Your rights | No fixture facts |
| it-en-2 | 12-it-and-acceptable-use 3.2 Not allowed | Wrong citation / 3.1 Company equipment, 2.1 Primary location | No fixture facts | Pass | No fixture facts |
| it-ar-2 | 12-it-and-acceptable-use 3.2 Not allowed | Refused / coverage_below_threshold | No fixture facts | Pass | No fixture facts |

## Remaining errors

- leave-07 asks for timing. The stemmer collapses leave and leaving, and notice also matches termination rules. The request paragraph says before rather than notice. Test phrase proximity and timing intent against independent examples.
- privacy-en-2 regressed. General principles and rights repeat see and data, while employee appears in the parent heading of Access. Evaluate heading and verb relationships against new authorization questions. The fixture has no fact to check.

A match is a fixture score only. Two extracted blocks can contain irrelevant context. No translation, independent holdout or E5 validation is implied.
