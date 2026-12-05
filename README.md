# UMW-GBUS-562
Repository for GBUS 562 (AI Language Models)

## About

This repository contains coursework and materials from GBUS 562: AI Language Models at the University of Mary Washington. Content is organized into weekly folders, so each week's work is easy to find.

## Weekly Work

1. [week-01](week-01/): two browser-based strategy games, each built as a single HTML page.
   - **Connect Four**: play against a computer opponent at three difficulty levels, or take turns with a friend in two-player mode.
   - **Oxono**: move the X and O totems and place matching pieces to line up four of your colour or four of one symbol, against a computer opponent at three difficulty levels.
2. [week-02](week-02/): a Prompt Lab web app for testing prompts against Claude, built with Claude Code.
3. [week-03](week-03/): a RAG tool that answers questions from any folder of documents, built with Claude Code.
   - Defaults to Copperline Manufacturing's finance documents; `--docs` points it at another folder (each folder gets its own git-ignored Chroma database), and `--save` writes the retrieved chunks and answer to a text file.
   - Tested on Larkfield credit union documents; the test runs are in `week-03/runs/` and the results are in [writeup.md](week-03/writeup.md).
4. [week-04](week-04/): an AI agent that prepares replies to HR emails using tools from an MCP server, built with Claude Code.
5. [week-05](week-05/): a team of AI agents that prepares any company's response to supplier emails, built with Claude Code.
   - A supply analyst (using MCP data tools), a supplier-reply writer, a customer-notice writer and a reviewer, run by two coordinators: a fixed pipeline and an orchestrator agent.
   - Defaults to Brookfield Bikes; `--org` points it at another company folder (five CSV files, `supplier-emails/` and `prompts/`). Column names are worked out from each CSV's header row, and each company's drafts are saved in their own folder under `week-05/drafts/`.
   - Tested on three Brookfield Bikes and four Copperline Coffee Machines supplier emails, each through both coordinators; the test runs are in `week-05/runs/`.
6. [week-06](week-06/): evaluations and guardrails for Claude-powered tools, built with Claude Code.
   - **Alder Creek service desk assistant**: answers heating and cooling service requests as JSON, with code guardrails (safety requests never reach Claude; replies with off-guide prices, bookings, clock times or warranty promises are held for a person) and an evaluation of its test cases.
   - **Capstone review tool evaluation**: six fictional ABC Consulting test employees (E201–E206), and an evaluation program that runs each case through the [capstone](capstone/) annual review tool, decides PASS or FAIL in code and asks for a human judgment on "flag" cases.
   - Added a guardrail so an employee can't prompt for a specific raise; the evaluation went from 2 of 6 to 3 of 6. The runs are in `week-06/runs/`, and the prompts and results are in [prompts.md](week-06/prompts.md) and [writeup.md](week-06/writeup.md).
7. [week-07](week-07/): model comparisons on cost, speed and quality, built with Claude Code.
   - **Ridgeway order reader**: reads emailed restaurant-supply orders into catalog order lines as JSON, and a comparison program that grades its eight test orders in code on Claude Sonnet 5 and Claude Haiku 5.5.
   - **Capstone model comparison**: runs the week-06 test cases through the [capstone](capstone/) review tool on Claude Sonnet 5, then Claude Haiku 5.5, decides PASS or FAIL the week-06 way, logs every case to `week-07/runs/compare.jsonl`, and reports cases passed, cost per review (from `prices.csv`) and seconds per review.
   - Both models passed 6 of 6 on the latest test cases; Haiku 5.5 cost about $0.016 a review against $0.28 for Sonnet 5. The prompts and results are in [prompts.md](week-07/prompts.md) and [writeup.md](week-07/writeup.md).
8. [capstone](capstone/): an annual review tool for ABC Consulting, a fictional management consulting company, built with Claude Code.
   - A local web page with two tabs. Employees update their resume and self-assessment, name the role they want in five years and their training time and budget, then generate a draft review packet with a five-year plan. Managers fill in a short form and finalize the checked review, which includes a pay increase.
   - Uses prompt engineering, RAG over the company's documents, and a team of agents (assessor, planner, reviewer, reviser and checker), with code guardrails and approval from both the employee and the manager.
   - An evaluation program, `evaluate.py`, runs the test cases in `test-cases.csv`; the runs are in `capstone/runs/`.
