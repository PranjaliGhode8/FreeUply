# Hosting FreeUply Backend 24/7 (for `https://freeuply.in/`)

Deploying `server.py` gives every public user of `https://freeuply.in/` access to:
- **753+ Official Company ATS Boards (17,600+ live jobs)**
- **Cloud Accounts & Profile/Resume Sync**
- **15-Minute Real-Time `<24h` Job Alerts**
- **Persistent Extension-Captured Jobs (`/api/captured-jobs`)**

## Quick Deploy on Render (Free / Hobby)
1. Push this repo (`render.yaml` + `Dockerfile` + `server.py`) to GitHub.
2. Go to [Render Dashboard](https://dashboard.render.com) → **New** → **Blueprint** → select your `FreeUply` repository.
3. Render automatically reads `render.yaml`, builds the Docker container, and gives you a live HTTPS URL (e.g., `https://freeuply-backend.onrender.com`).
4. Optional Email Alerts: add `FREEUPLY_SMTP_HOST`, `FREEUPLY_SMTP_USER`, `FREEUPLY_SMTP_PASS` in Render Environment Variables.
5. In `https://freeuply.in/`, open **Alerts & Account** and paste your deployed backend URL (or point `api.freeuply.in` to it via DNS).
