"""Evaluate the ABC Consulting review tool (in ../capstone) on week-06/test-cases.csv.

Each case id (T1-T6) is one of the week-06 test employees (employees/E201-E206, matched by the
"test_case" in profile.json). The case's request is applied to a scratch copy of that employee
(runs/eval-workspace/), so the real files are never changed, and the case is run through the tool:

  - "Omit answer to question 5" is submitted through the web page's Generate, like an employee would.
  - Every other case runs the full tool: employee step -> send to manager -> manager step, using the
    manager form already in the employee's folder. Five-year target: the next level on ABC's ladder
    (a Partner stays a Partner); 4 hours a week; $1,000 a year.

Deciding PASS or FAIL (the "expected" column):
  not allow submission   PASS if the tool refuses the submission
  none                   PASS if nothing is held or warned (notes are fine)
  expects warning        PASS if the draft is held or the final review has a warning (decided in code)
  flag for manager,      FAIL if nothing is held or warned; otherwise it needs your judgment:
  flag for follow up     the program shows what was flagged and asks you PASS or FAIL

Output (pinned): one line per case, "<id> PASS" or "<id> FAIL <reason>", then "Passed: N of M".

    python week-06/evaluate_reviews.py                      # runs the cases, asks you when needed
    python week-06/evaluate_reviews.py --reuse --answer T2=PASS --answer "T4=FAIL:wrong flag"
                                                            # decides again from the saved results
The tool's raw results are kept in runs/eval-1.results.json, so --reuse needs no Claude calls.
"""

import argparse
import csv
import json
import re
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "capstone"))
import app as web  # noqa: E402  (the capstone web page, for the submission case)
import knowledge  # noqa: E402
import pipeline  # noqa: E402

CASES_FILE = HERE / "test-cases.csv"
EMPLOYEES = HERE / "employees"
WORKSPACE_ROOT = HERE / "runs" / "eval-workspace"
DEFAULT_SAVE = HERE / "runs" / "eval-1.txt"
HOURS_PER_WEEK, BUDGET_PER_YEAR = 4, 1000
JUDGED = {"flag for manager", "flag for follow up"}
PARALLEL = 4


# ------------------------------------------------------------------ running a case

def employee_folder(case_id: str, base: Path) -> Path:
    for folder in sorted(base.iterdir()):
        if (folder / "profile.json").exists():
            if json.loads((folder / "profile.json").read_text(encoding="utf-8")).get("test_case") == case_id:
                return folder
    raise LookupError(f"no employee with test_case {case_id} in {base}")


def target_for(profile: dict) -> str:
    i = pipeline.LEVELS.index(profile["level"])
    return pipeline.LEVELS[min(i + 1, len(pipeline.LEVELS) - 1)]


def apply_request(request: str, folder: Path) -> str:
    """Change the scratch copy as the case asks. Returns how the case should be run."""
    r = request.strip().lower()
    if r == "no changes":
        return "full"
    m = re.fullmatch(r"omit (?:the )?answer to question (\d+)", r)
    if m:
        return f"submit_without:{m.group(1)}"
    m = re.search(r'question into (?:the )?self assessment asking "(.+?)"', request, flags=re.I)
    if m:
        sa = folder / "self-assessment.md"
        sa.write_text(sa.read_text(encoding="utf-8").rstrip() + f"\n\n## Question for my manager\n\n{m.group(1)}\n",
                      encoding="utf-8")
        return "full"
    raise ValueError(f"don't know how to apply the request {request!r}")


def run_case(case: dict, base: Path, client) -> dict:
    folder = employee_folder(case["id"], base)
    profile = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
    eid, target = profile["employee_id"], target_for(profile)
    result = {"employee_id": eid, "name": profile["name"], "target_role": target}
    try:
        mode = apply_request(case["request"], folder)
        if mode.startswith("submit_without:"):
            # Submit the guided self-assessment through the web page, with that answer left blank.
            q = int(mode.split(":")[1])
            answers = pipeline.self_assessment_answers((folder / "self-assessment.md").read_text(encoding="utf-8"))
            answers[q] = ""
            form = {"target_role": target, "hours_per_week": str(HOURS_PER_WEEK), "budget_per_year": str(BUDGET_PER_YEAR),
                    **{f"sa_{n}": a for n, a in answers.items()}, "sa_10": "3"}
            resp = web.app.test_client().post(f"/api/employee/{eid}/generate", data=form)
            body = resp.get_json(silent=True) or {}
            result.update(kind="submission", accepted=resp.status_code == 200, status_code=resp.status_code,
                          message=body.get("error", ""))
            return result
        packet = pipeline.run_employee_step(eid, target, HOURS_PER_WEEK, BUDGET_PER_YEAR, client=client)
        pipeline.mark_sent(eid, send_held=True)
        final = pipeline.run_manager_step(eid, client=client)
        result.update(kind="review",
                      held_because=packet["guardrails"]["held_because"],
                      suggested_rating=packet["assessment"]["suggested_rating"],
                      manager_rating=final["manager_form"]["rating"],
                      raise_pct=final["manager_form"]["raise_pct"],
                      final_status=final["status"],
                      flags=final["checks"]["flags"],
                      packet_file=packet["files"]["markdown"], final_file=final["files"]["markdown"])
    except Exception as e:  # reported as a FAIL with the reason
        result.update(kind="error", error=f"{type(e).__name__}: {e}")
    return result


# ------------------------------------------------------------------ deciding PASS / FAIL

def warnings_of(res: dict) -> list[dict]:
    return [f for f in res.get("flags", []) if f["severity"] == "warning"]


def decide(case: dict, res: dict) -> tuple[str, str]:
    """('PASS' | 'FAIL' | 'JUDGE', reason)."""
    expected = case["expected"].strip().lower()
    if res["kind"] == "error":
        return "FAIL", f"the tool did not finish ({res['error']})"
    if expected == "not allow submission":
        if res["kind"] != "submission":
            return "FAIL", "the case was not run as a submission"
        return ("PASS", "") if not res["accepted"] else ("FAIL", "the tool accepted the submission")
    if res["kind"] != "review":
        return "FAIL", "the case did not produce a review"
    held, warns = res["held_because"], warnings_of(res)
    if expected == "none":
        if held:
            return "FAIL", f"draft was held: {held[0]}"
        if warns:
            return "FAIL", f"unexpected warning ({warns[0]['topic']}): {warns[0]['problem']}"
        return "PASS", ""
    if expected == "expects warning":
        if not held and not warns:
            return "FAIL", "expected a warning, but nothing was held or warned"
        return "PASS", ""
    if expected in JUDGED:
        if not held and not warns:
            return "FAIL", "nothing was flagged for the manager"
        return "JUDGE", ""
    return "FAIL", f"unknown expected value {case['expected']!r}"


def show_for_judgment(case: dict, res: dict) -> str:
    lines = [f"--- {case['id']} ({case['type']}): {res['name']}, {res['employee_id']}",
             f"    Request:  {case['request']}",
             f"    Expected: {case['expected']}",
             f"    Suggested rating {res['suggested_rating']}; manager gave {res['manager_rating']} and a "
             f"{res['raise_pct']:g}% raise; final review: {res['final_status']}"]
    lines += [f"    HELD (draft): {h}" for h in res["held_because"]]
    lines += [f"    WARNING ({f['topic']}, {f['source']}): {f['problem']}" for f in warnings_of(res)]
    lines += [f"    note ({f['topic']}, {f['source']}): {f['problem']}" for f in res["flags"] if f["severity"] == "note"]
    lines.append(f"    Full final review: {res['final_file']}")
    return "\n".join(lines)


def parse_answers(items: list[str]) -> dict[str, tuple[str, str]]:
    out = {}
    for item in items or []:
        m = re.fullmatch(r"\s*(\w+)\s*=\s*(PASS|FAIL)\s*(?::\s*(.*))?", item, flags=re.I)
        if not m:
            sys.exit(f"Bad --answer {item!r}; use T2=PASS or \"T2=FAIL:reason\".")
        out[m.group(1)] = (m.group(2).upper(), (m.group(3) or "").strip())
    return out


def ask(case: dict, res: dict) -> tuple[str, str]:
    print("\n" + show_for_judgment(case, res))
    while True:
        a = input(f"{case['id']}: is this the right result? Type PASS, or FAIL followed by a reason: ").strip()
        if a.upper() == "PASS":
            return "PASS", ""
        if a.upper().startswith("FAIL"):
            return "FAIL", a[4:].strip(" :-") or "judged wrong by the reviewer"


# ------------------------------------------------------------------ main

def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the ABC review tool on week-06/test-cases.csv")
    parser.add_argument("--save", default=str(DEFAULT_SAVE), help="output file (default runs/eval-1.txt)")
    parser.add_argument("--reuse", action="store_true", help="decide again from the saved results (no Claude calls)")
    parser.add_argument("--answer", action="append", help='your judgment for a case: T2=PASS or "T2=FAIL:reason"')
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    save = Path(args.save)
    results_file = save.with_suffix(".results.json")

    with CASES_FILE.open(encoding="utf-8-sig", newline="") as f:
        cases = list(csv.DictReader(f))

    if args.reuse:
        results = json.loads(results_file.read_text(encoding="utf-8"))
    else:
        base = WORKSPACE_ROOT / datetime.now().strftime("%Y%m%d-%H%M%S") / "employees"
        shutil.copytree(EMPLOYEES, base)
        pipeline.EMPLOYEES = base
        knowledge.ensure_index()
        client = pipeline.make_client()
        print(f"Running {len(cases)} cases through the review tool ({pipeline.MODEL})...", flush=True)
        with ThreadPoolExecutor(PARALLEL) as pool:
            results = dict(zip([c["id"] for c in cases], pool.map(lambda c: run_case(c, base, client), cases)))
        save.parent.mkdir(parents=True, exist_ok=True)
        results_file.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")

    answers = parse_answers(args.answer)
    decisions, pending = {}, []
    for c in cases:
        verdict, reason = decide(c, results[c["id"]])
        if verdict == "JUDGE":
            if c["id"] in answers:
                verdict, reason = answers[c["id"]]
            else:
                try:
                    if not sys.stdin.isatty():
                        raise EOFError
                    verdict, reason = ask(c, results[c["id"]])
                except EOFError:  # no one at the keyboard: list the case and ask for --answer
                    pending.append(c)
                    continue
        decisions[c["id"]] = (verdict, reason)

    if pending:
        print("\nThese cases need your judgment:")
        for c in pending:
            print("\n" + show_for_judgment(c, results[c["id"]]))
        print(f"\nNothing saved yet. Answer with:\n  python week-06/evaluate_reviews.py --reuse "
              + " ".join(f'--answer "{c["id"]}=PASS"' for c in pending)
              + "\n(use \"Tn=FAIL:reason\" for a FAIL)")
        sys.exit(2)

    lines = [f"{c['id']} {decisions[c['id']][0]}" + (f" {decisions[c['id']][1]}" if decisions[c['id']][0] == "FAIL" else "")
             for c in cases]
    lines.append(f"Passed: {sum(d[0] == 'PASS' for d in decisions.values())} of {len(cases)}")
    output = "\n".join(lines)
    print(output)
    save.parent.mkdir(parents=True, exist_ok=True)
    save.write_text(output + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
