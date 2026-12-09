## What It Does
The capstone is an annual review tool for ABC Consulting, a fictional management consulting firm. It uses Claude to assess an employee's skills and year, find the gaps between their current level and the role they want in five years, and build a five-year training roadmap. A manager then rates the employee, sets the raise, and approves or changes the plan.
• Problem: today an employee or manager must already know what training exists and what each promotion requires, or research it by hand.
• Users: employees (self-assessment and target role), managers (rating, raise, plan approval), and the company (metrics).
• Oversight level: Approval required. The employee approves the draft before it goes to the manager, and the manager approves before the review is final, so each person catches errors before the next one sees them.

## Demo
[Watch the demo video (Capstone Demo.mp4)](<Capstone Demo.mp4>)

![How the review pipeline works: Claude drafts each review and a person approves every step](pipeline-diagram.png)

## How to Run
You need Python 3.10 or newer, Git, and your own Anthropic API key.

**1. Get the code**
```
git clone https://github.com/psmcgarrity/UMW-GBUS-562.git
cd UMW-GBUS-562
```

**2. Create a virtual environment and install the packages**

Windows:
```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r capstone\requirements.txt
```

Mac or Linux:
```
python3 -m venv .venv
.venv/bin/python -m pip install -r capstone/requirements.txt
```

**3. Set your API key.** The app reads the `ANTHROPIC_API_KEY` environment variable. If that is not set, it reads `API-Key.txt` from the folder above the repo. Never put the key inside the repo.

Windows PowerShell (for the current window only):
```
$env:ANTHROPIC_API_KEY = "sk-ant-..."
```

Mac or Linux:
```
export ANTHROPIC_API_KEY="sk-ant-..."
```

**4. Start the app**

Windows:
```
.venv\Scripts\python.exe capstone\app.py
```

Mac or Linux:
```
.venv/bin/python capstone/app.py
```

Then open http://localhost:5000 in your browser. Use the **Employee** tab to generate a draft review and send it to the manager, and the **Manager** tab to fill in the form and finalize it. Press Ctrl+C in the terminal to stop the app.

Notes:
- The first run takes longer: the app builds its search index (`capstone/chroma_db/`) and downloads a small embedding model, so it needs internet access.
- The app runs only on your own computer (127.0.0.1); other people on your network cannot open it.
- To run the evaluation instead of the web page: `.venv\Scripts\python.exe capstone\evaluate.py` (Windows) or `.venv/bin/python capstone/evaluate.py` (Mac or Linux). A full run of the 11 test cases costs about $1.61 and takes about 7 minutes.


