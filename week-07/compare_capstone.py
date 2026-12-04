"""Compare models on the capstone review tool, extending the week-06 evaluation.

Runs every case in week-06/test-cases.csv through the capstone tool (../capstone) once per model
named with --models, in order (default: claude-sonnet-5, then claude-haiku-5-5). PASS or FAIL is
decided exactly as week-06/evaluate_reviews.py does - this program imports its run_case and decide:

  not allow submission   PASS if the tool refuses the submission
  none                   PASS if nothing is held or warned (notes are fine)
  expects warning        PASS if the draft is held or the final review has a warning (decided in code)
  flag for manager,      FAIL if nothing is held or warned; otherwise it needs your judgment:
  flag for follow up     the program shows what was flagged and asks you PASS or FAIL

Each model runs on its own scratch copy of week-06/employees (runs/capstone-workspace/), so the
real files are never changed. The tool's calls are logged to runs/capstone-calls.jsonl (not the
capstone's own log), which gives each case's tokens and seconds: totals across every Claude call
made for the case. Every case on every model is appended as one line of JSON to runs/compare.jsonl
(timestamp, model, case_id, input, output, input_tokens, output_tokens, seconds, result), once the
judgment cases are answered. Every run is kept; the log is only ever written by programs, never by
hand. Each run's raw results go to runs/capstone-<model>-<stamp>.results.json, so --reuse decides
the latest run again with no Claude calls (and does not log that run a second time).

Output: for each model, the week-06 lines ("<id> PASS" or "<id> FAIL <reason>", "Passed: N of M"),
then a table, one row per model: passed, average cost and seconds per review (prices.csv), and
the cost of --volume reviews (default 400).

    python week-07/compare_capstone.py
    python week-07/compare_capstone.py --only T5          # just one case (or T2,T5)
    python week-07/compare_capstone.py --reuse --answer "claude-sonnet-5/T2=PASS" \\
        --answer "claude-haiku-5-5/T4=FAIL:flagged the wrong thing"
"""

import argparse
import csv
import json
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "capstone"))
sys.path.insert(0, str(REPO / "week-06"))
import evaluate_reviews as week6  # noqa: E402  (the week-06 evaluation: run_case, decide, ...)
import knowledge  # noqa: E402
import pipeline  # noqa: E402

PRICES = HERE / "prices.csv"
RUNS = HERE / "runs"
CALL_LOG = RUNS / "capstone-calls.jsonl"
COMPARE_LOG = RUNS / "compare.jsonl"  # shared with compare.py; written only by programs, never by hand
WORKSPACE_ROOT = RUNS / "capstone-workspace"
DEFAULT_MODELS = ["claude-sonnet-5", "claude-haiku-5-5"]


def load_prices() -> dict[str, tuple[float, float]]:
    with PRICES.open(encoding="utf-8", newline="") as f:
        return {r["model"]: (float(r["input_per_million"]), float(r["output_per_million"]))
                for r in csv.DictReader(f)}


def latest_results_file(model: str) -> Path | None:
    """The newest saved run for this model (runs/capstone-<model>-<stamp>.results.json)."""
    files = sorted(RUNS.glob(f"capstone-{model}-[0-9]*.results.json"))
    return files[-1] if files else None


def run_model(model: str, cases: list[dict]) -> Path:
    """Run every case on a fresh scratch copy with this model; returns the saved results file."""
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    base = WORKSPACE_ROOT / f"{stamp}-{model}" / "employees"
    shutil.copytree(week6.EMPLOYEES, base)
    pipeline.EMPLOYEES = base
    pipeline.MODEL = model
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    client = pipeline.make_client()
    print(f"Running {len(cases)} cases through the review tool ({model})...", flush=True)
    def run(c: dict) -> dict:
        res = week6.run_case(c, base, client)
        res["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return res

    with ThreadPoolExecutor(week6.PARALLEL) as pool:
        results = dict(zip([c["id"] for c in cases], pool.map(run, cases)))
    add_usage(results, model, started)
    path = RUNS / f"capstone-{model}-{stamp}.results.json"
    save_run(path, {"started": started, "logged": False, "results": results})
    return path


def save_run(path: Path, run: dict) -> None:
    path.write_text(json.dumps(run, indent=2, ensure_ascii=False), encoding="utf-8")


def add_usage(results: dict, model: str, since: str) -> None:
    """Add tokens and seconds to each result, from the call log lines this run wrote."""
    totals = {}
    with CALL_LOG.open(encoding="utf-8") as f:
        for line in f:
            l = json.loads(line)
            if l["timestamp"] >= since and l["model"] == model:
                t = totals.setdefault(l["input"]["employee_id"], {"input_tokens": 0, "output_tokens": 0, "seconds": 0.0})
                for k in t:
                    t[k] += l[k]
    for res in results.values():
        res["usage"] = totals.get(res["employee_id"], {"input_tokens": 0, "output_tokens": 0, "seconds": 0.0})


def parse_answers(items: list[str], models: list[str]) -> dict[tuple[str, str], tuple[str, str]]:
    """'claude-sonnet-5/T2=PASS' -> {('claude-sonnet-5', 'T2'): ('PASS', '')}."""
    out = {}
    for item in items or []:
        model, sep, rest = item.partition("/")
        if not sep or model.strip() not in models:
            sys.exit(f"Bad --answer {item!r}; use \"<model>/T2=PASS\" or \"<model>/T2=FAIL:reason\" "
                     f"with a model from --models.")
        for case_id, verdict in week6.parse_answers([rest]).items():
            out[(model.strip(), case_id)] = verdict
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare models on the capstone review tool (week-06 cases)")
    parser.add_argument("--models", nargs="+", default=DEFAULT_MODELS,
                        help=f"models to run, in order (default: {' '.join(DEFAULT_MODELS)})")
    parser.add_argument("--volume", type=int, default=400, help="reviews to price in the table (default 400)")
    parser.add_argument("--only", help="comma-separated case IDs to run, e.g. T5 (default: every case)")
    parser.add_argument("--reuse", action="store_true", help="decide again from the saved results (no Claude calls)")
    parser.add_argument("--answer", action="append",
                        help='your judgment for a case: "<model>/T2=PASS" or "<model>/T2=FAIL:reason"')
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    prices = load_prices()
    unpriced = [m for m in args.models if m not in prices]
    if unpriced:
        sys.exit(f"No price in {PRICES.name} for: {', '.join(unpriced)}")
    with week6.CASES_FILE.open(encoding="utf-8-sig", newline="") as f:
        cases = list(csv.DictReader(f))
    if args.only and not args.reuse:
        wanted = {x.strip() for x in args.only.split(",")}
        unknown = wanted - {c["id"] for c in cases}
        if unknown:
            sys.exit(f"No such case in {week6.CASES_FILE.name}: {', '.join(sorted(unknown))}")
        cases = [c for c in cases if c["id"] in wanted]
    answers = parse_answers(args.answer, args.models)

    # Run (or reload) each model in order.
    if args.reuse:
        files = {m: latest_results_file(m) for m in args.models}
    else:
        RUNS.mkdir(exist_ok=True)
        pipeline.LOG_FILE = CALL_LOG  # keep these runs out of the capstone's own log
        knowledge.ensure_index()
        files = {m: run_model(m, cases) for m in args.models}  # this run's own files
    missing = [m for m, p in files.items() if p is None]
    if missing:
        sys.exit(f"No saved results for: {', '.join(missing)} - run without --reuse first.")
    runs = {m: json.loads(p.read_text(encoding="utf-8")) for m, p in files.items()}
    all_results = {m: r["results"] for m, r in runs.items()}
    # --reuse decides the cases the saved runs hold (all of them, or the --only ones).
    cases = [c for c in cases if all(c["id"] in all_results[m] for m in args.models)]

    # Decide PASS / FAIL the week-06 way; ask (or take --answer) for the judgment cases.
    decisions, pending = {}, []
    for m in args.models:
        for c in cases:
            res = all_results[m][c["id"]]
            verdict, reason = week6.decide(c, res)
            if verdict == "JUDGE":
                if (m, c["id"]) in answers:
                    verdict, reason = answers[(m, c["id"])]
                elif c["id"] in runs[m].get("judged", {}):  # answered before for this run
                    verdict, reason = runs[m]["judged"][c["id"]]
                else:
                    try:
                        if not sys.stdin.isatty():
                            raise EOFError
                        print(f"\n[{m}]", end="")
                        verdict, reason = week6.ask(c, res)
                    except EOFError:  # no one at the keyboard: list the case and ask for --answer
                        pending.append((m, c))
                        continue
            decisions[(m, c["id"])] = (verdict, reason)

    if pending:
        print("\nThese cases need your judgment:")
        for m, c in pending:
            print(f"\n[{m}]\n" + week6.show_for_judgment(c, all_results[m][c["id"]]))
        print("\nNothing logged yet. Answer with:\n  python week-07/compare_capstone.py --reuse "
              + " ".join(f'--answer "{m}/{c["id"]}=PASS"' for m, c in pending)
              + "\n(use \"<model>/Tn=FAIL:reason\" for a FAIL)")
        sys.exit(2)

    # One JSON line per case for each run, appended once: a run already in the log (deciding
    # again with --reuse) is not written a second time. Tokens and seconds are totals across
    # every Claude call made for the case (employee step + manager step).
    with COMPARE_LOG.open("a", encoding="utf-8") as f:
        for m in args.models:
            if runs[m]["logged"]:
                continue
            for c in cases:
                res = all_results[m][c["id"]]
                record = {"timestamp": res["finished_at"], "model": m, "case_id": c["id"],
                          "input": {"type": c["type"], "request": c["request"], "expected": c["expected"],
                                    "employee_id": res["employee_id"], "target_role": res["target_role"]},
                          "output": {k: v for k, v in res.items() if k not in ("usage", "finished_at")},
                          "input_tokens": res["usage"]["input_tokens"],
                          "output_tokens": res["usage"]["output_tokens"],
                          "seconds": round(res["usage"]["seconds"], 2),
                          "result": decisions[(m, c["id"])][0]}
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            runs[m]["logged"] = True
            runs[m]["judged"] = {c["id"]: decisions[(m, c["id"])] for c in cases
                                 if week6.decide(c, all_results[m][c["id"]])[0] == "JUDGE"}
            save_run(files[m], runs[m])

    summary = []
    for m in args.models:
        in_price, out_price = prices[m]
        print(f"\n{m}")
        for c in cases:
            verdict, reason = decisions[(m, c["id"])]
            print(f"{c['id']} {verdict}" + (f" {reason}" if verdict == "FAIL" else ""))
        passed = sum(decisions[(m, c["id"])][0] == "PASS" for c in cases)
        print(f"Passed: {passed} of {len(cases)}")
        # Averages cover the cases that called Claude (the refused submission makes no calls).
        used = [r["usage"] for r in all_results[m].values() if r["usage"]["output_tokens"]]
        costs = [(u["input_tokens"] * in_price + u["output_tokens"] * out_price) / 1e6 for u in used]
        avg_cost = sum(costs) / len(costs) if costs else 0.0
        avg_secs = sum(u["seconds"] for u in used) / len(used) if used else 0.0
        summary.append((m, f"{passed}/{len(cases)}", f"${avg_cost:.4f}", f"{avg_secs:.0f}",
                        f"${avg_cost * args.volume:,.2f}"))

    print(f"\nCost per review (employee step + manager step), and for {args.volume:,} reviews")
    header = ("Model", "Passed", "Avg cost/review", "Avg seconds/review", f"Cost of {args.volume:,}")
    widths = [max(len(r[i]) for r in [header, *summary]) for i in range(len(header))]
    print("  ".join(h.ljust(w) for h, w in zip(header, widths)))
    print("  ".join("-" * w for w in widths))
    for r in summary:
        print("  ".join(v.ljust(w) for v, w in zip(r, widths)))


if __name__ == "__main__":
    main()
