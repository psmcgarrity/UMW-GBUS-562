"""ABC Consulting annual review tool - local web page.

    python capstone/app.py        then open http://localhost:5000

Two tabs:
  Employee - pick your ID, update your resume and self-assessment, give your five-year
             target role, hours per week and yearly budget, Generate the draft packet,
             then Send to manager.
  Manager  - pick a packet from the queue, fill in the short form (saved as
             manager-form.md), then Finalize to get the checked final review.

Runs only on this computer (127.0.0.1). The API key is read by pipeline.py on the
server and is never sent to the browser or written to any file.
"""

import json
import re
import threading
import time
import uuid
from pathlib import Path

import anthropic
import markdown
from flask import Flask, abort, jsonify, render_template, request

import guardrails
import pipeline

app = Flask(__name__)


def raise_request_error(text: str) -> str | None:
    """The message refusing a self-assessment that asks for a specific raise, or None."""
    asks = guardrails.raise_requests(text)
    if not asks:
        return None
    return ("The self-assessment can't ask for a specific raise. Raises are set by your manager using ABC's "
            f"merit table. Please remove: \"{asks[0]}\"")
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5 MB uploads

STEP_LABELS = {
    "assessor": "Skills assessor: assessing skills and the year",
    "planner": "Career planner: building the five-year roadmap",
    "reviewer": "Reviewer: checking the draft",
    "checker": "Consistency checker: checking the manager's form",
    "reviser": "Plan reviser: revising the plan as the manager asked",
}
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


@app.after_request
def security_headers(resp):
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


# ------------------------------------------------------------------ helpers

def md_to_html(text: str) -> str:
    """Render a packet or review. Raw HTML in the text is escaped, and only http(s) links are kept."""
    html = markdown.markdown(text.replace("<", "&lt;"), extensions=["tables"])
    html = re.sub(r'<a href="(?!https?://)[^"]*"', '<a', html)
    return html.replace("<a href=", '<a target="_blank" rel="noopener noreferrer" href=')


def read_json(path: Path) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def status_of(employee_id: str) -> dict:
    d = pipeline.review_dir(employee_id)
    packet, final = read_json(d / "packet.json"), read_json(d / "final-review.json")
    return {
        "packet": packet["status"] if packet else "none",
        "generated_at": packet and packet["generated_at"],
        "sent_at": packet and packet.get("sent_at"),
        "target_role": packet and packet["request"]["target_role"],
        "final": final["status"] if final else "none",
        "finalized_at": final and final["finalized_at"],
        # a final review made before the latest packet is out of date
        "final_stale": bool(final and packet and final["packet_generated_at"] != packet["generated_at"]),
    }


def employee_or_404(employee_id: str) -> Path:
    try:
        return pipeline.employee_dir(employee_id)
    except pipeline.ReviewError:
        abort(404)


def friendly_error(e: Exception) -> str:
    if isinstance(e, pipeline.ReviewError):
        return str(e)
    if isinstance(e, anthropic.AuthenticationError):
        return "Authentication failed - check the API key."
    if isinstance(e, anthropic.RateLimitError):
        return "Rate limited by the API - wait a moment and try again."
    if isinstance(e, anthropic.APIStatusError):
        return f"API error {e.status_code}: {e.message}"
    if isinstance(e, anthropic.APIConnectionError):
        return "Could not reach the Anthropic API - check your connection."
    return f"Unexpected error: {type(e).__name__}: {e}"


def start_job(employee_id: str, kind: str, work) -> str:
    """Run work(progress) in a background thread; the page polls /api/jobs/<id>."""
    with JOBS_LOCK:
        if any(j["employee_id"] == employee_id and j["state"] == "running" for j in JOBS.values()):
            raise pipeline.ReviewError(f"{employee_id} already has a request running. Wait for it to finish.")
        job_id = uuid.uuid4().hex
        JOBS[job_id] = {"employee_id": employee_id, "kind": kind, "state": "running", "steps": [],
                        "started": time.time(), "result": None, "error": None}

    def progress(name: str):
        JOBS[job_id]["steps"].append(STEP_LABELS.get(name, name))

    def run():
        try:
            JOBS[job_id]["result"] = work(progress)
            JOBS[job_id]["state"] = "done"
        except Exception as e:  # shown to the user; the pipeline has already logged it
            JOBS[job_id]["error"] = friendly_error(e)
            JOBS[job_id]["state"] = "error"
        JOBS[job_id]["seconds"] = round(time.time() - JOBS[job_id]["started"], 1)

    threading.Thread(target=run, daemon=True).start()
    return job_id


# ------------------------------------------------------------------ pages and data

@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/employees")
def employees():
    out = []
    for folder in sorted(pipeline.EMPLOYEES.iterdir()):
        if (folder / "profile.json").exists():
            p = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
            out.append({**{k: p[k] for k in ("employee_id", "name", "level", "track", "manager")},
                        "status": status_of(p["employee_id"])})
    return jsonify(out)


@app.get("/api/employee/<employee_id>")
def employee(employee_id):
    folder = employee_or_404(employee_id)
    d = pipeline.review_dir(employee_id)
    resume = None
    try:
        r = pipeline.resume_file(folder)
        resume = {"name": r.name, "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(r.stat().st_mtime))}
    except pipeline.ReviewError:
        pass
    packet = read_json(d / "packet.json")
    sa = (folder / "self-assessment.md").read_text(encoding="utf-8") if (folder / "self-assessment.md").exists() else ""
    profile = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
    answers = pipeline.self_assessment_answers(sa)  # questions 1-9, or None when the file is free-form
    if answers is not None:
        # question 10 comes from its separate record (shown only on the employee's own form)
        answers[pipeline.RECOMMEND_Q] = pipeline.recommend_score(employee_id, profile["review_year"]) or ""
    return jsonify({
        "profile": profile,
        "resume": resume,
        "sa_questions": pipeline.SELF_ASSESSMENT_QUESTIONS,
        "sa_answers": answers,
        "sa_on_file": bool(sa.strip()),
        "last_request": packet and packet["request"],
        "status": status_of(employee_id),
        "packet_html": md_to_html((d / "packet.md").read_text(encoding="utf-8")) if (d / "packet.md").exists() else None,
        "final_html": md_to_html((d / "final-review.md").read_text(encoding="utf-8")) if (d / "final-review.md").exists() else None,
    })


@app.get("/api/manager/<employee_id>")
def manager(employee_id):
    employee_or_404(employee_id)
    d = pipeline.review_dir(employee_id)
    packet = read_json(d / "packet.json")
    if not packet:
        abort(404)
    form = d / pipeline.FORM_NAME
    return jsonify({
        "status": status_of(employee_id),
        "packet_html": md_to_html((d / "packet.md").read_text(encoding="utf-8")),
        "form": pipeline.form_fields(form.read_text(encoding="utf-8")) if form.exists() else {},
        "suggested_rating": packet["assessment"]["suggested_rating"],
        "ratings": pipeline.RATINGS,
        "decisions": pipeline.PLAN_DECISIONS,
        "merit": {k: list(v) for k, v in pipeline.merit_table().items()},
        "final_html": md_to_html((d / "final-review.md").read_text(encoding="utf-8")) if (d / "final-review.md").exists() else None,
    })


# ------------------------------------------------------------------ actions

@app.post("/api/employee/<employee_id>/generate")
def generate(employee_id):
    folder = employee_or_404(employee_id)
    try:
        target = request.form.get("target_role", "").strip()
        hours = float(request.form.get("hours_per_week", ""))
        budget = float(request.form.get("budget_per_year", ""))
    except ValueError:
        return jsonify(error="Hours per week and yearly budget must be numbers."), 400

    # Uploads are saved under fixed names in the employee's folder (never the uploaded file name).
    resume = request.files.get("resume")
    if resume and resume.filename:
        ext = Path(resume.filename).suffix.lower()
        data = resume.read()
        if ext == ".pdf" and data.startswith(b"%PDF"):
            (folder / "resume.pdf").write_bytes(data)
        elif ext == ".txt":
            (folder / "resume.txt").write_text(data.decode("utf-8", errors="replace"), encoding="utf-8")
        else:
            return jsonify(error="The resume must be a PDF or a .txt file."), 400
    profile = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
    sa_file = request.files.get("self_assessment_file")
    if sa_file and sa_file.filename:
        if Path(sa_file.filename).suffix.lower() not in (".md", ".txt"):
            return jsonify(error="The self-assessment file must be .md or .txt."), 400
        # A question-10 answer in an uploaded file is moved to its separate record.
        text, q10 = pipeline.strip_recommend_answer(sa_file.read().decode("utf-8", errors="replace"))
        if (msg := raise_request_error(text)):
            return jsonify(error=msg), 400
        (folder / "self-assessment.md").write_text(text, encoding="utf-8")
        if q10 in {"1", "2", "3", "4", "5"}:
            pipeline.record_recommend_score(profile, q10)
    else:
        # The guided form: all ten questions, or none (none keeps the self-assessment on file).
        answers = {n: request.form.get(f"sa_{n}", "").strip() for n in range(1, len(pipeline.SELF_ASSESSMENT_QUESTIONS) + 1)}
        if any(answers.values()):
            try:
                pipeline.check_self_assessment(answers)
            except pipeline.ReviewError as e:
                return jsonify(error=str(e)), 400
            for n, a in answers.items():
                if n != pipeline.RECOMMEND_Q and (msg := raise_request_error(a)):
                    return jsonify(error=f"Question {n}: {msg}"), 400
            (folder / "self-assessment.md").write_text(pipeline.self_assessment_text(profile, answers), encoding="utf-8")
            pipeline.record_recommend_score(profile, answers[pipeline.RECOMMEND_Q])
        elif not (folder / "self-assessment.md").exists():
            return jsonify(error="Please answer the self-assessment questions."), 400

    try:
        job = start_job(employee_id, "generate", lambda progress: {
            "packet": pipeline.run_employee_step(employee_id, target, hours, budget, progress=progress)["files"]})
    except pipeline.ReviewError as e:
        return jsonify(error=str(e)), 409
    return jsonify(job_id=job)


@app.post("/api/employee/<employee_id>/send")
def send(employee_id):
    employee_or_404(employee_id)
    try:
        pipeline.mark_sent(employee_id, send_held=bool((request.get_json(silent=True) or {}).get("send_held")))
    except pipeline.ReviewError as e:
        return jsonify(error=str(e)), 400
    return jsonify(status=status_of(employee_id))


@app.post("/api/manager/<employee_id>/finalize")
def finalize(employee_id):
    employee_or_404(employee_id)
    fields = {k: str((request.get_json(silent=True) or {}).get(k, "")) for k in pipeline.FORM_FIELDS}
    try:
        if pipeline.load_packet(employee_id).get("status") != "sent":
            raise pipeline.ReviewError("This packet hasn't been sent to the manager yet.")
        pipeline.save_manager_form(employee_id, fields)
        job = start_job(employee_id, "finalize", lambda progress: {
            "final": pipeline.run_manager_step(employee_id, progress=progress)["files"]})
    except pipeline.ReviewError as e:
        return jsonify(error=str(e)), 400
    return jsonify(job_id=job)


@app.get("/api/jobs/<job_id>")
def job(job_id):
    j = JOBS.get(job_id) or abort(404)
    return jsonify({k: j.get(k) for k in ("employee_id", "kind", "state", "steps", "error", "seconds")} |
                   {"elapsed": round(time.time() - j["started"])})


@app.errorhandler(413)
def too_large(_):
    return jsonify(error="That file is too large (5 MB limit)."), 413


if __name__ == "__main__":
    print("ABC Consulting review tool: open http://localhost:5000  (Ctrl+C to stop)")
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
