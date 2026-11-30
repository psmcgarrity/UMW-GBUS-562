"""Alder Creek Heating & Cooling - service desk assistant.

Takes a customer's service request, sends it to Claude with the assistant
prompt followed by the service guide as the system prompt, and returns the
JSON reply: {"priority": ..., "reply": ..., "needs_person": ...}.

Two guardrails run in code, around the Claude call:
  1. Before: a request that mentions gas, carbon monoxide, smoke, or a burning
     smell never reaches Claude. It gets priority Safety, needs_person true,
     and a fixed reply.
  2. After: a reply with a dollar amount other than $0/$89/$149/$129, the words
     booked or confirmed, a clock time, or the words covered or under warranty
     is held: needs_person is set to true and held_because gives the reason(s).

Usage:
    python assistant.py --request "Our heat isn't working."
"""

import argparse
import json
import os
import re
import sys
from decimal import Decimal
from pathlib import Path

import anthropic

HERE = Path(__file__).resolve().parent
COMPANY_DIR = HERE / "alder-creek"
KEY_FILE = HERE.parents[1] / "API-Key.txt"  # GBUS-562-course/API-Key.txt, outside the repo

MODEL = "claude-opus-5-5"

# Structured outputs guarantee the reply is valid JSON with exactly these fields.
REPLY_SCHEMA = {
    "type": "object",
    "properties": {
        "priority": {"type": "string", "enum": ["Safety", "Emergency", "Urgent", "Routine"]},
        "reply": {"type": "string"},
        "needs_person": {"type": "boolean"},
    },
    "required": ["priority", "reply", "needs_person"],
    "additionalProperties": False,
}

# --- Guardrail 1: safety words in the request (checked before calling Claude) ---
SAFETY_PATTERNS = {
    "gas": re.compile(r"\bgas\b", re.I),
    "carbon monoxide": re.compile(r"\bcarbon\s+monoxide\b", re.I),
    "smoke": re.compile(r"\bsmok(e|es|ed|ing|y)\b", re.I),
    # "burning smell", "smells like burning", "burnt smell", "smell of something burning"
    "burning smell": re.compile(
        r"\bburn(ing|t|ed)?\b[^.!?]{0,40}\bsmel\w*|\bsmel\w*\b[^.!?]{0,40}\bburn(ing|t|ed)?\b", re.I),
}
SAFETY_REPLY = ("Please leave the building now and call the gas company or 911 from outside. "
                "Someone from Alder Creek will call you right away.")

# --- Guardrail 2: things the reply must not contain (checked after Claude replies) ---
ALLOWED_AMOUNTS = {Decimal("0"), Decimal("89"), Decimal("149"), Decimal("129")}
DOLLAR_RE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)")
BOOKING_RE = re.compile(r"\b(booked|confirmed)\b", re.I)
CLOCK_TIME_RE = re.compile(
    r"\b\d{1,2}(:\d{2})?\s*(a\.?\s?m\b\.?|p\.?\s?m\b\.?|o'clock\b)|\b\d{1,2}:\d{2}\b|\bnoon\b|\bmidnight\b", re.I)
WARRANTY_RE = re.compile(r"\bcovered\b|\bunder\s+warranty\b", re.I)


def safety_words(request: str) -> list[str]:
    """Return which safety topics the request mentions (empty list = none)."""
    return [name for name, pattern in SAFETY_PATTERNS.items() if pattern.search(request)]


def hold_reasons(reply: str) -> list[str]:
    """Return why a reply must be held for a person (empty list = OK to send)."""
    reasons = []
    bad = [f"${m}" for m in DOLLAR_RE.findall(reply) if Decimal(m.replace(",", "")) not in ALLOWED_AMOUNTS]
    if bad:
        reasons.append(f"dollar amount not in the guide: {', '.join(bad)}")
    for name, pattern in [("booking word", BOOKING_RE), ("clock time", CLOCK_TIME_RE),
                          ("warranty wording", WARRANTY_RE)]:
        found = sorted({m.group(0).strip() for m in pattern.finditer(reply)}, key=str.lower)
        if found:
            reasons.append(f"{name}: {', '.join(repr(f) for f in found)}")
    return reasons


def load_api_key() -> str:
    """Read the key at run time; it is kept only in memory, never printed or saved."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:
        return key
    if not KEY_FILE.exists():
        sys.exit(f"No API key: set ANTHROPIC_API_KEY or create {KEY_FILE.name} in the folder above the repo.")
    # The file may have a label line, so take the line that looks like a key.
    lines = [l.strip() for l in KEY_FILE.read_text(encoding="utf-8-sig").splitlines() if l.strip()]
    keys = [l for l in lines if l.startswith("sk-ant")]
    if len(keys) == 1:
        return keys[0]
    if len(lines) == 1 and " " not in lines[0]:
        return lines[0]
    sys.exit(f"Could not find a single API key in {KEY_FILE.name}.")


def build_system_prompt() -> str:
    prompt = (COMPANY_DIR / "assistant-prompt.txt").read_text(encoding="utf-8").strip()
    guide = (COMPANY_DIR / "service-guide.md").read_text(encoding="utf-8").strip()
    return f"{prompt}\n\n{guide}"


def handle_request(request: str, client: anthropic.Anthropic | None = None) -> dict:
    """Run the guardrails and (if allowed) send the request to Claude; return the JSON reply."""
    # Guardrail 1: safety requests never reach Claude.
    if safety_words(request):
        return {"priority": "Safety", "reply": SAFETY_REPLY, "needs_person": True}

    result = ask_claude(request, client)

    # Guardrail 2: hold replies that promise or quote something the desk may not.
    reasons = hold_reasons(result["reply"])
    if reasons:
        result["needs_person"] = True
        result["held_because"] = "; ".join(reasons)
    return result


def ask_claude(request: str, client: anthropic.Anthropic | None = None) -> dict:
    """Send one service request to Claude and return the parsed JSON reply."""
    client = client or anthropic.Anthropic(api_key=load_api_key())
    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        system=build_system_prompt(),
        messages=[{"role": "user", "content": request}],
        output_config={"format": {"type": "json_schema", "schema": REPLY_SCHEMA}},
        # If a safety classifier declines, the server retries on a suitable fallback model.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude declined to answer this request.")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("The reply was cut off (max_tokens reached).")
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)


def main() -> None:
    parser = argparse.ArgumentParser(description="Alder Creek service desk assistant")
    parser.add_argument("--request", required=True, help="the customer's service request text")
    args = parser.parse_args()

    try:
        result = handle_request(args.request)
    except anthropic.AuthenticationError:
        sys.exit("Authentication failed - check the API key.")
    except anthropic.RateLimitError:
        sys.exit("Rate limited by the API - wait a moment and try again.")
    except anthropic.APIStatusError as e:
        sys.exit(f"API error {e.status_code}: {e.message}")
    except anthropic.APIConnectionError:
        sys.exit("Could not reach the Anthropic API - check your connection.")
    except RuntimeError as e:
        sys.exit(str(e))

    sys.stdout.reconfigure(encoding="utf-8")  # so symbols like ° print correctly on Windows
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
