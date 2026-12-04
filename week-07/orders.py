"""Ridgeway Restaurant Supply - order reader.

Takes a customer's email address and the text of their email, and sends them to
Claude. The system prompt is ridgeway/order-prompt.txt, followed by
ridgeway/catalog.csv and ridgeway/standing-orders.csv. Prints the JSON reply,
then the input tokens, output tokens, and how many seconds the call took.

Usage:
    python orders.py --from orders@blueherondiner.example --email "Just send our usual order."
    python orders.py --from ... --email "..." --model claude-opus-5-5
"""

import argparse
import json
import sys
import time
from pathlib import Path

import anthropic

HERE = Path(__file__).resolve().parent
COMPANY_DIR = HERE / "ridgeway"
KEY_FILE = HERE.parents[1] / "API-Key.txt"  # GBUS-562-course/API-Key.txt, outside the repo

DEFAULT_MODEL = "claude-sonnet-5"

# Structured outputs guarantee the reply is valid JSON with exactly the fields the prompt asks for.
REPLY_SCHEMA = {
    "type": "object",
    "properties": {
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sku": {"type": "string"},
                    "quantity": {"type": "integer"},
                },
                "required": ["sku", "quantity"],
                "additionalProperties": False,
            },
        },
        "needs_person": {"type": "boolean"},
        "note": {"type": "string"},
    },
    "required": ["lines", "needs_person", "note"],
    "additionalProperties": False,
}


def load_api_key() -> str:
    """Read the key from API-Key.txt at run time; it is kept only in memory, never printed or saved."""
    if not KEY_FILE.exists():
        sys.exit(f"No API key: create {KEY_FILE.name} in the folder above the repo.")
    # The file may have a label line, so take the line that looks like a key.
    lines = [l.strip() for l in KEY_FILE.read_text(encoding="utf-8-sig").splitlines() if l.strip()]
    keys = [l for l in lines if l.startswith("sk-ant")]
    if len(keys) == 1:
        return keys[0]
    if len(lines) == 1 and " " not in lines[0]:
        return lines[0]
    sys.exit(f"Could not find a single API key in {KEY_FILE.name}.")


def build_system_prompt() -> str:
    """The order prompt, then the catalog, then the standing orders."""
    prompt = (COMPANY_DIR / "order-prompt.txt").read_text(encoding="utf-8").strip()
    catalog = (COMPANY_DIR / "catalog.csv").read_text(encoding="utf-8").strip()
    standing = (COMPANY_DIR / "standing-orders.csv").read_text(encoding="utf-8").strip()
    return (f"{prompt}\n\n"
            f"Catalog (catalog.csv):\n{catalog}\n\n"
            f"Standing orders (standing-orders.csv):\n{standing}")


def read_order(sender: str, email: str, model: str = DEFAULT_MODEL,
               client: anthropic.Anthropic | None = None) -> tuple[dict, int, int, float]:
    """Send one email to Claude. Returns (reply JSON, input tokens, output tokens, seconds)."""
    client = client or anthropic.Anthropic(api_key=load_api_key())
    start = time.perf_counter()
    response = client.messages.create(
        model=model,
        max_tokens=16000,
        system=build_system_prompt(),
        messages=[{"role": "user", "content": f"From: {sender}\n\n{email}"}],
        output_config={"format": {"type": "json_schema", "schema": REPLY_SCHEMA}},
    )
    seconds = time.perf_counter() - start
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude declined to answer this email.")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("The reply was cut off (max_tokens reached).")
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text), response.usage.input_tokens, response.usage.output_tokens, seconds


def main() -> None:
    parser = argparse.ArgumentParser(description="Ridgeway order reader")
    parser.add_argument("--from", dest="sender", required=True, help="the customer's email address")
    parser.add_argument("--email", required=True, help="the text of the customer's email")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Claude model (default {DEFAULT_MODEL})")
    args = parser.parse_args()

    try:
        reply, input_tokens, output_tokens, seconds = read_order(args.sender, args.email, args.model)
    except anthropic.AuthenticationError:
        sys.exit("Authentication failed - check the API key.")
    except anthropic.NotFoundError:
        sys.exit(f"Model not found: {args.model}")
    except anthropic.RateLimitError:
        sys.exit("Rate limited by the API - wait a moment and try again.")
    except anthropic.APIStatusError as e:
        sys.exit(f"API error {e.status_code}: {e.message}")
    except anthropic.APIConnectionError:
        sys.exit("Could not reach the Anthropic API - check your connection.")
    except RuntimeError as e:
        sys.exit(str(e))

    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(reply, indent=2, ensure_ascii=False))
    print(f"Input tokens:  {input_tokens}")
    print(f"Output tokens: {output_tokens}")
    print(f"Seconds:       {seconds:.2f}")


if __name__ == "__main__":
    main()
