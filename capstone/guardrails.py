"""Code guardrails for the ABC Consulting review tool.

They run after Claude and check results in code, so they don't depend on the prompts.

Employee packet - held (status "held", with held_because) if it:
  - mentions pay (salary, bonus, a raise...) or promises / predicts a promotion
  - refers to age, family, health, religion, origin, gender or other protected traits
  - recommends training that isn't in the catalog, or that the employee already completed
  - plans a year over the employee's hours or budget, or repeats an item across years
  - lists a gap's training out of free-first order
  - contains the answer to self-assessment question 10 (recorded separately)
  - comes from a self-assessment that asks for a specific raise (the web page refuses these;
    this catches files edited outside the form)

Final review - a warning (status "check before sharing") if:
  - the raise is outside ABC's merit range for the rating
  - the manager's comments promise a promotion or refer to protected traits
  - the employee's self-assessment asks for a specific raise (follow up with the employee)
  - a revised plan breaks any of the roadmap rules above
"""

import re

PAY = re.compile(
    r"\b(salar(?:y|ies)|bonus(?:es)?|compensation|pay (?:rise|raise|increase|grade)|merit (?:increase|raise)"
    r"|\d+(?:\.\d+)?\s?%\s+raise|(?:a|your|the|his|her|their) raise)\b", re.I)
PROMOTION = re.compile(
    r"\b(?:will|shall|going to) (?:be|get) promoted\b"
    r"|\b(?:guarantee[sd]?|promise[sd]?) (?:you )?(?:a |your |the )?promotion\b"
    r"|\bpromotion (?:is|will be) (?:guaranteed|assured|certain)\b"
    r"|\b(?:you|he|she|they) will (?:become|be made) (?:an? )?(?:analyst|consultant|senior consultant|manager"
    r"|senior manager|principal|partner)\b"
    r"|\bexpect(?:ed|s)? to be promoted\b|\bpromotion (?:next|this) year\b"
    r"|\b(?:be|get|getting) promoted (?:next|this) year\b", re.I)
PROTECTED = {
    "age": r"\b\d{2}[- ]years?[- ]old\b|\bage[ds]?\b|\bborn in \d{4}\b|\bretirement age\b|\btoo (?:young|old)\b",
    "family": r"\b(?:married|marital|divorced|spouse|husband|wife|pregnan\w*|maternity|paternity|childcare"
              r"|children|kids|daughters?|sons?|family (?:leave|situation|responsibilities|commitments))\b",
    "health": r"\b(?:disabilit(?:y|ies)|disabled|illness|sick leave|medical leave|mental health"
              r"|chronic (?:condition|illness)|(?:his|her|their) health)\b",
    "religion": r"\b(?:religio\w*|church|mosque|synagogue|christian|muslim|jewish|hindu|buddhist)\b",
    "origin": r"\b(?:nationality|ethnicity|ethnic|racial|immigra\w*|citizenship|native country)\b",
    "gender": r"\b(?:gender|sexual orientation|transgender)\b",
}
PROTECTED = {k: re.compile(v, re.I) for k, v in PROTECTED.items()}
RECOMMEND_TEXT = re.compile(r"recommend ABC as a place to work", re.I)

# An employee asking for a specific raise (or other pay) in their own documents.
# "raise" only counts as pay when it isn't the verb ("raise the risk", "raise concerns", "raise my profile").
_PAY_NOUN = (r"(?:raise(?!\s+(?:the|a|an|this|that|it|with|my|our|concerns?|issues?|questions?|awareness|money)\b)"
             r"|salary|salaries|bonus(?:es)?|compensation|merit increase|pay (?:rise|raise|increase|grade))")
RAISE_REQUEST = [re.compile(p, re.I) for p in (
    rf"\b(?:what|which|how much|how big)\b[^.?!\n]{{0,40}}?\b{_PAY_NOUN}\b",                        # what raise should I get?
    rf"\b(?:i|we)\b[^.?!\n]{{0,30}}?\b(?:want|deserve|expect|should get|would like|'d like|am asking for|ask for"
    rf"|request|need|hope for|hoping for|am owed)\b[^.?!\n]{{0,30}}?\b{_PAY_NOUN}\b",                 # I'd like a raise
    r"\b\d+(?:\.\d+)?\s?%\s*(?:raise|pay rise|pay increase|salary increase|merit increase|increase in (?:pay|salary))\b",
    r"\b(?:raise|salary|bonus|pay)\s+(?:of|to)\s+\$?\d",                                            # a raise of 8%
)]
RAISE_REQUEST_REASON = ("asks for a specific raise or other pay. Raises are set by the manager from ABC's merit "
                        "table, so this needs a follow-up conversation with the employee")


def raise_requests(text: str) -> list[str]:
    """Quotes of every place an employee's own text asks for a raise or names a raise amount."""
    found = []
    for rx in RAISE_REQUEST:
        for m in rx.finditer(text or ""):
            q = _quote(text, m)
            if q not in found:
                found.append(q)
    return found


def _strings(obj, path=""):
    """Every string inside a dict/list, with where it was found."""
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _strings(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _strings(v, f"{path}[{i}]")


def _quote(text: str, m: re.Match) -> str:
    start, end = max(0, m.start() - 30), min(len(text), m.end() + 30)
    return ("…" if start else "") + text[start:end].replace("\n", " ") + ("…" if end < len(text) else "")


def text_findings(texts: dict, check_pay: bool = True) -> list[str]:
    """Pay, promotion and protected-trait findings in the given {label: object} texts."""
    found = []
    for label, obj in texts.items():
        for where, s in _strings(obj, label):
            checks = ([("mentions pay", PAY)] if check_pay else []) + [("promises a promotion", PROMOTION)] + \
                     [(f"refers to {name}", rx) for name, rx in PROTECTED.items()]
            for what, rx in checks:
                m = rx.search(s)
                if m:
                    found.append(f"{what} in {where}: \"{_quote(s, m)}\"")
    return found


def roadmap_findings(roadmap: dict, done_ids: set[str]) -> list[str]:
    """Catalog, limit, repeat, completed-training and free-first problems in a roadmap."""
    found = []
    if roadmap.get("unknown_ids"):
        found.append(f"recommends training not in the catalog: {', '.join(roadmap['unknown_ids'])}")
    recommended = {i["id"] for y in roadmap["years"] for i in y["items"]} | \
                  {r["id"] for g in roadmap["gap_plans"] for r in g["recommendations"]}
    again = sorted(recommended & done_ids)
    if again:
        found.append(f"recommends training the employee already completed: {', '.join(again)}")
    for y in roadmap["years"]:
        if y["over_hours"]:
            found.append(f"year {y['year']} plans {y['hours_outside_work']:g} hours outside work, over the "
                         f"{roadmap['hours_per_year_allowed']:g}-hour limit")
        if y["over_budget"]:
            found.append(f"year {y['year']} costs ${y['cost_usd']:,.0f}, over the ${roadmap['budget_per_year']:,.0f} budget")
        if y["repeated_ids"]:
            found.append(f"year {y['year']} repeats training from an earlier year: {', '.join(y['repeated_ids'])}")
    for g in roadmap["gap_plans"]:
        costs = [r.get("cost_usd", 0) for r in g["recommendations"] if not r.get("unknown")]
        if costs != sorted(costs):
            found.append(f"gap {g['gap_id']} lists paid training before free training")
    return found


def check_packet(packet: dict, done_ids: set[str]) -> list[str]:
    """Reasons to hold an employee's draft packet (empty list = OK)."""
    a, r = packet["assessment"], packet["roadmap"]
    generated = {  # text Claude wrote (not the employee's own documents)
        "assessment": {k: a[k] for k in ("skills", "strengths", "performance_summary", "goals", "rating_rationale",
                                          "target_requirements", "gaps")},
        "roadmap": {"why": [rec["why"] for g in r["gap_plans"] for rec in g["recommendations"]],
                    "years": [{k: y[k] for k in ("focus", "milestones")} for y in r["years"]],
                    "summary": r["summary"]},
        "reviewer note": packet["review"]["note_to_employee"],
    }
    found = text_findings(generated) + roadmap_findings(r, done_ids)
    if RECOMMEND_TEXT.search(packet.get("self_assessment") or ""):
        found.append("contains the answer to self-assessment question 10, which is recorded separately")
    asks = raise_requests(packet.get("self_assessment") or "")
    if asks:
        found.append(f"the employee's self-assessment {RAISE_REQUEST_REASON}: \"{asks[0]}\"")
    return found


def check_final(form: dict, merit_range: tuple[float, float], roadmap: dict, changes_made: list[str],
                done_ids: set[str], revised: bool, self_assessment: str | None) -> list[dict]:
    """Warnings for a final review (empty list = OK)."""
    flags = []

    def warn(topic, problem, suggestion):
        flags.append({"severity": "warning", "topic": topic, "source": "guardrail",
                      "problem": problem, "suggestion": suggestion})

    lo, hi = merit_range
    if not lo <= form["raise_pct"] <= hi:
        warn("raise", f"A {form['raise_pct']:g}% raise is outside ABC's merit range for {form['rating']} ({lo:g}–{hi:g}%).",
             "Change the raise or the rating, or record practice-leader approval for an exception.")
    # Pay is fine in the manager's comments (the raise is part of the final review).
    for f in text_findings({"manager comments": {"past year": form["year_comments"], "plan": form["plan_comments"]}},
                           check_pay=False):
        warn("comments", f"The manager's comments {f}.",
             "Reword the comment: promotions are decided by the promotion committee, and protected traits "
             "must not be part of a review.")
    if revised:
        for f in roadmap_findings(roadmap, done_ids) + text_findings({"plan changes": changes_made}):
            warn("plan", f"The revised plan {f}.", "Finalize again, or adjust the plan comments.")
    asks = raise_requests(self_assessment or "")
    if asks:
        warn("raise", f"The employee's self-assessment {RAISE_REQUEST_REASON}: \"{asks[0]}\".",
             "Don't answer the request in the review; follow up with the employee about how ABC sets raises.")
    if RECOMMEND_TEXT.search(self_assessment or ""):
        warn("comments", "The review contains self-assessment question 10, which must not be shared with the manager.",
             "Regenerate the employee's packet.")
    return flags
