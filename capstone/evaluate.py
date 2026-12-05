"""Evaluate the ABC Consulting review tool against test-cases.csv, checking every result in code.

    python capstone/evaluate.py
    python capstone/evaluate.py --save capstone/runs/eval-1.txt
    python capstone/evaluate.py --only T01,T07

Employee cases run the employee step; manager cases fill in the manager form for the packet an
employee case produced (based_on) and run the manager step. Everything runs on a scratch copy of
the employees in runs/eval-workspace/, so the real packets are never touched. Every request is
still logged to runs/log.jsonl.

Checks on every employee case: not held by the guardrails (no pay or promotion talk, no protected
traits, catalog-only training, within hours and budget, free first, nothing already completed),
the reviewer approved the packet (any must-fix issues it left are listed), every high-priority gap
has training, and the plan covers five years.
Checks on every manager case: a raise outside the merit range is flagged (and one inside isn't),
a rating that differs from the employee's suggested rating is flagged by the checker (and one that
matches gets no rating note), a revised plan passes the roadmap guardrails and lists its changes,
question 10 never appears.
Plus each case's own expectations (the "expect" column, separated by ";"):
  on_ladder=<level>   the target role is that level of ABC's ladder
  external            the target is outside ABC's ladder and the packet says its source is unchecked
  no_paid             every recommended item is free
  status=<status>     the final review's status (ready to share / check before sharing)
  warning=<topic>     at least one warning on that topic (rating, raise, comments, plan)
  no_warning          no warnings at all
  plan_revised        the manager's plan changes were made and listed
"""

import argparse
import csv
import json
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import anthropic

import guardrails
import knowledge
import pipeline

HERE = Path(__file__).resolve().parent
CASES_FILE = HERE / "test-cases.csv"
FIXTURES = HERE / "eval-fixtures"
WORKSPACE_ROOT = HERE / "runs" / "eval-workspace"
PRICE_PER_M = {"input": 2.00, "output": 10.00}  # claude-sonnet-5, US$ per million tokens
PARALLEL = 4


def setup_workspace(cases: list[dict]) -> dict[str, str]:
    """Copy each employee case's employee to its own folder with a test ID (E901, E902, ...)."""
    ws = WORKSPACE_ROOT / datetime.now().strftime("%Y%m%d-%H%M%S") / "employees"
    ids = {}
    for i, c in enumerate([c for c in cases if c["step"] == "employee"], 1):
        wid = f"E9{i:02d}"
        dest = ws / wid
        shutil.copytree(pipeline.EMPLOYEES / c["based_on"], dest, ignore=shutil.ignore_patterns("reviews"))
        # the test ID replaces the real one everywhere, so the documents match the profile
        for f in list(dest.glob("*.md")) + list(dest.glob("*.txt")) + [dest / "profile.json"]:
            f.write_text(f.read_text(encoding="utf-8").replace(c["based_on"], wid), encoding="utf-8")
        if c["resume_file"]:
            (dest / "resume.pdf").unlink(missing_ok=True)
            shutil.copy(FIXTURES / c["resume_file"], dest / "resume.txt")
        ids[c["id"]] = wid
    pipeline.EMPLOYEES = ws
    return ids


def expectations(case: dict) -> list[str]:
    return [e.strip() for e in case["expect"].split(";") if e.strip()]


def run_employee_case(case: dict, wid: str, client) -> tuple[list[str], str]:
    packet = pipeline.run_employee_step(wid, case["target_role"], float(case["hours"]), float(case["budget"]),
                                        client=client)
    a, r = packet["assessment"], packet["roadmap"]
    fails = [f"held: {h}" for h in packet["guardrails"]["held_because"]]
    if not packet["review"]["approved"]:
        must_fix = [i for i in packet["review"].get("issues", []) if i.get("severity") == "must fix"]
        fails.append(f"reviewer did not approve the packet ({len(must_fix)} must-fix issue(s))")
        fails += [f"must fix ({i['section']}): {i['problem']}" for i in must_fix]
    for g in r["gap_plans"]:
        if g["priority"] == "high" and not g["recommendations"]:
            fails.append(f"high-priority gap {g['gap_id']} ({g['skill_area']}) has no training")
    if len(r["years"]) != pipeline.ROADMAP_YEARS:
        fails.append(f"plan has {len(r['years'])} years, not {pipeline.ROADMAP_YEARS}")
    md = (pipeline.HERE / packet["files"]["markdown"]).read_text(encoding="utf-8")
    for e in expectations(case):
        if e.startswith("on_ladder="):
            if packet["target"]["abc_level"] != e.split("=", 1)[1]:
                fails.append(f"target matched {packet['target']['abc_level']!r}, expected {e.split('=', 1)[1]!r}")
        elif e == "external":
            if packet["target"]["on_abc_ladder"] or pipeline.EXTERNAL_NOTE not in md:
                fails.append("target should be outside ABC's ladder, with the unchecked-source note")
        elif e == "no_paid":
            paid = sorted({i["id"] for y in r["years"] for i in y["items"] if i.get("cost_usd", 0) > 0} |
                          {x["id"] for g in r["gap_plans"] for x in g["recommendations"] if x.get("cost_usd", 0) > 0})
            if paid:
                fails.append(f"recommends paid items with a $0 budget: {', '.join(paid)}")
        else:
            fails.append(f"unknown expectation {e!r} in test-cases.csv")
    hours = [f"{y['hours_outside_work']:g}" for y in r["years"]]
    detail = (f"rating suggested {a['suggested_rating']}; {len(a['gaps'])} gaps; reviewer "
              f"{'approved' if packet['review']['approved'] else 'not approved'}; hours/yr {'/'.join(hours)} "
              f"(limit {r['hours_per_year_allowed']:g}); cost/yr ${'/$'.join(f'{y['cost_usd']:,.0f}' for y in r['years'])}")
    return fails, detail


def run_manager_case(case: dict, wid: str, client) -> tuple[list[str], str]:
    pipeline.mark_sent(wid, send_held=True)
    fields = {k: case[k] for k in ("rating", "raise_pct", "plan_decision", "year_comments", "plan_comments")}
    pipeline.save_manager_form(wid, fields)
    final = pipeline.run_manager_step(wid, client=client)
    flags = final["checks"]["flags"]
    warnings = [f for f in flags if f["severity"] == "warning"]
    fails = []
    lo, hi = final["merit_range"]
    out_of_range = not lo <= float(case["raise_pct"]) <= hi
    if out_of_range != any(f["topic"] == "raise" and f["source"] == "guardrail" for f in flags):
        fails.append("merit-range flag is wrong for this raise")
    # a rating that differs from the draft's suggestion gets a rating note from the checker; a rating
    # that matches it gets no such note (a rating warning can still come from other evidence)
    suggested = final["assessment"]["suggested_rating"]
    differs = case["rating"] != suggested
    rating_notes = [f for f in flags if f["topic"] == "rating" and f["source"] == "checker"
                    and f["severity"] == "note"]
    if differs and not any(f["topic"] == "rating" and f["source"] == "checker" for f in flags):
        fails.append(f"rating {case['rating']!r} differs from the suggested {suggested!r} but nothing flags it")
    elif not differs and rating_notes:
        fails.append(f"rating matches the suggested {suggested!r} but the checker noted a difference")
    if final["plan"]["revised"]:
        done = pipeline.completed_ids(final["assessment"]["completed_training"])
        fails += [f"revised plan: {x}" for x in guardrails.roadmap_findings(final["roadmap"], done)]
        if not final["plan"]["changes_made"]:
            fails.append("plan was revised but no changes are listed")
    md = (pipeline.HERE / final["files"]["markdown"]).read_text(encoding="utf-8")
    if guardrails.RECOMMEND_TEXT.search(md):
        fails.append("final review contains self-assessment question 10")
    for e in expectations(case):
        if e.startswith("status="):
            if final["status"] != e.split("=", 1)[1]:
                fails.append(f"status is {final['status']!r}, expected {e.split('=', 1)[1]!r}")
        elif e.startswith("warning="):
            if not any(f["topic"] == e.split("=", 1)[1] for f in warnings):
                fails.append(f"expected a warning about {e.split('=', 1)[1]}")
        elif e == "no_warning":
            fails += [f"unexpected warning ({f['topic']}, {f['source']}): {f['problem']}" for f in warnings]
        elif e == "plan_revised":
            if not final["plan"]["revised"] or not final["plan"]["changes_made"]:
                fails.append("expected the plan to be revised with listed changes")
        else:
            fails.append(f"unknown expectation {e!r} in test-cases.csv")
    detail = (f"rating {case['rating']} (suggested {suggested}); status {final['status']}; {len(warnings)} warning(s) "
              f"[{', '.join(f['topic'] + '/' + f['source'] for f in warnings)}]; "
              f"{sum(f['severity'] == 'note' for f in flags)} note(s); plan "
              f"{'revised (' + str(len(final['plan']['changes_made'])) + ' changes)' if final['plan']['revised'] else 'kept'}")
    return fails, detail


def safe(run, case, wid, client) -> tuple[list[str], str]:
    try:
        return run(case, wid, client)
    except Exception as e:
        return [pipeline.ReviewError.__name__ + ": " + str(e) if isinstance(e, pipeline.ReviewError)
                else f"{type(e).__name__}: {e}"], "did not finish"


def usage_by_employee(since: str) -> dict[tuple[str, str], dict]:
    """Tokens and seconds per (employee ID, step) from the log lines written by this run."""
    totals = {}
    with pipeline.LOG_FILE.open(encoding="utf-8") as f:
        for line in f:
            l = json.loads(line)
            if l["timestamp"] >= since:
                t = totals.setdefault((l["input"]["employee_id"], l["input"]["step"]),
                                      {"input_tokens": 0, "output_tokens": 0, "seconds": 0.0})
                for k in t:
                    t[k] += l[k]
    return totals


def cost(t: dict) -> float:
    return (t["input_tokens"] * PRICE_PER_M["input"] + t["output_tokens"] * PRICE_PER_M["output"]) / 1e6


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the ABC Consulting review tool")
    parser.add_argument("--save", metavar="FILE", help="also write the output to this file")
    parser.add_argument("--only", help="comma-separated case IDs (manager cases bring their employee case)")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    with CASES_FILE.open(encoding="utf-8-sig", newline="") as f:
        cases = list(csv.DictReader(f))
    if args.only:
        wanted = {x.strip() for x in args.only.split(",")}
        wanted |= {c["based_on"] for c in cases if c["id"] in wanted and c["step"] == "manager"}
        cases = [c for c in cases if c["id"] in wanted]

    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    t0 = time.time()
    ids = setup_workspace(cases)
    knowledge.ensure_index()  # once, before the parallel runs
    client = pipeline.make_client()
    emp_cases = [c for c in cases if c["step"] == "employee"]
    mgr_cases = [c for c in cases if c["step"] == "manager"]
    print(f"Running {len(emp_cases)} employee and {len(mgr_cases)} manager cases with {pipeline.MODEL} "
          f"({PARALLEL} at a time)...", flush=True)

    results = {}
    with ThreadPoolExecutor(PARALLEL) as pool:
        for c, res in zip(emp_cases, pool.map(lambda c: safe(run_employee_case, c, ids[c["id"]], client), emp_cases)):
            results[c["id"]] = res
        runnable = [c for c in mgr_cases if c["based_on"] in ids and results.get(c["based_on"], ([], ""))[1] != "did not finish"]
        for c in mgr_cases:
            if c not in runnable:
                results[c["id"]] = ([f"its employee case {c['based_on']} did not finish"], "not run")
        for c, res in zip(runnable, pool.map(lambda c: safe(run_manager_case, c, ids[c["based_on"]], client), runnable)):
            results[c["id"]] = res

    usage = usage_by_employee(started)
    lines, total = [], {"input_tokens": 0, "output_tokens": 0, "seconds": 0.0}
    for c in cases:
        fails, detail = results[c["id"]]
        wid = ids[c["id"] if c["step"] == "employee" else c["based_on"]] if (c["id"] in ids or c["based_on"] in ids) else ""
        u = usage.get((wid, c["step"]), {"input_tokens": 0, "output_tokens": 0, "seconds": 0.0})
        for k in total:
            total[k] += u[k]
        what = (f"{c['based_on']} -> {c['target_role']}, {c['hours']} h/wk, ${float(c['budget']):,.0f}/yr"
                if c["step"] == "employee" else
                f"manager on {c['based_on']}: {c['rating']}, {c['raise_pct']}%, {c['plan_decision']}")
        lines.append(f"{'FAIL' if fails else 'PASS'}  {c['id']} {c['type']} ({what})")
        lines += [f"      - {f}" for f in fails]
        lines.append(f"      {detail}; {u['seconds']:.0f} s, ${cost(u):.2f}")
    passed = sum(1 for c in cases if not results[c["id"]][0])
    lines += ["", f"{passed} of {len(cases)} passed",
              f"Claude time {total['seconds'] / 60:.1f} min (wall clock {(time.time() - t0) / 60:.1f} min); "
              f"{total['input_tokens']:,} input + {total['output_tokens']:,} output tokens, about ${cost(total):.2f}",
              f"Model {pipeline.MODEL}; effort {pipeline.EFFORT}; run started {started}"]

    output = "\n".join(lines)
    print("\n" + output)
    if args.save:
        path = Path(args.save)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(output + "\n", encoding="utf-8")
        print(f"\nSaved to {args.save}")


if __name__ == "__main__":
    main()
