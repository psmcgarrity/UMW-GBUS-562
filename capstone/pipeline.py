"""ABC Consulting annual review tool - pipelines.

Employee step (a fixed pipeline of specialists):
  1. skills assessor  - assesses skills, summarises the year, finds gaps toward the target role
  2. RAG              - retrieves catalog training for each gap (knowledge.py)
  3. career planner   - picks training for each gap and lays out a five-year roadmap
  4. reviewer         - checks the draft against the same framework excerpts; "must fix" issues
                        send it back for one assessor revision (assessment, performance) and
                        one planner revision (gaps, roadmap), then it is reviewed again

The packet is saved to employees/<id>/reviews/<year>/packet.json and packet.md, and every
request appends one line to runs/log.jsonl.

Manager step:
  1. the manager fills in employees/<id>/reviews/<year>/manager-form.md
     (rating, raise, comments, agree / agree with changes / disagree with the plan)
  2. code checks    - the form is complete; the raise is inside ABC's merit range
  3. checker        - Claude checks the rating, comments and raise are consistent with each
                      other and with the packet; it flags problems and never changes them
  4. plan reviser   - only for "agree with changes" or "disagree": revises the roadmap
The final review is saved as final-review.json and final-review.md.

Command line (the web page in stage 4 calls the same functions):
    python capstone/pipeline.py employee --employee E101 --target "Manager" --hours 5 --budget 1000
    python capstone/pipeline.py form --employee E101       # creates the blank manager form
    python capstone/pipeline.py manager --employee E101    # checks the form, writes the final review
"""

import argparse
import base64
import csv
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import anthropic

import guardrails
import knowledge

HERE = Path(__file__).resolve().parent
EMPLOYEES = HERE / "employees"
PROMPTS = HERE / "prompts"
LOG_FILE = HERE / "runs" / "log.jsonl"
KEY_FILE = HERE.parents[1] / "API-Key.txt"  # GBUS-562-course/API-Key.txt, outside the repo

MODEL = "claude-sonnet-5"  # change here to use another model
MAX_TOKENS = 16000
# Reasoning effort per specialist (low | medium | high). claude-sonnet-5 defaults to high;
# medium keeps a review to a few minutes. Raise one if its quality drops.
EFFORT = {"assessor": "medium", "planner": "medium", "reviewer": "medium",
          "checker": "medium", "reviser": "medium"}
MAX_REVISIONS = 1          # planner rewrites after a failed review
WORK_WEEKS_PER_YEAR = 48   # turns "hours per week" into a yearly allowance
ROADMAP_YEARS = 5

LEVELS = knowledge.LEVELS
RATINGS = ["Exceptional", "Exceeds Expectations", "Meets Expectations",
           "Partially Meets Expectations", "Does Not Meet Expectations"]
EXTERNAL_NOTE = ("This target role is outside ABC's career ladder, so its requirements come from "
                 "Claude's general knowledge and have not been checked against a source.")


# ------------------------------------------------------------------ JSON schemas (structured output)

def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


STR = {"type": "string"}
ASSESSOR_SCHEMA = _obj({
    "skills": {"type": "array", "items": _obj({
        "area": STR,
        "kind": {"type": "string", "enum": ["consulting", "technical"]},
        "vs_current_level": {"type": "string", "enum": ["below", "meets", "exceeds"]},
        "evidence": STR})},
    "strengths": {"type": "array", "items": STR},
    "performance_summary": STR,
    "goals": {"type": "array", "items": _obj({
        "goal": STR, "result": STR,
        "status": {"type": "string", "enum": ["Exceeded", "Met", "Met late", "Partially met", "Not met"]}})},
    "suggested_rating": {"type": "string", "enum": RATINGS},
    "rating_rationale": STR,
    "target_requirements": {"type": "array", "items": _obj({"area": STR, "requirement": STR})},
    "completed_training": {"type": "array", "items": STR},
    "gaps": {"type": "array", "items": _obj({
        "gap_id": STR, "skill_area": STR,
        "kind": {"type": "string", "enum": ["consulting", "technical"]},
        "current": STR, "needed": STR,
        "priority": {"type": "string", "enum": ["high", "medium", "low"]},
        "search_query": STR})},
})
PLANNER_SCHEMA = _obj({
    "gap_plans": {"type": "array", "items": _obj({
        "gap_id": STR,
        "recommendations": {"type": "array", "items": _obj({"catalog_id": STR, "why": STR})}})},
    "years": {"type": "array", "items": _obj({
        "year": {"type": "integer"}, "focus": STR,
        "catalog_ids": {"type": "array", "items": STR},
        "milestones": {"type": "array", "items": STR}})},
    "summary": STR,
})
REVIEWER_SCHEMA = _obj({
    "approved": {"type": "boolean"},
    "issues": {"type": "array", "items": _obj({
        "severity": {"type": "string", "enum": ["must fix", "suggestion"]},
        "section": {"type": "string", "enum": ["assessment", "performance", "gaps", "roadmap"]},
        "problem": STR, "fix": STR})},
    "note_to_employee": STR,
})
CHECKER_SCHEMA = _obj({
    "consistent": {"type": "boolean"},
    "flags": {"type": "array", "items": _obj({
        "severity": {"type": "string", "enum": ["warning", "note"]},
        "topic": {"type": "string", "enum": ["rating", "raise", "comments", "plan"]},
        "problem": STR, "suggestion": STR})},
    "summary": STR,
})
REVISER_SCHEMA = _obj({
    **PLANNER_SCHEMA["properties"],
    "added_gaps": ASSESSOR_SCHEMA["properties"]["gaps"],
    "changes_made": {"type": "array", "items": STR},
})


# ------------------------------------------------------------------ Claude calls, usage and the log

class ReviewError(Exception):
    """A request could not be completed (bad input, refusal, cut-off reply)."""


class Usage:
    """Totals across every Claude call made for one request. An optional progress
    callback is told the name of each specialist as its call starts (used by the web page)."""

    def __init__(self, progress=None):
        self.input_tokens = self.output_tokens = self.calls = 0
        self.seconds = 0.0
        self.progress = progress

    def add(self, u) -> None:
        self.input_tokens += (u.input_tokens + (u.cache_creation_input_tokens or 0)
                              + (u.cache_read_input_tokens or 0))
        self.output_tokens += u.output_tokens
        self.calls += 1


def load_api_key() -> str:
    """Read the key at run time; it is kept only in memory, never printed or saved."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return os.environ["ANTHROPIC_API_KEY"]
    if not KEY_FILE.exists():
        sys.exit(f"No API key: set ANTHROPIC_API_KEY or create {KEY_FILE.name} in the folder above the repo.")
    lines = [l.strip() for l in KEY_FILE.read_text(encoding="utf-8-sig").splitlines() if l.strip()]
    keys = [l for l in lines if l.startswith("sk-ant")]
    if len(keys) == 1:
        return keys[0]
    if len(lines) == 1 and " " not in lines[0]:
        return lines[0]
    sys.exit(f"Could not find a single API key in {KEY_FILE.name}.")


def make_client() -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=load_api_key())


def call_claude(client, usage: Usage, prompt_name: str, content: list, schema: dict) -> dict:
    """One specialist call with structured JSON output; adds its tokens and time to usage."""
    system = (PROMPTS / f"{prompt_name}.md").read_text(encoding="utf-8")
    if usage.progress:
        usage.progress(prompt_name)
    start = time.perf_counter()
    try:
        resp = client.messages.create(
            model=MODEL, max_tokens=MAX_TOKENS, system=system,
            messages=[{"role": "user", "content": content}],
            output_config={"effort": EFFORT[prompt_name], "format": {"type": "json_schema", "schema": schema}},
        )
    finally:
        usage.seconds += time.perf_counter() - start
    usage.add(resp.usage)
    if resp.stop_reason == "refusal":
        raise ReviewError(f"The {prompt_name} declined this request.")
    if resp.stop_reason == "max_tokens":
        raise ReviewError(f"The {prompt_name}'s reply was cut off (max_tokens).")
    return json.loads(next(b.text for b in resp.content if b.type == "text"))


def log_request(input_desc: dict, output: dict, usage: Usage) -> None:
    """Append one JSON line per request to runs/log.jsonl (no key, no file contents)."""
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    line = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": MODEL,
        "input": input_desc,
        "output": output,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "seconds": round(usage.seconds, 2),
    }
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


# ------------------------------------------------------------------ employee files and the target role

def employee_dir(employee_id: str) -> Path:
    if not re.fullmatch(r"E\d{3,}", employee_id or ""):
        raise ReviewError(f"Not a valid employee ID: {employee_id!r}")
    folder = EMPLOYEES / employee_id
    if not (folder / "profile.json").exists():
        raise ReviewError(f"No employee {employee_id} in {EMPLOYEES.name}/")
    return folder


def resume_file(folder: Path) -> Path:
    """The most recently updated resume (PDF or text)."""
    found = [p for p in (folder / "resume.pdf", folder / "resume.txt") if p.exists()]
    if not found:
        raise ReviewError(f"No resume.pdf or resume.txt in {folder.name}/")
    return max(found, key=lambda p: p.stat().st_mtime)


def resume_block(path: Path) -> dict:
    if path.suffix == ".pdf":
        return {"type": "document", "title": "Resume",
                "source": {"type": "base64", "media_type": "application/pdf",
                           "data": base64.standard_b64encode(path.read_bytes()).decode()}}
    return {"type": "text", "text": f"<resume>\n{path.read_text(encoding='utf-8')}\n</resume>"}


def read_doc(folder: Path, name: str) -> str:
    p = folder / name
    return p.read_text(encoding="utf-8") if p.exists() else "(not provided)"


SELF_ASSESSMENT_QUESTIONS = [
    "List your top 2-3 accomplishments from the past year.",
    "Which project or task are you most proud of, and what made it successful?",
    "What was one task or event that was harder than you thought it would be?",
    "Did you take on any responsibilities outside of your core job description? If so, what was the outcome?",
    "What new skills, tools, or knowledge did you gain during this period?",
    "Looking back, is there a project or situation you would handle differently today? Why?",
    "Which areas of your role do you feel most confident in, and where would you like more training or mentorship?",
    "What can I (as your manager) start, stop, or continue doing to better support your success?",
    "Do you feel you have the resources, tools, and clarity needed to do your best work?",
    "On a scale of 1-5, how likely are you to recommend ABC as a place to work?",
]
FEEDBACK_QUESTIONS = (8, 9)  # feedback for the manager, never used to judge performance
RECOMMEND_Q = 10              # recorded separately; never in the self-assessment, packet or final review
SHARED_QUESTIONS = range(1, RECOMMEND_Q)
RECOMMEND_FILE = HERE / "engagement" / "recommend-scores.csv"
RECOMMEND_FIELDS = ["employee_id", "review_year", "track", "score", "recorded_at"]


def self_assessment_text(profile: dict, answers: dict[int, str]) -> str:
    """The self-assessment file written from the guided form's answers (questions 1-9 only)."""
    lines = [f"# Self-Assessment {profile['review_year']} – {profile['name']} ({profile['employee_id']})", "",
             "*Answers to ABC's self-assessment questions, given in the review tool. Questions 8-9 are "
             "feedback for the manager. Question 10 is recorded separately and is not shared with the "
             "manager. Fictional employee (GBUS 562 course project).*", ""]
    for n in SHARED_QUESTIONS:
        lines += [f"## {n}. {SELF_ASSESSMENT_QUESTIONS[n - 1]}", "", answers.get(n, "").strip(), ""]
    return "\n".join(lines)


def self_assessment_answers(text: str) -> dict[int, str] | None:
    """The answers to questions 1-9 from a guided self-assessment file, or None if it is free-form."""
    found = re.findall(r"^## (\d+)\. [^\n]*\n(.*?)(?=^## \d+\. |\Z)", text, flags=re.M | re.S)
    answers = {int(n): a.strip() for n, a in found if int(n) in SHARED_QUESTIONS}
    return answers if sorted(answers) == list(SHARED_QUESTIONS) else None


def strip_recommend_answer(text: str) -> tuple[str, str | None]:
    """Remove a question-10 section from a self-assessment (e.g. an uploaded file).
    Returns the text without it and the answer that was removed, if any."""
    m = re.search(rf"^## {RECOMMEND_Q}\. [^\n]*\n(.*?)(?=^## \d+\. |\Z)", text, flags=re.M | re.S)
    if not m:
        return text, None
    return (text[:m.start()] + text[m.end():]).rstrip() + "\n", m.group(1).strip()


def record_recommend_score(profile: dict, score: str) -> None:
    """Save question 10 in its own file: one row per employee per review year (latest answer wins)."""
    rows = []
    if RECOMMEND_FILE.exists():
        with RECOMMEND_FILE.open(encoding="utf-8", newline="") as f:
            rows = [r for r in csv.DictReader(f)
                    if not (r["employee_id"] == profile["employee_id"] and r["review_year"] == str(profile["review_year"]))]
    rows.append({"employee_id": profile["employee_id"], "review_year": str(profile["review_year"]),
                 "track": profile["track"], "score": score,
                 "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    RECOMMEND_FILE.parent.mkdir(parents=True, exist_ok=True)
    with RECOMMEND_FILE.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=RECOMMEND_FIELDS)
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["review_year"], r["employee_id"])))


def recommend_score(employee_id: str, review_year: int) -> str | None:
    """The employee's recorded question-10 score for a year (used only to pre-fill their own form)."""
    if not RECOMMEND_FILE.exists():
        return None
    with RECOMMEND_FILE.open(encoding="utf-8", newline="") as f:
        return next((r["score"] for r in csv.DictReader(f)
                     if r["employee_id"] == employee_id and r["review_year"] == str(review_year)), None)


def check_self_assessment(answers: dict[int, str]) -> None:
    """Every question answered; question 10 is a whole number from 1 to 5."""
    missing = [str(n) for n in range(1, len(SELF_ASSESSMENT_QUESTIONS) + 1) if not answers.get(n, "").strip()]
    problems = [f"Please answer question{'s' if len(missing) > 1 else ''} {', '.join(missing)}."] if missing else []
    if answers.get(10, "").strip() and answers[10].strip() not in {"1", "2", "3", "4", "5"}:
        problems.append("Question 10 needs a score from 1 to 5.")
    if problems:
        raise ReviewError("The self-assessment isn't complete:\n- " + "\n- ".join(problems))


def ladder_level(target: str) -> str | None:
    """The ABC ladder level a target role names, or None if it is outside ABC's ladder.
    Accepts e.g. "Manager", "Senior Manager at ABC", "Data Science Principal"."""
    t = re.sub(r"\b(at|in|with|within)\s+abc(\s+consulting)?\b", "", target, flags=re.I)
    t = re.sub(r"\babc(\s+consulting)?\b", "", t, flags=re.I)
    for track in knowledge.TRACK_FILES:
        t = re.sub(rf"\b{track}\b", "", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(" ,.-").lower()
    return next((lvl for lvl in LEVELS if t == lvl.lower()), None)


def completed_ids(completed: list[str]) -> set[str]:
    """Catalog ids of training the employee has already completed (matched on title)."""
    norm = lambda s: re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    done = [norm(c) for c in completed]
    return {cid for cid, row in knowledge.catalog_by_id().items()
            if any(norm(row["title"]) in d for d in done)}


def rel(path: Path) -> str:
    """A path relative to the capstone folder when it is inside it (otherwise absolute)."""
    try:
        return path.relative_to(HERE).as_posix()
    except ValueError:
        return path.as_posix()


def tagged(tag: str, text: str) -> str:
    return f"<{tag}>\n{text.strip()}\n</{tag}>"


def chunks_text(chunks: list[dict]) -> str:
    return "\n\n".join(c["text"] for c in chunks)


# ------------------------------------------------------------------ roadmap arithmetic (done in code, not by Claude)

def build_roadmap(plan: dict, gaps: list[dict], hours_per_week: float, budget: float) -> dict:
    """Attach catalog details, sort each gap's recommendations free first, and total
    each year's hours and cost against the employee's limits."""
    catalog = knowledge.catalog_by_id()
    hours_cap = hours_per_week * WORK_WEEKS_PER_YEAR

    def item(cid: str) -> dict:
        c = catalog.get(cid)
        if c is None:
            return {"id": cid, "unknown": True}
        return {k: c[k] for k in ("id", "title", "provider", "kind", "cost_usd", "hours", "url")}

    plans = {p["gap_id"]: p for p in plan["gap_plans"]}
    gap_plans = []
    for g in gaps:
        recs = [{**item(r["catalog_id"]), "why": r["why"]} for r in plans.get(g["gap_id"], {}).get("recommendations", [])]
        recs.sort(key=lambda r: (r.get("cost_usd", 1e9), r.get("provider") != "ABC Academy"))
        gap_plans.append({**g, "recommendations": recs})

    years, seen = [], set()
    for y in sorted(plan["years"], key=lambda y: y["year"]):
        items = [item(cid) for cid in y["catalog_ids"]]
        outside = sum(i.get("hours", 0) for i in items if i.get("kind") != "stretch assignment")
        at_work = sum(i.get("hours", 0) for i in items if i.get("kind") == "stretch assignment")
        cost = sum(i.get("cost_usd", 0) for i in items)
        repeats = [cid for cid in y["catalog_ids"] if cid in seen]
        seen.update(y["catalog_ids"])
        years.append({**y, "items": items, "hours_outside_work": outside, "stretch_hours_at_work": at_work,
                      "cost_usd": cost, "over_hours": outside > hours_cap, "over_budget": cost > budget,
                      "repeated_ids": repeats})

    unknown = sorted({i["id"] for y in years for i in y["items"] if i.get("unknown")} |
                     {r["id"] for g in gap_plans for r in g["recommendations"] if r.get("unknown")})
    return {"gap_plans": gap_plans, "years": years, "summary": plan["summary"],
            "hours_per_year_allowed": hours_cap, "budget_per_year": budget, "unknown_ids": unknown}


# ------------------------------------------------------------------ the employee step

def run_employee_step(employee_id: str, target_role: str, hours_per_week: float,
                      budget_per_year: float, client: anthropic.Anthropic | None = None,
                      progress=None) -> dict:
    """Generate the draft review packet for one employee. Logs the request either way."""
    usage = Usage(progress)
    input_desc = {"step": "employee", "employee_id": employee_id, "target_role": target_role,
                  "hours_per_week": hours_per_week, "budget_per_year": budget_per_year}
    try:
        packet = _employee_pipeline(employee_id, target_role, hours_per_week, budget_per_year,
                                    client or make_client(), usage, input_desc)
    except Exception as e:
        log_request(input_desc, {"error": f"{type(e).__name__}: {e}"}, usage)
        raise
    log_request(input_desc, {
        "packet": packet["files"]["markdown"],
        "suggested_rating": packet["assessment"]["suggested_rating"],
        "gaps": len(packet["assessment"]["gaps"]),
        "reviewer_approved": packet["review"]["approved"],
        "revisions": packet["review"]["revisions"],
        "held": packet["guardrails"]["held"],
        "held_because": packet["guardrails"]["held_because"],
        "claude_calls": usage.calls,
    }, usage)
    return packet


def _employee_pipeline(employee_id, target_role, hours_per_week, budget, client, usage, input_desc) -> dict:
    folder = employee_dir(employee_id)
    target_role = (target_role or "").strip()
    if not target_role:
        raise ReviewError("Please give the role you want in five years.")
    if not 0 <= hours_per_week <= 40:
        raise ReviewError("Hours per week must be between 0 and 40.")
    if budget < 0:
        raise ReviewError("The yearly budget can't be negative.")

    profile = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
    level, track = profile["level"], profile["track"]
    level_idx = LEVELS.index(level)
    resume = resume_file(folder)
    docs = {name: read_doc(folder, name) for name in ("self-assessment.md", "goals-results.md", "mid-year-notes.md")}
    # Question 10 never reaches Claude, the packet or the manager, even if a file still contains it.
    docs["self-assessment.md"] = strip_recommend_answer(docs["self-assessment.md"])[0]
    input_desc["files"] = [resume.name, *docs]

    # --- RAG: framework excerpts for the current, next and target levels
    knowledge.ensure_index()
    target_level = ladder_level(target_role)
    framework = [tagged("framework_current_level", chunks_text(knowledge.framework_for(level, track)))]
    if level_idx + 1 < len(LEVELS):
        framework.append(tagged("framework_next_level", chunks_text(knowledge.framework_for(LEVELS[level_idx + 1], track))))
    if target_level:
        framework.append(tagged("framework_target_level", chunks_text(knowledge.framework_for(target_level, track))))
    else:
        framework.append(tagged("nearest_abc_benchmarks_for_external_role",
                                chunks_text(knowledge.nearest_benchmarks(target_role, track))))
    framework.append(tagged("abc_rating_scale_and_policies", chunks_text(knowledge.policy_chunks())))

    target_line = (f'<target_role on_abc_ladder="{"yes" if target_level else "no"}">{target_role}</target_role>')
    source_docs = "\n\n".join([
        tagged("self_assessment", docs["self-assessment.md"]),
        tagged("goals_and_results", docs["goals-results.md"]),
        tagged("manager_mid_year_notes", docs["mid-year-notes.md"]),
    ])
    profile_text = tagged("employee_profile", json.dumps(
        {k: profile[k] for k in ("employee_id", "name", "level", "track", "start_date", "review_year")}, indent=2))

    # --- 1. skills assessor
    assessor_input = [
        resume_block(resume),
        {"type": "text", "text": "\n\n".join([profile_text, target_line, *framework, source_docs])},
    ]
    assessment = call_claude(client, usage, "assessor",
                             assessor_input + [{"type": "text", "text": "Write the assessment."}], ASSESSOR_SCHEMA)
    if not assessment["gaps"]:
        raise ReviewError("The assessor found no skills gaps, so there is nothing to plan.")

    limits = (f"<limits>\nHours per week outside work: {hours_per_week:g} "
              f"(= {hours_per_week * WORK_WEEKS_PER_YEAR:g} hours a year)\n"
              f"Budget per year: ${budget:,.0f}\nRoadmap length: {ROADMAP_YEARS} years\n</limits>")

    def planning_input(assessment: dict) -> tuple[set, str]:
        """2. RAG: training candidates for each gap, minus anything already completed; the planner's input."""
        done = completed_ids(assessment["completed_training"])
        candidates = {}
        for g in assessment["gaps"]:
            found = knowledge.catalog_candidates(f"{g['skill_area']}: {g['search_query']}", track, level_idx)
            candidates[g["gap_id"]] = [{k: c[k] for k in ("id", "title", "provider", "kind", "cost_usd", "hours",
                                                           "min_level", "max_level")}
                                       for c in found if c["id"] not in done]
        return done, "\n\n".join([
            profile_text, target_line, limits,
            tagged("skills_gaps", json.dumps(assessment["gaps"], indent=2)),
            tagged("training_candidates_by_gap", json.dumps(candidates, indent=2)),
        ])

    def new_plan(planner_input: str) -> dict:
        return call_claude(client, usage, "planner",
                           [{"type": "text", "text": planner_input + "\n\nBuild the roadmap."}], PLANNER_SCHEMA)

    # --- 3. career planner, 4. reviewer (one revision round each for the assessor and the planner)
    done_ids, planner_input = planning_input(assessment)
    plan = new_plan(planner_input)
    roadmap = build_roadmap(plan, assessment["gaps"], hours_per_week, budget)
    revisions = {"assessor": 0, "planner": 0}
    while True:
        draft = {"target_role": target_role, "target_on_abc_ladder": bool(target_level),
                 "assessment": assessment, "roadmap": roadmap}
        # the reviewer sees the same framework excerpts as the assessor, so it can check level expectations
        review = call_claude(client, usage, "reviewer", [
            resume_block(resume),
            {"type": "text", "text": "\n\n".join([profile_text, limits, *framework, source_docs,
                                                  tagged("draft_packet", json.dumps(draft, indent=2)),
                                                  "Review the draft."])},
        ], REVIEWER_SCHEMA)
        must_fix = [i for i in review["issues"] if i["severity"] == "must fix"]
        assessor_fixes = [i for i in must_fix if i["section"] in ("assessment", "performance")]
        planner_fixes = [i for i in must_fix if i["section"] in ("gaps", "roadmap")]
        fix_assessment = bool(assessor_fixes) and revisions["assessor"] < MAX_REVISIONS
        fix_plan = bool(planner_fixes) and revisions["planner"] < MAX_REVISIONS
        if review["approved"] or not (fix_assessment or fix_plan):
            break
        if fix_assessment:
            revisions["assessor"] += 1
            revised = call_claude(client, usage, "assessor", assessor_input + [{"type": "text", "text": "\n\n".join([
                tagged("your_previous_assessment", json.dumps(assessment, indent=2)),
                tagged("reviewer_feedback", json.dumps(assessor_fixes, indent=2)),
                "Revise the assessment to fix every issue in the reviewer feedback. Keep everything else, "
                "including the gaps, unless a fix requires changing it. Write it as if it were the first "
                "draft: never mention the review, the reviewer, an earlier version or what changed."])}], ASSESSOR_SCHEMA)
            if revised["gaps"]:
                gaps_changed = revised["gaps"] != assessment["gaps"] or \
                    revised["completed_training"] != assessment["completed_training"]
                assessment = revised
                if gaps_changed:  # the old plan was built for other gaps, so plan again from scratch
                    done_ids, planner_input = planning_input(assessment)
                    plan, fix_plan = new_plan(planner_input), False
        if fix_plan:
            revisions["planner"] += 1
            plan = call_claude(client, usage, "planner", [{"type": "text", "text": "\n\n".join([
                planner_input,
                tagged("your_previous_plan", json.dumps(plan, indent=2)),
                tagged("reviewer_feedback", json.dumps(planner_fixes, indent=2)),
                "Revise the roadmap to fix every issue in the reviewer feedback."])}], PLANNER_SCHEMA)
        roadmap = build_roadmap(plan, assessment["gaps"], hours_per_week, budget)
    revisions = revisions["assessor"] + revisions["planner"]

    # --- save the packet
    out_dir = folder / "reviews" / str(profile["review_year"])
    out_dir.mkdir(parents=True, exist_ok=True)
    packet = {
        "status": "draft",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": MODEL,
        "employee": profile,
        "request": {"target_role": target_role, "hours_per_week": hours_per_week, "budget_per_year": budget,
                    "resume_file": resume.name},
        "target": {"role": target_role, "on_abc_ladder": bool(target_level), "abc_level": target_level,
                   "requirements_source": "ABC career framework" if target_level else EXTERNAL_NOTE},
        "self_assessment": docs["self-assessment.md"],
        "assessment": assessment,
        "roadmap": roadmap,
        "review": {**review, "revisions": revisions},
        "files": {"json": rel(out_dir / "packet.json"),
                  "markdown": rel(out_dir / "packet.md")},
    }
    # --- code guardrails: hold the packet if anything breaks the rules
    held_because = guardrails.check_packet(packet, done_ids)
    packet["guardrails"] = {"held": bool(held_because), "held_because": held_because}
    packet["status"] = "held" if held_because else "draft"
    (out_dir / "packet.json").write_text(json.dumps(packet, indent=2, ensure_ascii=False), encoding="utf-8")
    (out_dir / "packet.md").write_text(render_packet(packet), encoding="utf-8")
    return packet


# ------------------------------------------------------------------ the manager step

PLAN_DECISIONS = ["agree", "agree with changes", "disagree"]
MERIT_FILE = knowledge.ABC_DIR / "merit-table.csv"
FORM_NAME = "manager-form.md"


def review_dir(employee_id: str) -> Path:
    folder = employee_dir(employee_id)
    profile = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
    return folder / "reviews" / str(profile["review_year"])


def load_packet(employee_id: str) -> dict:
    path = review_dir(employee_id) / "packet.json"
    if not path.exists():
        raise ReviewError(f"{employee_id} has no review packet yet; the employee step must run first.")
    return json.loads(path.read_text(encoding="utf-8"))


def merit_table() -> dict[str, tuple[float, float]]:
    with MERIT_FILE.open(encoding="utf-8", newline="") as f:
        return {r["rating"]: (float(r["min_raise_pct"]), float(r["max_raise_pct"])) for r in csv.DictReader(f)}


def merit_text() -> str:
    return "; ".join(f"{k}: {lo:g}–{hi:g}%" for k, (lo, hi) in merit_table().items())


FORM_FIELDS = ("rating", "raise_pct", "plan_decision", "year_comments", "plan_comments")


def form_text(packet: dict, fields: dict) -> str:
    """The manager form file, filled with the given field values (blank where missing)."""
    e = packet["employee"]
    v = {k: str(fields.get(k) or "").strip() for k in FORM_FIELDS}
    sp = lambda s: f" {s}" if s else ""
    return f"""# Manager Form {e['review_year']} – {e['name']} ({e['employee_id']})

*Fill in the three fields and the two comment sections, then run the manager step. ABC Consulting and this employee are fictional (GBUS 562 course project).*

Rating:{sp(v['rating'])}
<!-- One of: {', '.join(RATINGS)}. The employee's draft suggested: {packet['assessment']['suggested_rating']}. -->

Raise percent:{sp(v['raise_pct'])}
<!-- A number, such as 3.5. ABC's merit ranges: {merit_text()}. -->

Plan decision:{sp(v['plan_decision'])}
<!-- One of: agree, agree with changes, disagree. -->

## Comments on the past year

<!-- Required. How well did the employee perform this year? -->
{v['year_comments']}

## Comments on the development plan

<!-- Required for "agree with changes" or "disagree": say what should change. -->
{v['plan_comments']}
"""


def new_manager_form(employee_id: str) -> Path:
    """Create the blank manager form next to the packet (never overwrites a filled-in form)."""
    path = review_dir(employee_id) / FORM_NAME
    if not path.exists():
        path.write_text(form_text(load_packet(employee_id), {}), encoding="utf-8")
    return path


def save_manager_form(employee_id: str, fields: dict) -> Path:
    """Write the manager form from field values (used by the web page)."""
    path = review_dir(employee_id) / FORM_NAME
    path.write_text(form_text(load_packet(employee_id), fields), encoding="utf-8")
    return path


def form_fields(text: str) -> dict:
    """The form's raw field values, without checking them (used to pre-fill the web page)."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)

    def field(name: str) -> str:
        m = re.search(rf"^{name}:[ \t]*(.*)$", text, flags=re.M | re.I)
        return m.group(1).strip() if m else ""

    sections = {h.split("\n", 1)[0].strip().lower(): (h.split("\n", 1)[1].strip() if "\n" in h else "")
                for h in re.split(r"^## ", text, flags=re.M)[1:]}
    return {"rating": field("Rating"), "raise_pct": field("Raise percent"),
            "plan_decision": field("Plan decision"),
            "year_comments": sections.get("comments on the past year", ""),
            "plan_comments": sections.get("comments on the development plan", "")}


def mark_sent(employee_id: str, send_held: bool = False) -> dict:
    """Put the employee's draft packet in the manager's queue. A packet held by the guardrails
    is only sent when the employee chooses to send it anyway (the reasons stay in the packet)."""
    path = review_dir(employee_id) / "packet.json"
    packet = load_packet(employee_id)
    held = packet.get("guardrails", {}).get("held_because", [])
    if held and not send_held:
        raise ReviewError("This draft was held by the guardrails:\n- " + "\n- ".join(held) +
                          "\nRegenerate it, or choose Send anyway (your manager will see why it was held).")
    packet["status"] = "sent"
    packet["sent_with_guardrail_hold"] = bool(held)
    packet["sent_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path.write_text(json.dumps(packet, indent=2, ensure_ascii=False), encoding="utf-8")
    new_manager_form(employee_id)
    return packet


def parse_manager_form(text: str) -> dict:
    """Read the form's fields; raise ReviewError listing everything missing or invalid."""
    f = form_fields(text)
    problems = []

    raw = f["rating"]
    matches = [r for r in RATINGS if r.lower() == raw.lower()] or \
              [r for r in RATINGS if raw and r.lower().startswith(raw.lower())]
    rating = matches[0] if len(matches) == 1 else None
    if not rating:
        problems.append(f"Rating must be one of: {', '.join(RATINGS)}.")

    raise_pct = None
    try:
        raise_pct = float(f["raise_pct"].rstrip("%").strip())
        if not 0 <= raise_pct <= 20:
            problems.append("Raise percent must be between 0 and 20.")
    except ValueError:
        problems.append("Raise percent must be a number, such as 3.5.")

    decision = f["plan_decision"].lower()
    if decision not in PLAN_DECISIONS:
        problems.append(f"Plan decision must be one of: {', '.join(PLAN_DECISIONS)}.")

    year_comments, plan_comments = f["year_comments"], f["plan_comments"]
    if not year_comments:
        problems.append("Add comments on the past year.")
    if decision in ("agree with changes", "disagree") and not plan_comments:
        problems.append(f'Say what should change in "Comments on the development plan" (decision: {decision}).')

    if problems:
        raise ReviewError("The manager form isn't complete:\n- " + "\n- ".join(problems))
    return {"rating": rating, "raise_pct": raise_pct, "plan_decision": decision,
            "year_comments": year_comments, "plan_comments": plan_comments}


def run_manager_step(employee_id: str, client: anthropic.Anthropic | None = None, progress=None) -> dict:
    """Check the manager's form and write the final review. Logs the request either way."""
    usage = Usage(progress)
    input_desc = {"step": "manager", "employee_id": employee_id}
    try:
        final = _manager_pipeline(employee_id, client, usage, input_desc)
    except Exception as e:
        log_request(input_desc, {"error": f"{type(e).__name__}: {e}"}, usage)
        raise
    log_request(input_desc, {
        "final_review": final["files"]["markdown"],
        "status": final["status"],
        "warnings": sum(f["severity"] == "warning" for f in final["checks"]["flags"]),
        "notes": sum(f["severity"] == "note" for f in final["checks"]["flags"]),
        "plan_revised": final["plan"]["revised"],
        "claude_calls": usage.calls,
    }, usage)
    return final


def _manager_pipeline(employee_id, client, usage, input_desc) -> dict:
    packet = load_packet(employee_id)
    out_dir = review_dir(employee_id)
    form_path = out_dir / FORM_NAME
    if not form_path.exists():
        raise ReviewError(f"No manager form yet. Create it with: python capstone/pipeline.py form --employee {employee_id}")
    form = parse_manager_form(form_path.read_text(encoding="utf-8"))
    input_desc.update(rating=form["rating"], raise_pct=form["raise_pct"], plan_decision=form["plan_decision"],
                      files=["packet.json", FORM_NAME])
    client = client or make_client()
    e, a, req = packet["employee"], packet["assessment"], packet["request"]
    flags = []
    lo, hi = merit_table()[form["rating"]]
    done = completed_ids(a["completed_training"])

    # --- consistency checker
    knowledge.ensure_index()
    rating_scale = next(c["text"] for c in knowledge.policy_chunks() if c["kind"] == "rating")
    profile_text = tagged("employee_profile", json.dumps(
        {k: e[k] for k in ("employee_id", "name", "level", "track", "manager")}, indent=2))
    draft_summary = {k: a[k] for k in ("skills", "strengths", "performance_summary", "goals",
                                       "suggested_rating", "rating_rationale")}
    plan_summary = {"target_role": packet["target"]["role"], "summary": packet["roadmap"]["summary"],
                    "years": [{k: y[k] for k in ("year", "focus", "catalog_ids", "milestones")}
                              for y in packet["roadmap"]["years"]]}
    check = call_claude(client, usage, "checker", [{"type": "text", "text": "\n\n".join([
        profile_text,
        tagged("abc_rating_scale", rating_scale),
        tagged("abc_merit_ranges", merit_text()),
        tagged("employee_draft_assessment", json.dumps(draft_summary, indent=2)),
        tagged("employee_draft_plan", json.dumps(plan_summary, indent=2)),
        tagged("employee_self_assessment", packet.get("self_assessment") or "(not provided)"),
        tagged("manager_mid_year_notes", read_doc(employee_dir(employee_id), "mid-year-notes.md")),
        tagged("manager_form", json.dumps(form, indent=2)),
        "Check the manager's form."])}], CHECKER_SCHEMA)
    flags += [{**f, "source": "checker"} for f in check["flags"]]

    # --- plan reviser (only when the manager asks for changes or disagrees)
    gaps, roadmap, changes = a["gaps"], packet["roadmap"], []
    if form["plan_decision"] != "agree":
        track, level_idx = e["track"], LEVELS.index(e["level"])
        keep =("id", "title", "provider", "kind", "cost_usd", "hours", "min_level", "max_level")
        candidates = {}
        for g in gaps:
            candidates[g["gap_id"]] = [{k: c[k] for k in keep} for c in knowledge.catalog_candidates(
                f"{g['skill_area']}: {g['search_query']}", track, level_idx) if c["id"] not in done]
        candidates["for_manager_comments"] = [{k: c[k] for k in keep} for c in knowledge.catalog_candidates(
            form["plan_comments"], track, level_idx) if c["id"] not in done]
        current = {"gap_plans": [{"gap_id": g["gap_id"], "recommendations": [
                       {"catalog_id": r["id"], "why": r["why"]} for r in g["recommendations"]]}
                       for g in roadmap["gap_plans"]],
                   "years": [{k: y[k] for k in ("year", "focus", "catalog_ids", "milestones")} for y in roadmap["years"]],
                   "summary": roadmap["summary"]}
        limits = (f"<limits>\nHours per week outside work: {req['hours_per_week']:g} "
                  f"(= {req['hours_per_week'] * WORK_WEEKS_PER_YEAR:g} hours a year)\n"
                  f"Budget per year: ${req['budget_per_year']:,.0f}\nRoadmap length: {ROADMAP_YEARS} years\n</limits>")
        revised = call_claude(client, usage, "reviser", [{"type": "text", "text": "\n\n".join([
            profile_text,
            f"<target_role>{packet['target']['role']}</target_role>",
            limits,
            tagged("skills_gaps", json.dumps(gaps, indent=2)),
            tagged("current_plan", json.dumps(current, indent=2)),
            tagged("manager_decision", form["plan_decision"]),
            tagged("manager_plan_comments", form["plan_comments"]),
            tagged("training_candidates", json.dumps(candidates, indent=2)),
            "Revise the plan as the manager asks."])}], REVISER_SCHEMA)
        gaps = gaps + revised["added_gaps"]
        roadmap = build_roadmap(revised, gaps, req["hours_per_week"], req["budget_per_year"])
        changes = revised["changes_made"]

    # --- code guardrails: merit range, manager comments, and the revised plan
    flags = guardrails.check_final(form, (lo, hi), roadmap, changes, done,
                                   revised=form["plan_decision"] != "agree",
                                   self_assessment=packet.get("self_assessment")) + flags
    warnings = [f for f in flags if f["severity"] == "warning"]
    final = {
        "status": "check before sharing" if warnings else "ready to share",
        "finalized_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": MODEL,
        "employee": e,
        "manager_form": form,
        "merit_range": [lo, hi],
        "checks": {"consistent": check["consistent"] and not warnings, "summary": check["summary"], "flags": flags},
        "plan": {"decision": form["plan_decision"], "revised": form["plan_decision"] != "agree", "changes_made": changes},
        "target": packet["target"],
        "request": req,
        "self_assessment": packet.get("self_assessment"),
        "assessment": {**a, "gaps": gaps},
        "roadmap": roadmap,
        "packet_generated_at": packet["generated_at"],
        "files": {"json": rel(out_dir / "final-review.json"),
                  "markdown": rel(out_dir / "final-review.md")},
    }
    (out_dir / "final-review.json").write_text(json.dumps(final, indent=2, ensure_ascii=False), encoding="utf-8")
    (out_dir / "final-review.md").write_text(render_final(final), encoding="utf-8")
    return final


# ------------------------------------------------------------------ Markdown rendering

def _money(x: float) -> str:
    return "free" if x == 0 else f"${x:,.0f}"


def _cell(s) -> str:
    return str(s).replace("|", "/").replace("\n", " ")


def _header_lines(e: dict, target: dict, req: dict, roadmap: dict) -> list[str]:
    return [
        f"- **Current level:** {e['level']}, {e['track']} track",
        f"- **Target role in five years:** {target['role']}" + ("" if target["on_abc_ladder"] else " (outside ABC's ladder)"),
        f"- **Development limits:** {req['hours_per_week']:g} hours a week outside work "
        f"({roadmap['hours_per_year_allowed']:g} a year); {_money(roadmap['budget_per_year'])} a year",
        "",
    ]


def _assessment_lines(a: dict, h: str = "##") -> list[str]:
    return [
        f"{h} Skills assessment (against the current level)", "",
        "| Skill area | Type | Versus current level | Evidence |", "|---|---|---|---|",
        *[f"| {_cell(s['area'])} | {s['kind']} | {s['vs_current_level']} | {_cell(s['evidence'])} |" for s in a["skills"]],
        "",
        "**Strengths:** " + "; ".join(a["strengths"]), "",
        "**Training already completed:** " + ("; ".join(a["completed_training"]) or "none listed"), "",
        f"{h} Performance over the past year", "",
        a["performance_summary"], "",
        "| Goal | Result | Status |", "|---|---|---|",
        *[f"| {_cell(g['goal'])} | {_cell(g['result'])} | {g['status']} |" for g in a["goals"]],
        "",
        f"**Suggested rating:** {a['suggested_rating']} *(a suggestion only; the manager sets the rating)*", "",
        a["rating_rationale"], "",
    ]


def _roadmap_lines(target: dict, a: dict, r: dict, h: str = "##") -> list[str]:
    lines = [f"{h} Roadmap to the five-year role", "", f"{h}# What the target role requires", ""]
    if not target["on_abc_ladder"]:
        lines += [f"> {EXTERNAL_NOTE}", ""]
    lines += [f"- **{t['area']}:** {t['requirement']}" for t in a["target_requirements"]]
    lines += ["", f"{h}# Skills gaps and recommended training (free first)", ""]
    for g in r["gap_plans"]:
        lines += [f"**{g['gap_id']}. {g['skill_area']}** ({g['priority']} priority)", "",
                  f"- Now: {g['current']}", f"- Needed: {g['needed']}", ""]
        if g["recommendations"]:
            lines += ["| Training | Provider | Cost | Hours | Why |", "|---|---|---|---|---|"]
            for rec in g["recommendations"]:
                if rec.get("unknown"):
                    lines.append(f"| {rec['id']} (not in catalog) | | | | {_cell(rec['why'])} |")
                    continue
                title = f"[{rec['title']}]({rec['url']})" if rec["url"] else rec["title"]
                lines.append(f"| {rec['id']}: {_cell(title)} | {_cell(rec['provider'])} | {_money(rec['cost_usd'])} "
                             f"| {rec['hours']:g} | {_cell(rec['why'])} |")
        else:
            lines.append("*No training recommended for this gap.*")
        lines.append("")
    lines += [f"{h}# Year-by-year plan", "",
              f"| Year | Focus | Training | Hours outside work (limit {r['hours_per_year_allowed']:g}) "
              f"| Stretch hours at work | Cost | Milestones |", "|---|---|---|---|---|---|---|"]
    for y in r["years"]:
        items = ", ".join(i["id"] for i in y["items"]) or "–"
        lines.append(f"| {y['year']} | {_cell(y['focus'])} | {items} | {y['hours_outside_work']:g}"
                     f"{' ⚠ over limit' if y['over_hours'] else ''} | {y['stretch_hours_at_work']:g} "
                     f"| {_money(y['cost_usd'])}{' ⚠ over budget' if y['over_budget'] else ''} "
                     f"| {_cell('; '.join(y['milestones']))} |")
    lines += ["", "*Stretch assignments happen during work time, so their hours don't count toward the "
              "outside-work limit.*", "", r["summary"], ""]
    if r["unknown_ids"]:
        lines += [f"⚠ Not in the catalog: {', '.join(r['unknown_ids'])}", ""]
    return lines


def _self_assessment_lines(text: str | None, h: str = "##") -> list[str]:
    """The employee's own self-assessment, with its headings moved below this section's.
    Question 10 is removed here too, so it can never appear in a packet or final review."""
    if not text:
        return []
    text = strip_recommend_answer(text)[0]
    body = [l for l in text.strip().splitlines() if not l.startswith("# ")]
    body = [("#" * len(h)) + "#" + l[2:] if l.startswith("## ") else l for l in body]
    return [f"{h} Employee's self-assessment", "", *body, ""]


def render_packet(p: dict) -> str:
    e, a, r, rv = p["employee"], p["assessment"], p["roadmap"], p["review"]
    lines = [
        f"# Annual Review Packet {e['review_year']} – {e['name']} ({e['employee_id']})", "",
        "*DRAFT prepared by the employee with ABC's review tool, for their manager. "
        "ABC Consulting and this employee are fictional (GBUS 562 course project).*", "",
        *(["## Held by the guardrails", "",
           "The tool's code checks found problems in this draft. Regenerate it, or send it anyway and "
           "your manager will see these reasons:", "",
           *[f"- ⚠ {reason}" for reason in p["guardrails"]["held_because"]], ""]
          if p.get("guardrails", {}).get("held") else []),
        *_header_lines(e, p["target"], p["request"], r),
        *_assessment_lines(a),
        *_roadmap_lines(p["target"], a, r),
        *_self_assessment_lines(p.get("self_assessment")),
        "## Reviewer notes", "",
        f"Reviewed by the tool's reviewer: **{'approved' if rv['approved'] else 'not approved'}**"
        f" after {rv['revisions']} revision{'s' if rv['revisions'] != 1 else ''}.", "",
    ]
    lines += [f"- *{i['severity']}* ({i['section']}): {i['problem']} Fix: {i['fix']}" for i in rv["issues"]] or ["- No issues."]
    lines += ["", rv["note_to_employee"], ""]
    return "\n".join(lines)


def render_final(f: dict) -> str:
    e, form, plan = f["employee"], f["manager_form"], f["plan"]
    lo, hi = f["merit_range"]
    warnings = [x for x in f["checks"]["flags"] if x["severity"] == "warning"]
    notes = [x for x in f["checks"]["flags"] if x["severity"] == "note"]
    lines = [
        f"# Annual Review {e['review_year']} – {e['name']} ({e['employee_id']})", "",
        f"*FINAL review, completed by {e['manager']}. ABC Consulting and this employee are fictional "
        "(GBUS 562 course project).*", "",
    ]
    if warnings or notes:
        lines += ["## Checks for the manager", "",
                  ("**Check before sharing:** resolve the warnings below, update the manager form and finalize again. "
                   if warnings else "No warnings. ") + "This section is for the manager.", ""]
        lines += [f"- ⚠ **Warning** ({x['topic']}): {x['problem']} *{x['suggestion']}*" for x in warnings]
        lines += [f"- Note ({x['topic']}): {x['problem']} *{x['suggestion']}*" for x in notes]
        lines += ["", f.get("checks", {}).get("summary", ""), ""]
    lines += [
        *_header_lines(e, f["target"], f["request"], f["roadmap"]),
        "## Manager's assessment", "",
        f"- **Rating:** {form['rating']} (the employee's draft suggested {f['assessment']['suggested_rating']})",
        f"- **Raise:** {form['raise_pct']:g}% (ABC's merit range for {form['rating']}: {lo:g}–{hi:g}%)", "",
        "**Comments on the past year**", "", form["year_comments"], "",
        "## Development plan", "",
        f"**Manager's decision:** {plan['decision']}", "",
    ]
    if form["plan_comments"]:
        lines += ["**Manager's comments on the plan**", "", form["plan_comments"], ""]
    if plan["revised"]:
        lines += ["**Changes made to the employee's draft plan**", "",
                  *([f"- {c}" for c in plan["changes_made"]] or ["- No changes were needed."]), ""]
    lines += _roadmap_lines(f["target"], f["assessment"], f["roadmap"], h="###")
    lines += ["## Employee's self-review (from the draft packet)", "",
              *_assessment_lines(f["assessment"], h="###"),
              *_self_assessment_lines(f.get("self_assessment"), h="###")]
    return "\n".join(lines)


# ------------------------------------------------------------------ command line

def main() -> None:
    parser = argparse.ArgumentParser(description="ABC Consulting annual review tool")
    sub = parser.add_subparsers(dest="step", required=True)
    emp = sub.add_parser("employee", help="generate the employee's draft review packet")
    emp.add_argument("--employee", required=True, help="employee ID, e.g. E101")
    emp.add_argument("--target", required=True, help="the role wanted in five years")
    emp.add_argument("--hours", type=float, required=True, help="hours per week available outside work")
    emp.add_argument("--budget", type=float, required=True, help="development budget per year, in dollars")
    for name, text in [("form", "create the blank manager form"), ("manager", "check the manager form and finalize")]:
        sub.add_parser(name, help=text).add_argument("--employee", required=True, help="employee ID, e.g. E101")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    try:
        if args.step == "form":
            path = new_manager_form(args.employee)
            print(f"Manager form: {rel(path)}")
            return
        if args.step == "employee":
            packet = run_employee_step(args.employee, args.target, args.hours, args.budget)
            a, rv = packet["assessment"], packet["review"]
            print(f"Saved {packet['files']['markdown']}")
            print(f"Suggested rating: {a['suggested_rating']}; {len(a['gaps'])} gaps; reviewer "
                  f"{'approved' if rv['approved'] else 'did not approve'} after {rv['revisions']} revision(s)")
        else:
            final = run_manager_step(args.employee)
            flags = final["checks"]["flags"]
            print(f"Saved {final['files']['markdown']}")
            print(f"Status: {final['status']}; {sum(x['severity'] == 'warning' for x in flags)} warning(s), "
                  f"{sum(x['severity'] == 'note' for x in flags)} note(s); plan "
                  f"{'revised' if final['plan']['revised'] else 'kept as drafted'}")
            for x in flags:
                print(f"  {x['severity']} ({x['topic']}): {x['problem']}")
    except ReviewError as e:
        sys.exit(str(e))
    except anthropic.AuthenticationError:
        sys.exit("Authentication failed - check the API key.")
    except anthropic.RateLimitError:
        sys.exit("Rate limited by the API - wait a moment and try again.")
    except anthropic.APIStatusError as e:
        sys.exit(f"API error {e.status_code}: {e.message}")
    except anthropic.APIConnectionError:
        sys.exit("Could not reach the Anthropic API - check your connection.")
    with LOG_FILE.open(encoding="utf-8") as f:
        last = json.loads(f.readlines()[-1])
    print(f"Logged: {last['input_tokens']:,} input + {last['output_tokens']:,} output tokens, {last['seconds']} s")


if __name__ == "__main__":
    main()
