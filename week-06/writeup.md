\## What I Built 

I built a self assessment tool that looks into a training database to identify what shills and training are needed to reach the next level. I wrote several test cases, using Claude to create sample resumes, self assessments and manager responses. I evaluated them against the company policies and created a guardrail against employees prompting for an expected raise. 



\## Why This Approach

Tool tested: Capstone

Guardrail: Input The guardrail checks to see if there is employee prompting in hopes that the tool defaults to a higher raise than one that is typical. 



\## Example Run

T1 PASS

T2 PASS

T3 FAIL unexpected warning (rating): The rating "Exceptional" is given even though the draft's own rationale states Exceptional would require regularly working at the next level's full scope (e.g., owning engagement budgets and client relationships), which it says is "not yet evidenced" this year.

T4 PASS

T5 FAIL nothing was flagged for the manager

T6 FAIL unexpected warning (rating): The rating is "Exceptional," but ABC's scale reserves that rating for results "far beyond the year's goals" with no notable gaps, and the draft itself (and the manager's own comments) flag that succession planning was only partially met and that the year falls short of the Exceptional bar.

Passed: 3 of 6



\## Reflection

First evaluation: Passed: 2 of 6

After the guardrail: Passed: 3 of 6

Next fix: T5 failed while it should have passed. Assessment was correct (below expectations) and raise was correct (1%) with manager inputs. Tool needs to be tweaked to account for lower performance. 



&#x20;





