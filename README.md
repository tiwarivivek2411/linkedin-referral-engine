# LinkedIn Referral Engine

A lightweight, **zero-dependency Python 3** pipeline that maps your LinkedIn network to **live, verified job openings** (ATS boards, LinkedIn Jobs, YC/HN Hiring, Contract IT, and Founding Engineer roles), generates **personalized referral & Wave 2 outreach drafts**, and provides **opt-in, rate-limited Chrome helpers** for sending referral DMs (with PDF resume attachment) and founder/recruiter connection requests.

> **Safe-by-Default Execution:** Draft generators never touch Chrome messaging. Both `send_referrals.py` and `send_connections.py` default to `--dry-run` and require an explicit `--send` flag, include duplicate/excluded-employer guards, enforce configurable search delays (default `28–34s`), and halt immediately on LinkedIn security checkpoints or rate limits.

---

## Architecture & Pipeline

```text
  Your Resume (.tex/.pdf/.txt)
         │
         ▼  (Option A: python3 init_profile.py --resume ... | Option B: copy-paste LLM prompt)
  candidate_profile.json   ◄── Only file a new user needs to customize
         │
         ├──► 1. extract_connections.py     (macOS Chrome tab OR --import-csv Connections.csv)
         │          └─► data/connections.json
         │
         ├──► 2. fetch_live_jobs.py         (Greenhouse, Lever, Ashby, SmartRecruiters, Workday,
         │          │                        Eightfold, Amazon/Google/Microsoft/Oracle/Atlassian, + LinkedIn)
         │          └─► data/live_jobs.json
         │
         ├──► 3a. generate_referrals.py     (1st-degree job-matched referral drafts)
         │          └─► output/linkedin_referral_targets.md & .txt
         │
         ├──► 3b. generate_wave2_targets.py (Recruiters & connections even without open job links)
         │          └─► output/linkedin_referral_targets_wave2.md & .txt
         │
         ├──► 4. collect_contract_founding.py (Live Founding Engineer & Contract IT roles + notes/DMs)
         │          └─► output/contract_founding_referrals_targets.md & data/contract_founding_referrals.json
         │
         └──► 5. Opt-in Chrome Outreach (macOS Chrome; defaults to --dry-run, pass --send to run)
                    ├── send_referrals.py   (Attaches resume PDF, deduplicates sent logs)
                    └── send_connections.py (Finds recruiters/founders with ~30s search delays, sends invites)
```

---

## Prerequisites

- **Python 3.8+** (uses **only the Python standard library** — no `pip install` needed!)
- **Connection source (pick either one):**
  - **Any OS (Windows / Linux / macOS — Easiest):** Export `Connections.csv` from LinkedIn (*Settings & Privacy → Data privacy → Get a copy of your data → Connections*).
  - **macOS + Google Chrome:** Keep a logged-in `linkedin.com` tab open in Chrome (the script auto-detects the tab via AppleScript; you may need to allow *Chrome → View → Developer → Allow JavaScript from Apple Events* once).

---

## Quick Start (5 Minutes)

### 1. Clone the repository
```bash
git clone https://github.com/tiwarivivek2411/linkedin-referral-engine.git
cd linkedin-referral-engine
```

### 2. Create your `candidate_profile.json`
Pick **one** of these three ways:

- **Option A — Auto-generate from your resume:**
  ```bash
  python3 init_profile.py --resume /path/to/your_resume.tex --out candidate_profile.json
  ```
  *(Supports `.tex`, `.txt`, `.md`, and `.pdf` if `pdftotext` or `pypdf` is installed.)*

- **Option B — Copy the example and edit manually:**
  ```bash
  cp candidate_profile.example.json candidate_profile.json
  ```

- **Option C — Use any LLM (ChatGPT / Claude / Gemini) with the prompt below:**
  Paste the [Ready-to-Use LLM Prompt](#ready-to-use-llm-prompt) along with your resume and save the output as `candidate_profile.json`.

### 3. Collect your 1st-degree LinkedIn connections
- **Using LinkedIn's official `Connections.csv` export (works on any OS):**
  ```bash
  python3 extract_connections.py --import-csv /path/to/Connections.csv
  ```
- **OR using Chrome live extraction (macOS):**
  Open `https://www.linkedin.com/` in Google Chrome (logged in), then run:
  ```bash
  python3 extract_connections.py
  ```

### 4. Fetch live matching job openings
```bash
python3 fetch_live_jobs.py
```
*(Pass `--use-browser` on macOS to query LinkedIn Jobs via your logged-in Chrome tab instead of the guest API, or `--skip-linkedin` to query only fast direct ATS APIs.)*

### 5. Generate personalized referral drafts
```bash
python3 generate_referrals.py
```
Open `output/linkedin_referral_targets.md` (or `.txt`) and review/copy your drafts!

---

## What Changes Are Needed for a New User?

**Zero code changes are required** if you only customize `candidate_profile.json`! Here is the exact checklist of fields to update:

| Section in `candidate_profile.json` | What to Change | Example |
|---|---|---|
| `candidate.name`, `headline`, `degree`, `experience_years` | Your name, one-line headline, degree, and YOE | `"Jane Doe"`, `"4.0"` |
| `candidate.linkedin_url`, `github_url`, `email`, `phone` | Your contact details for the message signature | `"https://linkedin.com/in/janedoe"` |
| `candidate.past_companies`, `skills`, `resume_summary` | Your actual work history & 2–3 sentence summary used inside drafts | `"I have ~4 years of backend..."` |
| `targeting.excluded_companies` | Companies to skip (e.g., your current or recent employer) | `["CurrentCorp"]` |
| `targeting.target_role_keywords` | Job title keywords you want to match | `["backend", "software engineer", "sde"]` |
| `targeting.excluded_title_keywords` | Roles/levels to filter out | `["intern", "manager", "frontend", "qa"]` |
| `targeting.target_locations` / `excluded_locations` | Cities/countries you want vs. want to reject | `["New York", "Remote"]` / `["India"]` |
| `targeting.max_years_required` | Reject jobs asking for more than N years | `6` |
| `targeting.linkedin_job_search_location` | Country/city passed to LinkedIn guest job search | `"United States"` or `"India"` |
| `networking.alumni_schools` | Your university/college patterns & custom alumni greeting | `[{"label": "MIT", "patterns": ["mit", "massachusetts institute"]}]` |
| `networking.alumni_companies` | Past companies where ex-colleagues give you warm intros | `[{"label": "Stripe", "patterns": ["stripe"]}]` |
| `ats_boards` *(optional)* | Add/override Greenhouse, Lever, Ashby, SmartRecruiters, Workday, or Eightfold boards (defaults are already built into `company_registry.py`) | `"greenhouse": {"Databricks": "databricks"}` |
| `outreach.message_template` *(optional)* | Customize tone or signature layout | Uses `{greeting}`, `{roles_block}`, `{resume_summary}`, `{ask_line}` |

### Common Optional Tweaks (If Your Friend Wants to Customize Further)
1. **Targeting non-SWE roles (e.g., Data Science, ML, Product, Frontend):**
   Update `targeting.target_role_keywords`, `targeting.preferred_title_keywords`, `targeting.excluded_title_keywords`, `targeting.linkedin_job_search_queries`, and `outreach.role_focus_phrase` inside `candidate_profile.json`.
2. **Changing target country (e.g., US / Europe instead of India):**
   - Set `targeting.target_locations` and `targeting.excluded_locations`.
   - Set `targeting.linkedin_job_search_location` (e.g., `"United States"` or `"United Kingdom"`).
   - Update `ats_boards.custom` (`amazon_jobs.country`, `microsoft_careers.location`, `google_careers.location`, or disable `oracle_careers` if its `location_id` is region-specific).
3. **Adding more companies to direct ATS fetching:**
   Add `"Company Name": "board_slug"` under `ats_boards.greenhouse`, `ats_boards.lever`, `ats_boards.ashby`, or `ats_boards.smartrecruiters` in `candidate_profile.json`.

---

## Ready-to-Use LLM Prompt

If you or a friend want an LLM (ChatGPT, Claude, Gemini) to generate `candidate_profile.json` automatically from a resume, paste this prompt:

```text
Read my resume below and generate a valid JSON file matching the schema of
`candidate_profile.example.json` from the linkedin-referral-engine repo.

Rules:
1. Fill `candidate` accurately from my resume (name, headline, degree, experience_years,
   linkedin_url, github_url, email, phone, past_companies, skills, and a concise 2-sentence
   `resume_summary` suitable for a referral DM).
2. Set `targeting.excluded_companies` to my current/most recent employer(s) I shouldn't target.
3. Populate `targeting.target_role_keywords`, `excluded_title_keywords`,
   `preferred_title_keywords`, `target_locations`, `excluded_locations`,
   `max_years_required`, and `linkedin_job_search_location` based on my target roles & country.
4. Populate `networking.alumni_schools` (my college/university) and
   `networking.alumni_companies` (my past employers) with lowercase match `patterns`,
   `synergy_label`, and a warm one-line `greeting` using `{company}`.
5. Configure `ats_boards.custom` for my target country.
6. Output ONLY valid JSON (no markdown fences or commentary).

Here is `candidate_profile.example.json` for schema reference:
<PASTE candidate_profile.example.json>

Here is my resume:
<PASTE YOUR RESUME TEXT>
```

---

## Command Reference

```bash
# 1. Bootstrap profile from a resume
python3 init_profile.py --resume path/to/resume.tex --out candidate_profile.json

# 2. Extract connections (pick CSV or Chrome)
python3 extract_connections.py --profile candidate_profile.json --import-csv Connections.csv
python3 extract_connections.py --profile candidate_profile.json --max-pages 40

# 3. Fetch live matching jobs
python3 fetch_live_jobs.py --profile candidate_profile.json
python3 fetch_live_jobs.py --profile candidate_profile.json --use-browser
python3 fetch_live_jobs.py --profile candidate_profile.json --skip-linkedin
python3 fetch_live_jobs.py --profile candidate_profile.json --max-li-companies 25

# 4a. Generate job-matched referral drafts (Wave 1)
python3 generate_referrals.py --profile candidate_profile.json

# 4b. Generate Wave 2 outreach drafts for remaining recruiters & network contacts (no job link needed)
python3 generate_wave2_targets.py --profile candidate_profile.json

# 5. Collect live Contract IT & Founding Engineer roles + recruiter outreach drafts
python3 collect_contract_founding.py --profile candidate_profile.json

# 6a. Send referral DMs via Chrome (dry-run first, add --send to actually dispatch with PDF resume)
python3 send_referrals.py --profile candidate_profile.json --targets output/linkedin_referral_targets.md
python3 send_referrals.py --profile candidate_profile.json --targets output/linkedin_referral_targets.md --limit 10 --send

# 6b. Send founder/recruiter connection requests with ~30s search delays (dry-run first, add --send to run)
python3 send_connections.py --profile candidate_profile.json --search-delay-min 28 --search-delay-max 34
python3 send_connections.py --profile candidate_profile.json --limit 25 --send
```

---

## Example Output

See [`examples/sample_referral_targets.md`](examples/sample_referral_targets.md) for a complete sample report generated from [`candidate_profile.example.json`](candidate_profile.example.json), [`examples/sample_connections.json`](examples/sample_connections.json), and [`examples/sample_live_jobs.json`](examples/sample_live_jobs.json).

---

## Privacy & `.gitignore`

`.gitignore` is pre-configured to **never commit** personal or sensitive files:
- `candidate_profile.json`
- `data/` (`connections.json`, `live_jobs.json`, `applied_jobs_tracker.csv`)
- `output/` (`linkedin_referral_targets.md`, `linkedin_referral_targets.txt`)
- `Connections.csv`, `cookies.json`, `.env`

Before pushing any fork, run `git status` to verify only generic code/config examples are staged.

---

## Running Tests

```bash
python3 -m py_compile *.py tests/*.py
python3 -m unittest discover -s tests -v
```
