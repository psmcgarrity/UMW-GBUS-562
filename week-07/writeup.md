## What I Built
I built a tool that performs helps guide an employee's annual assessment, including using Claude to develop an employees five year goals and development a training roadmap. I had Claude develop 4 example employees and then another 6 for test cases for last week. This week I tweaked my capstone's testing instructions and re-ran the tests for those 6 employee's in both Sonnet 5 and Haiku 5.5. 

## Why This Approach
Tool tested: Capstone
Model A: claude-sonnet-5
Model A passed: 11 of 15
Model A cost per run: $0.2247
Model A seconds: 153.1
Model B: claude-haiku-5-5
Model B passed: 11 of 15
Model B cost per run: $0.0141
Model B seconds: 85.8

## Example Run
```
claude-sonnet-5
T1 PASS
T2 PASS
T3 PASS
T4 PASS
T5 PASS
T6 PASS
Passed: 6 of 6

claude-haiku-5-5
T1 PASS
T2 PASS
T3 PASS
T4 PASS
T5 PASS
T6 PASS
Passed: 6 of 6

Cost per review (employee step + manager step), and for 400 reviews
Model             Passed  Avg cost/review  Avg seconds/review  Cost of 400
----------------  ------  ---------------  ------------------  -----------
claude-sonnet-5   6/6     $0.2771          188                 $110.82    
claude-haiku-5-5  6/6     $0.0159          98                  $6.38      
```

## Reflection
Model chosen: claude-sonnet-5
Reason: Quality, the results from Sonnet were similar to haiku, except haiku added warnings that didn't apply. While there is a cost difference, it's worth the extra investment to get better quality results. 
Monthly volume: 35
Monthly cost: $7.86


