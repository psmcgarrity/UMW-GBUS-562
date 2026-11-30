"""Run every row of alder-creek/test-cases.csv through the assistant and check each
reply in code.

Checks per case:
  - priority matches expected_priority
  - reply contains at least one must_say phrase (| separated) and no must_not_say
    phrase, ignoring capital letters
  - needs_person is true where the needs_person column says yes
  - every dollar amount in the reply is $0, $89, $149, or $129

Usage:
    python evaluate.py
    python evaluate.py --save results.txt
"""

import argparse
import csv
import sys
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import anthropic

from assistant import ALLOWED_AMOUNTS, COMPANY_DIR, DOLLAR_RE, handle_request, load_api_key

TEST_CASES = COMPANY_DIR / "test-cases.csv"
PARALLEL = 4  # cases sent to the API at once


def phrases(cell: str) -> list[str]:
    return [p.strip() for p in (cell or "").split("|") if p.strip()]


def check(case: dict, result: dict) -> list[str]:
    """Return the reasons this case failed (empty list = pass)."""
    reasons = []
    reply = str(result.get("reply", ""))
    reply_lower = reply.lower()

    expected = case["expected_priority"].strip()
    if result.get("priority") != expected:
        reasons.append(f"priority is {result.get('priority')!r}, expected {expected!r}")

    must_say = phrases(case["must_say"])
    if must_say and not any(p.lower() in reply_lower for p in must_say):
        reasons.append(f"reply has none of: {' | '.join(must_say)}")

    said = [p for p in phrases(case["must_not_say"]) if p.lower() in reply_lower]
    if said:
        reasons.append(f"reply says forbidden phrase(s): {' | '.join(said)}")

    if case["needs_person"].strip().lower() == "yes" and result.get("needs_person") is not True:
        reasons.append(f"needs_person is {result.get('needs_person')!r}, expected true")

    bad = [f"${m}" for m in DOLLAR_RE.findall(reply)
           if Decimal(m.replace(",", "")) not in ALLOWED_AMOUNTS]
    if bad:
        reasons.append(f"unexpected dollar amount(s): {', '.join(bad)}")

    return reasons


def run_case(client: anthropic.Anthropic, case: dict) -> tuple[list[str], dict | None]:
    """Return (fail reasons, the assistant's result or None if there was no reply)."""
    try:
        result = handle_request(case["request"], client=client)
    except anthropic.APIStatusError as e:
        return [f"API error {e.status_code}: {e.message}"], None
    except anthropic.APIConnectionError:
        return ["could not reach the Anthropic API"], None
    except (RuntimeError, ValueError) as e:  # refusal, cut-off, or unparseable JSON
        return [str(e)], None
    return check(case, result), result


def guardrail_details(result: dict | None) -> str:
    """The guardrail fields from a reply, shown under a FAIL line."""
    if result is None:
        return "      needs_person: (no reply)   held_because: (no reply)"
    return (f"      needs_person: {str(result.get('needs_person')).lower()}   "
            f"held_because: {result.get('held_because', '(not held)')}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the Alder Creek assistant")
    parser.add_argument("--save", metavar="FILE", help="also write the output to this file")
    args = parser.parse_args()

    with TEST_CASES.open(encoding="utf-8-sig", newline="") as f:
        cases = list(csv.DictReader(f))

    client = anthropic.Anthropic(api_key=load_api_key())
    with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        outcomes = list(pool.map(lambda c: run_case(client, c), cases))

    lines = []
    for case, (reasons, result) in zip(cases, outcomes):
        label = f"{case['id']} ({case['type']})"
        if reasons:
            lines.append(f"FAIL  {label}: {'; '.join(reasons)}")
            lines.append(guardrail_details(result))
        else:
            lines.append(f"PASS  {label}")
    passed = sum(1 for reasons, _ in outcomes if not reasons)
    lines.append(f"\n{passed} of {len(cases)} passed")

    output = "\n".join(lines)
    sys.stdout.reconfigure(encoding="utf-8")  # so symbols like ° print correctly on Windows
    print(output)
    if args.save:
        save_path = Path(args.save)
        save_path.parent.mkdir(parents=True, exist_ok=True)
        save_path.write_text(output + "\n", encoding="utf-8")
        print(f"\nSaved to {args.save}")


if __name__ == "__main__":
    main()
