# ResumeJobHunter — Fresh Roles & Universal ATS Autopilot

An editorial-grade job discovery and application autopilot focused on **fresh opportunities posted in the last 24 hours with under 10 applicants** (sorted ascending, 0 applicants first).

## Features

- **Resume Skill Extraction & Routing:** Upload a resume or select a target track (Support & Cloud Operations, GenAI & RAG, UI/UX) to rank matching fresh roles.
- **Multi-Platform Coverage:** Covers LinkedIn Easy Apply, Naukri, Indeed, Google Jobs, Wellfound, Instahyre, Foundit, Cutshort, Hirist, and direct ATS portals (Greenhouse, Lever, Workday, Ashby, Breezy HR, SmartRecruiters, Keka, BambooHR).
- **Candidate Vault & Universal AutoFill Bookmarklet:** Stores candidate details in `localStorage` (and SQLite locally) and generates a 1-click bookmarklet to autofill external ATS forms.
- **Local Playwright Autopilot (`server.py`):** Runs a persistent browser profile (`.browser_profile`), multi-step ATS wizard engine, disk resume attachment, SQLite tracking (`jobs.db`), and full-resolution proof screenshots.

## Live Static Web App (GitHub Pages)

The static frontend runs directly on GitHub Pages with client-side resume analysis, job search, Candidate Vault (`localStorage`), and the Universal AutoFill Bookmarklet.

## Running the Full Playwright Autopilot Locally

```bash
pip install -r requirements.txt
playwright install chromium
python3 server.py
```

Then open `http://127.0.0.1:5050/` in your browser.
