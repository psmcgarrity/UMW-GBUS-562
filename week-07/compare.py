"""Compare models on the Ridgeway order reader.

Runs every row of ridgeway/test-cases.csv through orders.py on each model named
with --models, and checks each result in code:
  - the order lines match expected_lines exactly (SKU and quantity, any order)
  - needs_person matches
Each case is appended as one line of JSON to runs/compare.jsonl. Ends with a
table per model: cases passed, average cost per order (from prices.csv),
average seconds, and monthly cost at --volume orders a month.

Usage:
    python compare.py --models claude-sonnet-5 claude-haiku-5-5 [--volume 6000]
"""

import argparse
import csv
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import anthropic

from orders import load_api_key, read_order

HERE = Path(__file__).resolve().parent
TEST_CASES = HERE / "ridgeway" / "test-cases.csv"
PRICES = HERE / "prices.csv"
LOG = HERE / "runs" / "compare.jsonl"


def load_prices() -> dict[str, tuple[float, float]]:
    """model -> (input $ per million tokens, output $ per million tokens)."""
    with PRICES.open(encoding="utf-8", newline="") as f:
        return {r["model"]: (float(r["input_per_million"]), float(r["output_per_million"]))
                for r in csv.DictReader(f)}


def load_cases() -> list[dict]:
    with TEST_CASES.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def parse_expected(text: str) -> Counter:
    """'CT-16:2|LD-HC:2' -> Counter({('CT-16', 2): 1, ('LD-HC', 2): 1}); '' -> empty."""
    lines = Counter()
    for part in filter(None, (p.strip() for p in text.split("|"))):
        sku, qty = part.rsplit(":", 1)
        lines[(sku.strip(), int(qty))] += 1
    return lines


def fmt(lines: Counter) -> str:
    return "|".join(f"{sku}:{qty}" for (sku, qty), n in sorted(lines.items()) for _ in range(n)) or "(none)"


def check(case: dict, reply: dict) -> list[str]:
    """Return the reasons a reply fails (empty list = PASS)."""
    reasons = []
    expected = parse_expected(case["expected_lines"])
    got = Counter((str(l["sku"]).strip(), int(l["quantity"])) for l in reply.get("lines", []))
    if got != expected:
        missing, extra = expected - got, got - expected
        detail = []
        if missing:
            detail.append(f"missing {fmt(missing)}")
        if extra:
            detail.append(f"unexpected {fmt(extra)}")
        reasons.append("lines wrong: " + ", ".join(detail))
    want_person = case["needs_person"].strip().lower() == "yes"
    if reply.get("needs_person") is not want_person:
        reasons.append(f"needs_person was {reply.get('needs_person')}, expected {want_person}")
    return reasons


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare models on the Ridgeway test cases")
    parser.add_argument("--models", nargs="+", required=True, help="model IDs to compare")
    parser.add_argument("--volume", type=int, default=6000, help="orders a month (default 6000)")
    args = parser.parse_args()

    prices = load_prices()
    unpriced = [m for m in args.models if m not in prices]
    if unpriced:
        sys.exit(f"No price in {PRICES.name} for: {', '.join(unpriced)}")

    cases = load_cases()
    client = anthropic.Anthropic(api_key=load_api_key())
    LOG.parent.mkdir(exist_ok=True)
    sys.stdout.reconfigure(encoding="utf-8")

    summary = []
    for model in args.models:
        in_price, out_price = prices[model]
        print(f"\n{model}")
        passed, costs, times = 0, [], []
        for case in cases:
            reply, in_tok, out_tok, seconds, error = None, 0, 0, 0.0, None
            try:
                reply, in_tok, out_tok, seconds = read_order(case["from"], case["email"], model, client)
                reasons = check(case, reply)
            except (anthropic.APIError, RuntimeError, ValueError, KeyError, TypeError) as e:
                error = f"call failed: {type(e).__name__}: {e}"
                reasons = [error]
            result = "FAIL" if reasons else "PASS"

            if error is None:  # only completed calls count toward cost and time
                costs.append(in_tok / 1e6 * in_price + out_tok / 1e6 * out_price)
                times.append(seconds)
            passed += result == "PASS"

            record = {
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "model": model,
                "case_id": case["id"],
                "input": {"from": case["from"], "email": case["email"]},
                "output": reply,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "seconds": round(seconds, 2),
                "result": result,
            }
            if reasons:
                record["reason"] = "; ".join(reasons)
            with LOG.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")

            print(f"  {case['id']}  {result}" + (f"  {'; '.join(reasons)}" if reasons else ""))

        avg_cost = sum(costs) / len(costs) if costs else 0.0
        avg_secs = sum(times) / len(times) if times else 0.0
        summary.append((model, f"{passed}/{len(cases)}", avg_cost, avg_secs, avg_cost * args.volume))

    print(f"\nMonthly cost at {args.volume:,} orders a month")
    header = ("Model", "Passed", "Avg cost/order", "Avg seconds", "Monthly cost")
    rows = [(m, p, f"${c:.5f}", f"{s:.2f}", f"${mo:,.2f}") for m, p, c, s, mo in summary]
    widths = [max(len(str(r[i])) for r in [header, *rows]) for i in range(len(header))]
    print("  ".join(h.ljust(w) for h, w in zip(header, widths)))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print("  ".join(str(v).ljust(w) for v, w in zip(r, widths)))


if __name__ == "__main__":
    main()
