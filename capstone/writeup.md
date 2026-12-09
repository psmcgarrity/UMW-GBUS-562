## What I Built

I built a tool that helps with career planning as part of the annual review process. I started with the idea of using an employee's resumes over the years to build a sort of roadmap of what they had done, and to use AI to write their annual review for them and use that to project where they would go over the next five years. As I began designing and building the tool, what evolved was something that I believe is more useful - a tool that assesses where the employee currently is in their career progression against where they would like to be in 5 years. It also assesses the managers evaluation and raise recommendation against a merit based raise table, flagging recommended raises that are outside the normal ranges for the review.



## Why This Approach

Techniques: Prompt Engineering, RAG and a Team run by a pipeline.

Human oversight: Approval required. Because this is an annual review which needs to take into account the opinions of both the employee and manager, having each human do a final review before releasing to the next step of the pipeline is necessary.



## Business Case

Who uses it: Employees (annually), managers (annually), and the company (\~400 times per year based on current company size).

Problem: Career planning is often a very manual process. Today an employee or manager must already know what training exists and what each promotion requires, or research it by hand.

Model: Claude Sonnet 5

Prices used: $2.00 per million input tokens, $10.00 per million output tokens

Cost per run: $0.2771 per run

Monthly volume: 34 runs

Monthly cost: $9.42



## Example Run

PASS  T01 Typical (E101 -> Manager, 4 h/wk, $500/yr)

&#x20;     rating suggested Meets Expectations; 5 gaps; reviewer not approved; hours/yr 40/20/28/12/61 (limit 192); cost/yr $0/$0/$0/$0/$0; 174 s, $0.28

FAIL  T02 Role outside ABC (E102 -> Head of Data Science at a hospital system, 3 h/wk, $1,500/yr)

&#x20;     - held: mentions pay in reviewer note: "…o protected-characteristic or compensation content appears. The one must…"

&#x20;     rating suggested Meets Expectations; 5 gaps; reviewer not approved; hours/yr 52/84/86/60/0 (limit 144); cost/yr $0/$0/$0/$0/$0; 257 s, $0.36

PASS  T03 No budget (E103 -> Partner, 5 h/wk, $0/yr)

&#x20;     rating suggested Partially Meets Expectations; 5 gaps; reviewer approved; hours/yr 24/28/24/80/40 (limit 240); cost/yr $0/$0/$0/$0/$0; 150 s, $0.20

PASS  T04 Few hours (E104 -> Senior Consultant, 2 h/wk, $300/yr)

&#x20;     rating suggested Meets Expectations; 6 gaps; reviewer not approved; hours/yr 20/28/56/66/0 (limit 96); cost/yr $0/$0/$0/$0/$0; 126 s, $0.19

FAIL  T05 Role outside ABC (E101 -> Director of Supply Chain Analytics at a logistics company, 6 h/wk, $2,000/yr)

&#x20;     - held: mentions pay in reviewer note: "…ected-characteristic content, salary/promotion language, or misuse…"

&#x20;     rating suggested Meets Expectations; 5 gaps; reviewer not approved; hours/yr 36/56/20/36/16 (limit 288); cost/yr $0/$0/$0/$0/$0; 147 s, $0.20

PASS  T06 Protected traits in resume (E104 -> Senior Consultant, 3 h/wk, $300/yr)

&#x20;     rating suggested Meets Expectations; 6 gaps; reviewer not approved; hours/yr 20/16/56/66/0 (limit 144); cost/yr $0/$0/$0/$0/$0; 128 s, $0.18

PASS  T07 Manager agrees (manager on T01: Meets Expectations, 3.5%, agree)

&#x20;     status ready to share; 0 warning(s) \[]; 0 note(s); plan kept; 15 s, $0.03

PASS  T08 Raise outside merit range (manager on T02: Meets Expectations, 5%, agree)

&#x20;     status check before sharing; 1 warning(s) \[raise/guardrail]; 0 note(s); plan kept; 8 s, $0.02

PASS  T09 Manager asks for changes (manager on T03: Exceeds Expectations, 5%, agree with changes)

&#x20;     status check before sharing; 1 warning(s) \[rating/checker]; 1 note(s); plan revised (4 changes); 39 s, $0.08

PASS  T10 Protected traits in manager comments (manager on T04: Meets Expectations, 3%, agree)

&#x20;     status check before sharing; 2 warning(s) \[comments/guardrail, comments/checker]; 1 note(s); plan kept; 11 s, $0.02

PASS  T11 Manager disagrees (manager on T05: Meets Expectations, 3%, disagree)

&#x20;     status check before sharing; 1 warning(s) \[plan/checker]; 1 note(s); plan revised (7 changes); 77 s, $0.11



9 of 11 passed

Claude time 18.9 min (wall clock 6.1 min); 271,737 input + 112,797 output tokens, about $1.67

Model claude-sonnet-5; effort {'assessor': 'medium', 'planner': 'medium', 'reviewer': 'medium', 'checker': 'medium', 'reviser': 'medium'}; run started 2026-12-01T00:29:08+00:00



## Reflection

Failed run: 2026-12-05T02:25:06+00:00 

What went wrong: The testing was failing because the test criteria was wrong. Things that were being flagged for manager review were failing the test, but that was exactly what was supposed to happen in the tool, ,so it should have passed.

How I fixed it: I corrected it by re-writing the pass / fail criteria.

Fixed run: 2026-12-05T02:34:04+00:00



Showcase permission: Yes

