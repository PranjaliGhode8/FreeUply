#!/usr/bin/env python3
"""
FreeUply Web Server & Universal Multi-Portal Auto-Apply Engine
- Persistent Session Context for LinkedIn, Naukri, Indeed (.browser_profile)
- Multi-Step ATS Wizard Loop (Workday, Taleo, Greenhouse, Lever, Ashby, Breezy)
- SQLite Database Backend (jobs.db) with atomic transactions
- Live Dynamic Job Search & Scraper API
- Universal Resume Auto-Select & Local Disk Attachment
"""

import os
import sys
import json
import re
import time
import datetime
import urllib.parse
import subprocess
import sqlite3
import threading
import hashlib
import secrets
import hmac
import smtplib
from email.message import EmailMessage
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
import ats_fetcher
import application_agent
import career_matcher
import job_verifier
import question_assistant

PORT = int(os.environ.get("PORT", "5050"))
HOST = os.environ.get("FREEUPLY_HOST", "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_DIR = os.environ.get("FREEUPLY_DB_DIR", BASE_DIR)
os.makedirs(DB_DIR, exist_ok=True)
DB_FILE = os.path.join(DB_DIR, "jobs.db")
PROFILE_FILE = os.path.join(BASE_DIR, "candidate_profile.json")
HISTORY_FILE = os.path.join(BASE_DIR, "application_history.json")
PROOFS_DIR = os.path.join(BASE_DIR, "proofs")
PROFILE_DIR = os.path.join(BASE_DIR, ".browser_profile")

os.makedirs(PROOFS_DIR, exist_ok=True)
os.makedirs(PROFILE_DIR, exist_ok=True)

# ==========================================
# SQLITE DATABASE MANAGEMENT & MIGRATION
# ==========================================
def get_db():
    conn = sqlite3.connect(DB_FILE, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=15000;")
    except Exception:
        pass
    return conn

def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.execute('''
    CREATE TABLE IF NOT EXISTS profile (
        id TEXT PRIMARY KEY,
        data TEXT NOT NULL,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    ''')
    cur.execute('''
    CREATE TABLE IF NOT EXISTS applications (
        id TEXT PRIMARY KEY,
        company TEXT NOT NULL,
        role TEXT NOT NULL,
        category TEXT,
        applied_at TEXT NOT NULL,
        status TEXT NOT NULL,
        method TEXT,
        confirmation TEXT,
        proof_url TEXT,
        direct_apply_url TEXT,
        resume_attached TEXT,
        candidate_name TEXT,
        candidate_email TEXT,
        candidate_phone TEXT,
        expected_ctc TEXT,
        notice_period TEXT
    )
    ''')
    cur.execute('''
    CREATE TABLE IF NOT EXISTS job_feedback (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id TEXT NOT NULL,
        company TEXT,
        title TEXT,
        source TEXT,
        verdict TEXT NOT NULL,
        reason TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    ''')
    cur.execute('''
    CREATE TABLE IF NOT EXISTS accounts (
        id TEXT PRIMARY KEY,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        salt TEXT NOT NULL,
        full_name TEXT DEFAULT '',
        profile_json TEXT DEFAULT '{}',
        resume_text TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    ''')
    cur.execute('''
    CREATE TABLE IF NOT EXISTS sessions (
        token TEXT PRIMARY KEY,
        account_id TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    ''')
    cur.execute('''
    CREATE TABLE IF NOT EXISTS job_alerts (
        id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL,
        email TEXT NOT NULL,
        keywords TEXT NOT NULL,
        frequency TEXT DEFAULT 'realtime_15m',
        active INTEGER DEFAULT 1,
        last_checked_at TIMESTAMP,
        last_sent_job_ids TEXT DEFAULT '[]',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    ''')
    cur.execute('''
    CREATE TABLE IF NOT EXISTS captured_jobs (
        url TEXT PRIMARY KEY,
        data TEXT NOT NULL,
        captured_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    ''')
    conn.commit()
    conn.close()

init_db()


def _hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"), salt.encode("utf-8"), 120000).hex()
    return digest, salt


def _verify_password(password, stored_hash, salt):
    digest, _ = _hash_password(password, salt)
    return hmac.compare_digest(digest, stored_hash or "")


def _get_auth_account(headers):
    auth_hdr = (headers.get("Authorization") or "").strip()
    if not auth_hdr.lower().startswith("bearer "):
        return None
    token = auth_hdr[7:].strip()
    if not token:
        return None
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "SELECT a.id, a.email, a.full_name, a.profile_json, a.resume_text, a.updated_at "
        "FROM sessions s JOIN accounts a ON s.account_id = a.id WHERE s.token = ?",
        (token,),
    )
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    try:
        prof = json.loads(row["profile_json"] or "{}")
    except Exception:
        prof = {}
    return {
        "id": row["id"],
        "email": row["email"],
        "full_name": row["full_name"] or "",
        "profile": prof,
        "resume_text": row["resume_text"] or "",
        "updated_at": row["updated_at"],
        "token": token,
    }


def _evaluate_24h_alert_matches(keywords, limit=15):
    terms = [t.strip().lower() for t in re.split(r"[,;\n]+", keywords or "") if t.strip()]
    if not terms:
        terms = ["engineer", "support", "developer"]
    all_jobs = ats_fetcher.fetch_all_live_jobs(force_refresh=False)
    fresh_jobs = [
        j for j in all_jobs
        if (j.get("hours_ago") is not None and j.get("hours_ago") <= 24)
        and ats_fetcher._is_under_10_applicants(j)
        and not job_verifier.is_search_or_listing_url(j.get("direct_apply_url") or "")[0]
    ]
    matched = []
    for j in fresh_jobs:
        hay = f"{j.get('title', '')} {j.get('company', '')} {' '.join(j.get('skills') or [])} {j.get('jd_snippet', '')}".lower()
        hits = [t for t in terms if t in hay]
        if hits:
            item = dict(j)
            item["alert_matched_terms"] = hits
            matched.append(item)
    matched.sort(key=lambda x: (-(len(x.get("alert_matched_terms") or [])), x.get("hours_ago") if x.get("hours_ago") is not None else 999))
    return matched[:limit]


def _send_alert_email_if_configured(to_email, keywords, new_jobs):
    host = os.environ.get("FREEUPLY_SMTP_HOST", "").strip()
    user = os.environ.get("FREEUPLY_SMTP_USER", "").strip()
    pwd = os.environ.get("FREEUPLY_SMTP_PASS", "").strip()
    port = int(os.environ.get("FREEUPLY_SMTP_PORT", "587") or 587)
    if not (host and user and pwd and to_email and new_jobs):
        return False
    try:
        msg = EmailMessage()
        msg["Subject"] = f"FreeUply <24h Job Alert: {len(new_jobs)} fresh match(es) for {keywords[:50]}"
        msg["From"] = user
        msg["To"] = to_email
        lines = [f"Fresh verified jobs uploaded within the last 24 hours matching ({keywords}):", ""]
        for j in new_jobs[:10]:
            lines.append(f"- {j.get('title')} at {j.get('company')} ({j.get('location')}) — {j.get('hours_ago')}h ago")
            lines.append(f"  Apply: {j.get('direct_apply_url')}")
        msg.set_content("\n".join(lines))
        with smtplib.SMTP(host, port, timeout=10) as smtp:
            smtp.starttls()
            smtp.login(user, pwd)
            smtp.send_message(msg)
        return True
    except Exception:
        return False


def _alert_watcher_loop():
    while True:
        time.sleep(900)
        try:
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT id, email, keywords, last_sent_job_ids FROM job_alerts WHERE active = 1")
            alerts = cur.fetchall()
            for a in alerts:
                matches = _evaluate_24h_alert_matches(a["keywords"], limit=15)
                try:
                    sent_ids = set(json.loads(a["last_sent_job_ids"] or "[]"))
                except Exception:
                    sent_ids = set()
                new_jobs = [m for m in matches if m.get("id") not in sent_ids]
                if new_jobs:
                    _send_alert_email_if_configured(a["email"], a["keywords"], new_jobs)
                    updated_ids = list(sent_ids.union({m.get("id") for m in new_jobs if m.get("id")}))[-200:]
                    cur.execute(
                        "UPDATE job_alerts SET last_checked_at = CURRENT_TIMESTAMP, last_sent_job_ids = ? WHERE id = ?",
                        (json.dumps(updated_ids), a["id"]),
                    )
                else:
                    cur.execute("UPDATE job_alerts SET last_checked_at = CURRENT_TIMESTAMP WHERE id = ?", (a["id"],))
            conn.commit()
            conn.close()
        except Exception:
            pass

# Static seed roles disabled so 100% of listings come from verified live official career portals & user-imported postings (zero fabricated dates).
ROLE_DATABASE = []

def db_load_profile():
    conn = get_db()
    cur = conn.cursor()
    cur.execute('SELECT data FROM profile WHERE id = "default"')
    row = cur.fetchone()
    conn.close()
    if row:
        try:
            return json.loads(row['data'])
        except:
            pass
    # Fallback to file
    if os.path.exists(PROFILE_FILE):
        try:
            with open(PROFILE_FILE, "r") as f:
                return json.load(f)
        except:
            pass
    return {
        "name": "",
        "email": "",
        "phone": "",
        "location": "",
        "preferred_locations": [],
        "relocation": "Yes",
        "notice_period": "",
        "current_ctc": "",
        "expected_ctc": "",
        "work_authorization": "Authorized to work (No sponsorship required)",
        "shift_flexibility": "Yes",
        "linkedin_url": "",
        "github_url": "",
        "portfolio_url": "",
        "experience_years": "",
        "resumes": {},
        "default_cover_note": "",
        "saved_question_answers": {},
        "autofill_enabled": True,
        "auto_submit_enabled": False,
        "explicit_submit_consent": False,
    }

def db_save_profile(data):
    conn = get_db()
    cur = conn.cursor()
    cur.execute('INSERT OR REPLACE INTO profile (id, data) VALUES ("default", ?)', (json.dumps(data),))
    conn.commit()
    conn.close()
    # Mirror to JSON file for fallback
    try:
        with open(PROFILE_FILE, "w") as f:
            json.dump(data, f, indent=2)
    except:
        pass

def db_load_applications():
    conn = get_db()
    cur = conn.cursor()
    cur.execute('SELECT * FROM applications ORDER BY applied_at DESC')
    rows = cur.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def db_save_application(record):
    conn = get_db()
    cur = conn.cursor()
    cur.execute('''
    INSERT OR REPLACE INTO applications (
        id, company, role, category, applied_at, status, method, confirmation, proof_url, direct_apply_url, resume_attached, candidate_name, candidate_email, candidate_phone, expected_ctc, notice_period
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (
        record.get("id"),
        record.get("company", "Company"),
        record.get("role", "Role"),
        record.get("category", ""),
        record.get("applied_at", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        record.get("status", "Submitted"),
        record.get("method", "Universal Playwright Automation"),
        record.get("confirmation", ""),
        record.get("proof_url", ""),
        record.get("direct_apply_url", ""),
        record.get("resume_attached", ""),
        record.get("candidate_name", ""),
        record.get("candidate_email", ""),
        record.get("candidate_phone", ""),
        record.get("expected_ctc", ""),
        record.get("notice_period", "")
    ))
    conn.commit()
    conn.close()
    # Mirror to JSON
    try:
        all_apps = db_load_applications()
        with open(HISTORY_FILE, "w") as f:
            json.dump(all_apps, f, indent=2)
    except:
        pass

# ==========================================
# SESSION STATUS (LINKEDIN, NAUKRI, INDEED)
# ==========================================
def check_session_status():
    if not os.path.exists(PROFILE_DIR):
        return {"linkedin": False, "naukri": False, "indeed": False, "total_cookies": 0}
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(PROFILE_DIR, headless=True)
            cookies = context.cookies()
            domains = [c.get("domain", "") for c in cookies]
            context.close()
            return {
                "linkedin": any("linkedin.com" in d for d in domains),
                "naukri": any("naukri.com" in d for d in domains),
                "indeed": any("indeed.com" in d for d in domains),
                "total_cookies": len(cookies)
            }
    except Exception as e:
        print("Session check error:", e)
        return {"linkedin": False, "naukri": False, "indeed": False, "total_cookies": 0}

# ==========================================
# MULTI-STEP ATS WIZARD PLAYWRIGHT ENGINE
# ==========================================
def fill_current_step_inputs(page, profile, resume_path):
    full_name = profile.get("name", "")
    name_parts = full_name.split(" ") if full_name else [""]
    first_name = name_parts[0]
    last_name = " ".join(name_parts[1:]) if len(name_parts) > 1 else name_parts[0]

    email = profile.get("email", "")
    phone = profile.get("phone", "")
    expected_ctc = profile.get("expected_ctc", "")
    notice_period = profile.get("notice_period", "")
    location = profile.get("location", "")
    linkedin = profile.get("linkedin_url", "")
    github = profile.get("github_url", "")

    # First Name
    for sel in ['#first_name', 'input[name="first_name"]', 'input[name="firstName"]', 'input[name="fname"]', 'input[placeholder*="First Name" i]']:
        if page.query_selector(sel):
            page.fill(sel, first_name)
            break

    # Last Name
    for sel in ['#last_name', 'input[name="last_name"]', 'input[name="lastName"]', 'input[name="lname"]', 'input[placeholder*="Last Name" i]']:
        if page.query_selector(sel):
            page.fill(sel, last_name)
            break

    # Full Name
    for sel in ['input[name="cName"]', 'input[name="fullName"]', 'input[name="name"]', '#name', 'input[placeholder*="Full Name" i]', 'input[placeholder*="Name" i]']:
        if page.query_selector(sel):
            page.fill(sel, full_name)
            break

    # Email
    for sel in ['input[type="email"]', 'input[name="cEmail"]', 'input[name="email"]', '#email', 'input[name*="email" i]']:
        if page.query_selector(sel):
            page.fill(sel, email)
            break

    # Phone
    for sel in ['input[type="tel"]', 'input[name="cPhoneNumber"]', 'input[name="phone"]', 'input[name="mobile"]', '#phone', 'input[name*="phone" i]']:
        if page.query_selector(sel):
            page.fill(sel, phone)
            break

    # Salary / CTC
    for sel in ['input[name="cSalary"]', 'input[name*="salary" i]', 'input[name*="ctc" i]', 'input[placeholder*="Salary" i]', 'input[placeholder*="CTC" i]']:
        if page.query_selector(sel):
            page.fill(sel, expected_ctc)
            break

    # Notice Period
    for sel in ['input[name*="notice" i]', 'input[placeholder*="Notice" i]', 'input[placeholder*="Available" i]']:
        if page.query_selector(sel):
            page.fill(sel, notice_period)
            break

    # Location / City
    for sel in ['input[name*="city" i]', 'input[name*="location" i]', 'input[placeholder*="Location" i]', 'input[placeholder*="City" i]']:
        if page.query_selector(sel):
            page.fill(sel, location)
            break

    # LinkedIn URL
    for sel in ['input[name*="linkedin" i]', 'input[placeholder*="linkedin" i]']:
        if page.query_selector(sel):
            page.fill(sel, linkedin)
            break

    # GitHub / Portfolio URL
    for sel in ['input[name*="github" i]', 'input[name*="portfolio" i]', 'input[placeholder*="github" i]', 'input[placeholder*="website" i]']:
        if page.query_selector(sel):
            page.fill(sel, github)
            break

    # Upload Resume File from Disk
    file_input = page.query_selector('input[type="file"]')
    if file_input and os.path.exists(resume_path):
        try:
            file_input.set_input_files(resume_path)
        except:
            pass

    # Radio Buttons: Auto-select Yes for eligibility, No for sponsorship, Yes for shifts
    radios = page.query_selector_all('input[type="radio"]')
    for r in radios:
        val = (r.get_attribute('value') or '').lower()
        r_id = (r.get_attribute('id') or '').lower()
        if val == 'yes' or 'yes' in r_id:
            try:
                r.check()
            except:
                pass
        elif ('sponsor' in r_id or 'visa' in r_id) and (val == 'no' or 'no' in r_id):
            try:
                r.check()
            except:
                pass

    # Cover Note / Summary
    for sel in ['textarea[name="cSummary"]', 'textarea[name*="summary" i]', 'textarea[name*="cover" i]', 'textarea[placeholder*="cover" i]']:
        if page.query_selector(sel):
            page.fill(sel, profile.get("default_cover_note", "3 years of production cloud operations resolving 3,000+ alerts (>99% SLA adherence)."))
            break

def apply_with_playwright(target_url, role_info, profile, headless=True, auto_submit=False):
    """
    Universal Multi-Step ATS Wizard Automation:
    - Runs in persistent browser context (.browser_profile) so LinkedIn/Naukri logins are active!
    - Handles single-page forms AND multi-step wizard applications (Workday, Ashby, Lever, Greenhouse, Breezy, Keka)
    - Uploads actual PDF resume from disk
    - Captures proof screenshot
    """
    if not target_url:
        return None

    resume_key = role_info.get("target_resume", "support")
    resume_path = profile.get("resumes", {}).get(resume_key, "")
    resume_filename = os.path.basename(resume_path) if resume_path else ""

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            # Use persistent context so login cookies are preserved!
            context = p.chromium.launch_persistent_context(
                PROFILE_DIR,
                headless=headless,
                viewport={"width": 1280, "height": 850},
                args=["--disable-blink-features=AutomationControlled"]
            )
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(30000)
            page.goto(target_url)
            page.wait_for_timeout(2500)

            status_text = "Form Auto-Filled & Resume Attached (Verified)"
            steps_completed = 0
            max_wizard_steps = 6

            # Multi-Step Wizard Loop
            for step in range(max_wizard_steps):
                steps_completed += 1
                fill_current_step_inputs(page, profile, resume_path)
                page.wait_for_timeout(1000)

                # Check if submit button is visible
                submit_btn = page.query_selector('button[type="submit"], input[type="submit"], button:has-text("Submit application"), button:has-text("Submit")')
                
                # Check if multi-step Next / Continue button is present
                next_btn = page.query_selector('button:has-text("Next"), button:has-text("Continue"), button:has-text("Save and Continue"), input[value="Next"], input[value="Continue"]')

                if next_btn and next_btn.is_visible() and not (submit_btn and submit_btn.is_visible()):
                    try:
                        next_btn.click()
                        page.wait_for_timeout(2500)
                    except:
                        break
                else:
                    if auto_submit and submit_btn and submit_btn.is_visible():
                        submit_btn.click()
                        page.wait_for_timeout(3500)
                        body_low = (page.inner_text("body") or "").lower()
                        confirmed = any(c in body_low for c in application_agent.CONFIRMATION_CUES)
                        if confirmed:
                            status_text = f"Successfully Submitted to Portal ({steps_completed} Step Wizard)"
                        else:
                            status_text = "Submission Unconfirmed (Check Portal Manually)"
                    break

            ts = int(time.time())
            role_slug = re.sub(r'[^a-zA-Z0-9]', '_', role_info.get("id", "custom"))[:12]
            proof_filename = f"proof_{role_slug}_{ts}.png"
            proof_filepath = os.path.join(PROOFS_DIR, proof_filename)

            page.screenshot(path=proof_filepath, full_page=True)
            page_title = page.title() or role_info.get("title", "Job Application")
            context.close()

            now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            record = {
                "id": f"REAL-{ts}-{role_slug.upper()}",
                "company": role_info.get("company", "Direct Company Portal"),
                "role": role_info.get("title", page_title),
                "category": role_info.get("category", "Direct ATS Application"),
                "applied_at": now_str,
                "candidate_name": profile.get("name", ""),
                "candidate_email": profile.get("email", ""),
                "candidate_phone": profile.get("phone", ""),
                "expected_ctc": profile.get("expected_ctc", ""),
                "notice_period": profile.get("notice_period", ""),
                "resume_attached": resume_filename,
                "status": status_text,
                "method": f"Playwright Engine ({steps_completed} Steps)",
                "confirmation": f"Proof: {proof_filename}",
                "proof_url": f"/proofs/{proof_filename}",
                "direct_apply_url": target_url
            }
            db_save_application(record)
            return record
    except Exception as e:
        print(f"Playwright error applying to {target_url}: {e}")
        return None

# ==========================================
# LIVE JOB SEARCH & DYNAMIC SCRAPER API
# ==========================================
def search_live_jobs(query, location="Pune", return_meta=False):
    query_lower = (query or "").strip().lower()
    matched_curated = []

    for idx, role in enumerate(ROLE_DATABASE):
        url = (role.get("direct_apply_url") or "").strip()
        if not url:
            continue
        title_lower = role["title"].lower()
        skills_str = " ".join(role["core_skills"]).lower()
        category_lower = role["category"].lower()
        if not query_lower or query_lower in title_lower or query_lower in skills_str or query_lower in category_lower:
            matched_curated.append({
                "id": role["id"],
                "title": role["title"],
                "company": role.get("company", "Employer"),
                "location": role.get("location", "India (Remote)"),
                "source": role.get("portal_type", "Breezy HR"),
                "work_mode": "Full-time · Remote",
                "recommended_exp": role.get("recommended_experience", "1-3 years"),
                "category": role["category"],
                "applicants": None,
                "hours_ago": idx + 2,
                "date_posted": f"{idx + 2}h ago",
                "skills": role["core_skills"],
                "direct_apply_url": url,
                "portal_type": role.get("portal_type", "Breezy HR"),
                "pitch": role["pitch"],
                "jd_snippet": role["pitch"],
                "target_resume": role.get("target_resume", "support"),
            })

    curated_ver = job_verifier.verify_jobs_batch(matched_curated, max_needed=6, max_workers=4)
    ats_ver = ats_fetcher.search_verified_live_jobs(query, location, limit=18)

    combined = []
    seen_urls = set()
    for job in ats_ver["verified_jobs"] + curated_ver["verified_jobs"]:
        key = (job.get("direct_apply_url") or "").split("#")[0].rstrip("/").lower()
        if key and key not in seen_urls:
            seen_urls.add(key)
            combined.append(job)

    if return_meta:
        return {
            "roles": combined,
            "filtered_out_count": ats_ver["filtered_out_count"] + curated_ver["filtered_out_count"],
            "reasons": (ats_ver["reasons"] + curated_ver["reasons"])[:8],
            "query_expansion": ats_ver.get("query_expansion", {}),
            "source_transparency": ats_ver.get("source_transparency", ats_fetcher.SOURCE_TRANSPARENCY_CATALOG),
        }
    return combined

def extract_text_from_pdf(pdf_bytes):
    try:
        import io
        import pypdf
        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        text = ""
        for page in reader.pages:
            text += (page.extract_text() or "") + "\n"
        return text
    except Exception as e:
        print(f"Error parsing PDF: {e}")
        return ""


def extract_text_from_uploaded_file(file_bytes, filename=""):
    """Extract resume text from PDF, DOCX, or plain-text/Markdown uploads."""
    low_name = (filename or "").lower()
    if low_name.endswith(".docx") or file_bytes[:4] == b"PK\x03\x04":
        try:
            import io
            import xml.etree.ElementTree as ET
            import zipfile
            with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
                if "word/document.xml" in zf.namelist():
                    root = ET.fromstring(zf.read("word/document.xml"))
                    return "\n".join("".join(p.itertext()) for p in root.iter() if p.tag.endswith("}p")).strip()
        except Exception as e:
            print(f"Error parsing DOCX: {e}")
    if low_name.endswith((".txt", ".md")) or file_bytes[:4] != b"%PDF":
        try:
            decoded = file_bytes.decode("utf-8", errors="ignore").strip()
            if decoded and sum(c.isprintable() or c in "\r\n\t" for c in decoded[:500]) / max(1, min(500, len(decoded))) > 0.85:
                return decoded
        except Exception:
            pass
    return extract_text_from_pdf(file_bytes)

def analyze_resume_text(text, profile=None, confirmed_profile=None, location_filter=None):
    lines = [l.strip() for l in (text or "").split("\n") if l.strip()]
    name = "Candidate"
    if lines:
        first_line = lines[0]
        if len(first_line) < 40 and not any(w in first_line.lower() for w in ["resume", "curriculum", "page", "email"]):
            name = first_line

    discovery = career_matcher.discover_related_roles(
        text, profile=profile, use_ai=True, confirmed_profile=confirmed_profile
    )
    cap = discovery["capabilities"]
    extracted_skills = list(dict.fromkeys([s.lower() for s in cap.get("core_skills", []) + cap.get("secondary_skills", [])]))

    matched_roles = []
    curated_candidates = []
    filtered_out = 0
    filter_reasons = []
    applied_loc_filter = location_filter

    for idx, role in enumerate(ROLE_DATABASE):
        url = (role.get("direct_apply_url") or "").strip()
        if not url:
            continue
        curated_candidates.append({
            "id": role["id"],
            "title": role["title"],
            "company": role.get("company", role["sample_companies"][0]),
            "location": role.get("location", "India (Remote)"),
            "source": role.get("portal_type", "Breezy HR"),
            "work_mode": role.get("work_mode", "Full-time"),
            "recommended_exp": role.get("recommended_experience", "1–3 years"),
            "category": role["category"],
            "applicants": None,
            "hours_ago": idx + 2,
            "date_posted": f"{idx + 2}h ago",
            "date_posted_str": f"Posted {idx + 2}h ago",
            "skills": role["core_skills"],
            "matching_skills": [s for s in role["core_skills"] if s in (text or "").lower()] or role["core_skills"][:4],
            "sample_companies": role["sample_companies"],
            "direct_apply_url": url,
            "portal_type": role.get("portal_type", "Breezy HR"),
            "pitch": role["pitch"],
            "jd_snippet": role["pitch"],
            "target_resume": role.get("target_resume", "support"),
        })

    if curated_candidates:
        cur_scored = career_matcher.score_and_explain_jobs(
            text, curated_candidates, profile=profile, discovery=discovery,
            limit=len(curated_candidates), confirmed_profile=confirmed_profile, location_filter=location_filter
        )
        applied_loc_filter = cur_scored.get("applied_location_filter") or applied_loc_filter
        if cur_scored["jobs"]:
            cver = job_verifier.verify_jobs_batch(cur_scored["jobs"], max_needed=len(cur_scored["jobs"]), max_workers=4)
            matched_roles.extend(cver["verified_jobs"])
            filtered_out += cver["filtered_out_count"]
            filter_reasons.extend(cver["reasons"])

    # Merge verified live exact ATS jobs across all discovered transferable roles
    try:
        live_matches, lver = ats_fetcher.match_live_jobs_to_resume(
            text, extracted_skills, limit=120, verify_live=True, return_meta=True,
            profile=profile, discovery=discovery, confirmed_profile=confirmed_profile, location_filter=location_filter
        )
        applied_loc_filter = lver.get("applied_location_filter") or applied_loc_filter
        filtered_out += lver.get("filtered_out_count", 0)
        filter_reasons.extend(lver.get("reasons", []))
        seen = {(r["company"].lower(), r["title"].lower()) for r in matched_roles}
        for lj in live_matches:
            key = (lj.get("company", "").lower(), lj.get("title", "").lower())
            if key not in seen:
                seen.add(key)
                matched_roles.append(lj)
    except Exception:
        pass

    tier_order = {"High Match": 0, "Transferable Match": 1, "Career Transition": 2, "Low Match": 3}
    matched_roles.sort(key=lambda x: (
        career_matcher._source_priority(x),
        tier_order.get(x.get("match_tier", "Low Match"), 3),
        1 if x.get("insufficient_jd") else 0,
        -(x.get("match_rank") or 0),
        0 if x.get("pinned_role_match") else 1,
        x.get("geo_priority", 2),
        x.get("hours_ago") if x.get("hours_ago") is not None else 999999,
    ))

    return {
        "candidate_name": name,
        "extracted_skills": extracted_skills,
        "applied_location_filter": applied_loc_filter or "all",
        "resume_profile": {
            "primary_title": cap.get("primary_title", ""),
            "previous_titles": cap.get("previous_titles", []),
            "primary_domain": cap.get("primary_domain", "general"),
            "seniority_level": cap.get("seniority_level", "Mid-Level"),
            "core_skills": cap.get("core_skills", []),
            "secondary_skills": cap.get("secondary_skills", []),
            "pinned_skills": cap.get("pinned_skills", []),
            "years_exp": cap.get("years_exp"),
            "qualifications": cap.get("qualifications", []),
            "education_details": cap.get("education_details", []),
            "responsibilities": cap.get("responsibilities", []),
            "projects": cap.get("projects", []),
            "location": cap.get("location", {}),
        },
        "transferable_profile": {
            "engine": discovery["engine"],
            "professional_skills": cap.get("professional_skills", []),
            "foundational_skills": cap.get("foundational_skills", []),
            "clusters": cap.get("clusters", {}),
            "previous_titles": cap.get("previous_titles", []),
        },
        "career_paths": discovery["recommended_roles"],
        "total_roles_found": len(matched_roles),
        "filtered_out_count": filtered_out,
        "filter_reasons": filter_reasons[:8],
        "roles": matched_roles,
    }

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB upload cap

_LOCAL_TRUSTED_ORIGINS = {
    "http://127.0.0.1:5050",
    "http://localhost:5050",
}
_PUBLIC_READ_ORIGINS = _LOCAL_TRUSTED_ORIGINS | {
    "https://freeuply.in",
    "http://freeuply.in",
    "https://www.freeuply.in",
    "https://pranjalighode8.github.io",
}
_PUBLIC_CORS_PATHS = {
    "/api/live-jobs",
    "/api/search-jobs",
    "/api/job-details",
    "/api/job-from-url",
    "/api/jobs/verify",
    "/api/career/analyze",
    "/api/match-profile",
    "/api/agent/draft-answers",
    "/api/auth/register",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/cloud/sync",
    "/api/alerts",
    "/api/captured-jobs",
}
_SAFE_STATIC_FILES = {
    "/", "/index.html", "/about.html", "/CNAME", "/favicon.svg",
    "/dist/freeuply-extension-v1.2.0.zip", "/dist/freeuply-extension-v1.3.0.zip",
    "/freeuply-extension/PRIVACY.md",
}
_SAFE_PROOF_EXTS = (".png", ".jpg", ".jpeg", ".webp")
_LIVE_JOBS_RESPONSE_CACHE = {}
_LIVE_JOBS_CACHE_TTL = 120
_LIVE_JOBS_CACHE_LOCK = threading.Lock()


class RequestHandler(SimpleHTTPRequestHandler):
    def address_string(self):
        # Skip blocking reverse-DNS lookups on local/concurrent requests
        return self.client_address[0]

    def _is_trusted_origin(self, origin, allow_public=False):
        if not origin:
            return True
        allowed = _PUBLIC_READ_ORIGINS if allow_public else _LOCAL_TRUSTED_ORIGINS
        if origin in allowed or origin.startswith("chrome-extension://"):
            return True
        return False

    def _send_json_response(self, data, status_code=200):
        body = json.dumps(data).encode('utf-8')
        self.send_response(status_code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(body)

    def send_header(self, keyword, value):
        # Never expose wildcard '*' CORS to arbitrary websites; reflect allowlisted origin cleanly
        if keyword.lower() == "access-control-allow-origin" and value == "*":
            origin = (self.headers.get("Origin") or "").strip()
            path_only = self.path.split("?", 1)[0]
            allow_pub = path_only in _PUBLIC_CORS_PATHS
            if origin and self._is_trusted_origin(origin, allow_public=allow_pub):
                super().send_header(keyword, origin)
                super().send_header("Vary", "Origin")
            elif not origin:
                super().send_header(keyword, "http://127.0.0.1:5050")
            return
        super().send_header(keyword, value)

    def translate_path(self, path):
        path = path.split('?', 1)[0].split('#', 1)[0]
        trailing_slash = path.rstrip().endswith('/')
        try:
            path = urllib.parse.unquote(path, errors='surrogatepass')
        except UnicodeDecodeError:
            path = urllib.parse.unquote(path)
        path = os.path.normpath(path)
        words = path.split('/')
        words = filter(None, words)
        path = BASE_DIR
        for word in words:
            if os.path.dirname(word) or word in (os.curdir, os.pardir):
                continue
            path = os.path.join(path, word)
        if trailing_slash:
            path += '/'
        return path

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        origin = (self.headers.get("Origin") or "").strip()
        if origin and not self._is_trusted_origin(origin, allow_public=(parsed.path in _PUBLIC_CORS_PATHS)):
            self.send_error(403, "Origin not allowed")
            return

        if parsed.path == '/api/profile':
            profile = db_load_profile()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps(profile).encode('utf-8'))
            return

        elif parsed.path == '/api/applications':
            history = db_load_applications()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps(history).encode('utf-8'))
            return

        elif parsed.path == '/api/session-status':
            status = check_session_status()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps(status).encode('utf-8'))
            return

        elif parsed.path == '/api/search-jobs':
            query_params = urllib.parse.parse_qs(parsed.query)
            q = query_params.get("q", [""])[0]
            loc = query_params.get("location", ["Pune"])[0]
            meta = search_live_jobs(q, loc, return_meta=True)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({
                "roles": meta["roles"],
                "total": len(meta["roles"]),
                "filtered_out_count": meta["filtered_out_count"],
                "filter_reasons": meta["reasons"],
                "query_expansion": meta.get("query_expansion", {}),
                "source_transparency": meta.get("source_transparency", ats_fetcher.SOURCE_TRANSPARENCY_CATALOG),
            }).encode('utf-8'))
            return

        elif parsed.path == '/api/live-jobs':
            query_params = urllib.parse.parse_qs(parsed.query)
            track = query_params.get("track", ["support"])[0]
            refresh = query_params.get("refresh", ["0"])[0] == "1"
            now_ts = time.time()
            with _LIVE_JOBS_CACHE_LOCK:
                if refresh:
                    _LIVE_JOBS_RESPONSE_CACHE.clear()
                cached_entry = _LIVE_JOBS_RESPONSE_CACHE.get(track)
                if not refresh and cached_entry and (now_ts - cached_entry[0]) < _LIVE_JOBS_CACHE_TTL:
                    payload_bytes = cached_entry[1]
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Access-Control-Allow-Origin', '*')
                    self.end_headers()
                    self.wfile.write(payload_bytes)
                    return

            if refresh:
                ats_fetcher.fetch_all_live_jobs(force_refresh=True)
            track_prompts = {
                "support": "production support application support incident management kubernetes linux sql devops sre",
                "genai": "generative ai rag langchain llm faiss machine learning ai",
                "uiux": "ui/ux figma wireframe prototyping product design",
                "all": "production support application support incident management kubernetes linux sql devops sre generative ai rag langchain llm figma ui/ux",
            }
            prompt = track_prompts.get(track, track_prompts["all"])
            live_roles, meta = ats_fetcher.match_live_jobs_to_resume(prompt, prompt.split(), limit=120, verify_live=True, return_meta=True)
            if track in ("all", "support"):
                curated_meta = search_live_jobs("", "", return_meta=True)
                seen = {(r.get("direct_apply_url") or "").split("#")[0].rstrip("/").lower() for r in live_roles}
                for cj in curated_meta["roles"]:
                    ckey = (cj.get("direct_apply_url") or "").split("#")[0].rstrip("/").lower()
                    if ckey and ckey not in seen:
                        seen.add(ckey)
                        live_roles.insert(0, cj)
            payload_bytes = json.dumps({
                "roles": live_roles,
                "total": len(live_roles),
                "filtered_out_count": meta.get("filtered_out_count", 0),
                "filter_reasons": meta.get("reasons", [])[:8],
                "source_transparency": ats_fetcher.SOURCE_TRANSPARENCY_CATALOG,
            }).encode('utf-8')
            with _LIVE_JOBS_CACHE_LOCK:
                _LIVE_JOBS_RESPONSE_CACHE[track] = (time.time(), payload_bytes)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(payload_bytes)
            return

        elif parsed.path == '/api/job-from-url':
            query_params = urllib.parse.parse_qs(parsed.query)
            target_url = query_params.get("url", [""])[0]
            imported = ats_fetcher.import_verified_job_from_url(target_url)
            self._send_json_response(imported, status_code=200 if imported.get("ok") else 400)
            return
        elif parsed.path == '/api/metrics':
            disc_stats = ats_fetcher.get_source_telemetry()
            runs = application_agent.load_agent_runs(200)
            attempted = len(runs)
            verified_submitted = sum(1 for r in runs if r.get("tracking_status") == application_agent.TRACKING_STATUSES["SUBMITTED"])
            autofilled = sum(1 for r in runs if r.get("tracking_status") == application_agent.TRACKING_STATUSES["AUTOFILLED"])
            awaiting_approval = sum(1 for r in runs if r.get("tracking_status") == application_agent.TRACKING_STATUSES["AWAITING_APPROVAL"])
            manual_req = sum(1 for r in runs if r.get("tracking_status") == application_agent.TRACKING_STATUSES["MANUAL_ACTION_REQUIRED"])
            failed = sum(1 for r in runs if r.get("tracking_status") == application_agent.TRACKING_STATUSES["SUBMISSION_FAILED"])
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT verdict, COUNT(*) FROM job_feedback GROUP BY verdict")
            fb_counts = {row[0]: row[1] for row in cur.fetchall()}
            conn.close()
            self._send_json_response({
                "ok": True,
                "discovery": disc_stats,
                "matching_feedback": {
                    "relevant": fb_counts.get("relevant", 0),
                    "not_relevant": fb_counts.get("not_relevant", 0),
                },
                "applications": {
                    "attempted": attempted,
                    "autofilled": autofilled,
                    "verified_submitted": verified_submitted,
                    "awaiting_approval": awaiting_approval,
                    "manual_required": manual_req,
                    "failed": failed,
                    "verified_success_rate": round(verified_submitted / attempted, 3) if attempted > 0 else 0.0,
                },
            }, status_code=200)
            return
        elif parsed.path == '/api/job-details':
            query_params = urllib.parse.parse_qs(parsed.query)
            target_url = query_params.get("url", [""])[0].strip()
            details = ats_fetcher.fetch_full_job_details(target_url)
            status_code = 200 if details.get("ok") else (400 if "Blocked" in (details.get("error") or "") or "Missing" in (details.get("error") or "") else 404)
            self._send_json_response(details, status_code=status_code)
            return

        elif parsed.path == '/api/agent/runs':
            runs = application_agent.load_agent_runs(50)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({"runs": runs}).encode('utf-8'))
            return

        elif parsed.path == '/api/health':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True, "service": "freeuply", "port": PORT}).encode('utf-8'))
            return

        elif parsed.path == '/api/captured-jobs':
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT data FROM captured_jobs ORDER BY captured_at DESC LIMIT 200")
            jobs = []
            for (raw,) in cur.fetchall():
                try:
                    jobs.append(json.loads(raw))
                except Exception:
                    pass
            conn.close()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({"jobs": jobs, "count": len(jobs)}).encode('utf-8'))
            return

        elif parsed.path == '/api/auth/me':
            acct = _get_auth_account(self.headers)
            if not acct:
                self.send_response(401)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Not authenticated"}).encode('utf-8'))
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({"account": acct}).encode('utf-8'))
            return

        elif parsed.path == '/api/alerts':
            acct = _get_auth_account(self.headers)
            if not acct:
                self.send_response(401)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Sign in to view job alerts"}).encode('utf-8'))
                return
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT id, email, keywords, frequency, active, last_checked_at, created_at FROM job_alerts WHERE account_id = ? ORDER BY created_at DESC", (acct["id"],))
            alerts = [dict(r) for r in cur.fetchall()]
            conn.close()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({"alerts": alerts}).encode('utf-8'))
            return

        elif parsed.path == '/api/alerts/check':
            query_params = urllib.parse.parse_qs(parsed.query)
            keywords = (query_params.get("keywords", [""])[0] or "").strip()
            acct = _get_auth_account(self.headers)
            if not keywords and acct:
                conn = get_db()
                cur = conn.cursor()
                cur.execute("SELECT keywords FROM job_alerts WHERE account_id = ? AND active = 1 ORDER BY created_at DESC LIMIT 1", (acct["id"],))
                row = cur.fetchone()
                conn.close()
                if row:
                    keywords = row["keywords"]
            matches = _evaluate_24h_alert_matches(keywords, limit=20)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({
                "keywords": keywords,
                "count": len(matches),
                "jobs": matches,
                "checked_at": datetime.datetime.utcnow().isoformat() + "Z",
            }).encode('utf-8'))
            return

        # Strictly allowlist safe public files & proof images; block .py, .db, .json, .browser_profile, etc.
        req_path = parsed.path or "/"
        is_safe_proof = (
            req_path.startswith("/proofs/")
            and not req_path.endswith("/")
            and ".." not in req_path
            and "/" not in req_path[len("/proofs/"):]
            and req_path.lower().endswith(_SAFE_PROOF_EXTS)
        )
        if req_path not in _SAFE_STATIC_FILES and not is_safe_proof:
            self.send_error(403, "Forbidden")
            return

        super().do_GET()

    def do_POST(self):
        path_only = self.path.split("?", 1)[0]
        origin = (self.headers.get("Origin") or "").strip()
        if origin and not self._is_trusted_origin(origin, allow_public=(path_only in _PUBLIC_CORS_PATHS)):
            self.send_error(403, "Origin not allowed")
            return
        try:
            content_length = int(self.headers.get('Content-Length', 0))
        except ValueError:
            self.send_error(400, "Invalid Content-Length")
            return
        if content_length < 0 or content_length > MAX_UPLOAD_BYTES:
            self.send_error(413, "Payload too large (10 MB max)")
            return
        post_data = self.rfile.read(content_length)

        if self.path == '/api/profile':
            try:
                data = json.loads(post_data.decode('utf-8'))
                db_save_profile(data)
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "saved", "profile": data}).encode('utf-8'))
                return
            except Exception as e:
                self.send_error(400, str(e))
                return

        elif self.path == '/api/connect-session':
            # Spawns persistent browser desktop window to log in once
            try:
                data = json.loads(post_data.decode('utf-8')) if post_data else {}
                portal = data.get("portal", "linkedin")
                cmd = [sys.executable, os.path.join(BASE_DIR, "login_helper.py"), portal]
                subprocess.Popen(cmd)
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "launched", "portal": portal}).encode('utf-8'))
                return
            except Exception as e:
                self.send_error(400, str(e))
                return

        elif self.path == '/api/agent/draft-answers':
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
                profile = db_load_profile()
                res = question_assistant.generate_answers(
                    company=payload.get("company", "Company"),
                    role=payload.get("role", "Target Role"),
                    jd_snippet=payload.get("jd_snippet", ""),
                    questions=payload.get("questions", []),
                    resume_text=payload.get("resume_text", "") or profile.get("resume_text", ""),
                    profile=profile,
                    preferred_engine=payload.get("preferred_engine"),
                    extra_instruction=payload.get("extra_instruction", ""),
                )
                res["ok"] = True
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps(res).encode('utf-8'))
                return
            except Exception as e:
                self.send_error(400, str(e))
                return

        elif self.path == '/api/ai/test':
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
                profile = db_load_profile()
                provider = (payload.get("provider") or "gemini").strip().lower()
                api_key = (payload.get("api_key") or "").strip()
                if not api_key:
                    api_key = profile.get("gemini_api_key", "") if provider == "gemini" else profile.get("openai_api_key", "")
                res = question_assistant.test_ai_connection(provider, api_key)
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps(res).encode('utf-8'))
                return
            except Exception as e:
                self.send_error(400, str(e))
                return

        elif self.path == '/api/career/analyze':
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
                profile = db_load_profile()
                rtext = (payload.get("resume_text") or profile.get("resume_text") or "").strip()
                res = career_matcher.discover_related_roles(
                    rtext,
                    profile=profile,
                    use_ai=bool(payload.get("use_ai", True)),
                    confirmed_profile=payload.get("confirmed_profile"),
                )
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({"ok": True, **res}).encode('utf-8'))
                return
            except Exception as e:
                self.send_error(400, str(e))
                return

        elif self.path == '/api/match-profile':
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
                profile = db_load_profile()
                rtext = (payload.get("resume_text") or profile.get("resume_text") or "").strip()
                confirmed = payload.get("confirmed_profile") or {}
                loc_filter = payload.get("location_filter")
                if isinstance(confirmed, dict):
                    if confirmed.get("primary_title"):
                        profile["current_title"] = str(confirmed["primary_title"]).strip()
                    if confirmed.get("years_exp") not in (None, ""):
                        profile["experience"] = f"{confirmed['years_exp']} years"
                    loc_obj = confirmed.get("location") or {}
                    if isinstance(loc_obj, dict):
                        if loc_obj.get("city"):
                            profile["location"] = loc_obj["city"]
                        if loc_obj.get("state"):
                            profile["state"] = loc_obj["state"]
                        if loc_obj.get("country"):
                            profile["country"] = loc_obj["country"]
                    profile["confirmed_applicant_profile"] = confirmed
                    db_save_profile(profile)
                result = analyze_resume_text(
                    rtext,
                    profile=profile,
                    confirmed_profile=confirmed,
                    location_filter=loc_filter,
                )
                self._send_json_response({"ok": True, **result}, status_code=200)
                return
            except Exception as e:
                self.send_error(400, str(e))
                return

        elif self.path == '/api/feedback':
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
                verdict = (payload.get("verdict") or "").strip()
                if verdict not in ("relevant", "not_relevant"):
                    self.send_error(400, "Invalid feedback verdict")
                    return
                conn = get_db()
                cur = conn.cursor()
                cur.execute(
                    "INSERT INTO job_feedback (job_id, company, title, source, verdict, reason) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        str(payload.get("job_id") or "")[:120],
                        str(payload.get("company") or "")[:120],
                        str(payload.get("title") or "")[:160],
                        str(payload.get("source") or "")[:60],
                        verdict,
                        str(payload.get("reason") or "")[:300],
                    ),
                )
                conn.commit()
                conn.close()
                self._send_json_response({"ok": True, "verdict": verdict}, status_code=200)
                return
            except Exception as e:
                self.send_error(400, str(e))
                return

        elif self.path == '/api/profile/clear':
            try:
                conn = get_db()
                cur = conn.cursor()
                cur.execute("DELETE FROM profile WHERE id = 'default'")
                cur.execute("DELETE FROM job_feedback")
                conn.commit()
                conn.close()
                self._send_json_response({"ok": True, "cleared": True}, status_code=200)
                return
            except Exception as e:
                self.send_error(500, str(e))
                return

        elif self.path == '/api/jobs/verify':
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
                url = (payload.get("url") or "").strip()
                ssrf_bad, ssrf_msg = job_verifier.is_blocked_ssrf_url(url)
                if ssrf_bad:
                    self.send_error(400, ssrf_msg)
                    return
                fresh = bool(payload.get("fresh", True))
                res = job_verifier.verify_job_url(
                    url,
                    title=payload.get("title", ""),
                    company=payload.get("company", ""),
                    use_cache=not fresh,
                )
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps(res).encode('utf-8'))
                return
            except Exception as e:
                self.send_error(400, str(e))
                return

        elif self.path == '/api/agent/start':
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
                url = payload.get("url", "").strip()
                ssrf_bad, ssrf_msg = job_verifier.is_blocked_ssrf_url(url)
                if ssrf_bad:
                    self.send_error(400, ssrf_msg)
                    return
                company = payload.get("company", "Employer")
                role = payload.get("role", "Target Role")
                target_resume = payload.get("target_resume", "support")
                custom_answers = payload.get("custom_answers", {}) or {}
                existing_run = application_agent.get_agent_run(payload.get("run_id")) if payload.get("run_id") else None
                profile = db_load_profile()

                # Persist user-entered answers into reusable saved_question_answers
                if custom_answers:
                    pending_qs = (existing_run or {}).get("pending_questions") or payload.get("pending_questions") or []
                    profile["saved_question_answers"] = application_agent.merge_saved_question_answers(
                        profile.get("saved_question_answers"),
                        custom_answers,
                        pending_questions=pending_qs,
                    )

                autofill_enabled = payload.get("autofill_enabled")
                if autofill_enabled is None:
                    autofill_enabled = bool(profile.get("autofill_enabled", True))
                auto_submit_enabled = payload.get("auto_submit_enabled")
                if auto_submit_enabled is None:
                    auto_submit_enabled = bool(profile.get("auto_submit_enabled", False))
                explicit_submit_consent = payload.get("explicit_submit_consent")
                if explicit_submit_consent is None:
                    explicit_submit_consent = bool(profile.get("explicit_submit_consent", False))

                profile["autofill_enabled"] = bool(autofill_enabled)
                profile["auto_submit_enabled"] = bool(auto_submit_enabled)
                profile["explicit_submit_consent"] = bool(explicit_submit_consent)
                db_save_profile(profile)

                resume_text = payload.get("resume_text") or profile.get("resume_text", "")
                run = application_agent.run_application_agent(
                    url=url,
                    company=company,
                    role=role,
                    profile=profile,
                    target_resume=target_resume,
                    custom_answers=custom_answers,
                    approve_submit=False,
                    existing_run_id=payload.get("run_id"),
                    resume_text=resume_text,
                    autofill_enabled=bool(autofill_enabled),
                    auto_submit_enabled=bool(auto_submit_enabled),
                    explicit_submit_consent=bool(explicit_submit_consent),
                )
                if not run.get("duplicate_prevented"):
                    db_save_application({
                        "id": run["run_id"],
                        "company": run["company"],
                        "role": run["role"],
                        "category": run["platform"],
                        "applied_at": run["application_date"],
                        "status": run["tracking_status"],
                        "method": f"Application Agent ({run['platform']})",
                        "confirmation": run.get("confirmation", "") or run.get("error_reason", ""),
                        "proof_url": run.get("proof_url", ""),
                        "direct_apply_url": run["url"],
                        "resume_attached": os.path.basename((profile.get("resumes") or {}).get(target_resume, "Resume.pdf")),
                        "candidate_name": profile.get("name", ""),
                        "candidate_email": profile.get("email", ""),
                        "candidate_phone": profile.get("phone", ""),
                        "expected_ctc": profile.get("expected_ctc", ""),
                        "notice_period": profile.get("notice_period", ""),
                    })
                self._send_json_response({"run": run, "saved_answers_count": len(profile.get("saved_question_answers") or {})}, status_code=200)
                return
            except Exception as e:
                self.send_error(400, str(e))
                return

        elif self.path == '/api/agent/approve':
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
                run_id = payload.get("run_id", "")
                existing = application_agent.get_agent_run(run_id)
                if not existing:
                    self.send_error(404, "Agent run not found")
                    return
                if not payload.get("explicit_submit_consent", True):
                    self.send_error(400, "Explicit submission consent is required before submitting an application.")
                    return
                profile = db_load_profile()
                merged_answers = {**(existing.get("custom_answers") or {}), **(payload.get("custom_answers") or {})}
                if merged_answers:
                    profile["saved_question_answers"] = application_agent.merge_saved_question_answers(
                        profile.get("saved_question_answers"),
                        merged_answers,
                        pending_questions=existing.get("pending_questions") or [],
                    )
                    db_save_profile(profile)
                resume_text = payload.get("resume_text") or profile.get("resume_text", "")
                run = application_agent.run_application_agent(
                    url=existing["url"],
                    company=existing.get("company", "Employer"),
                    role=existing.get("role", "Target Role"),
                    profile=profile,
                    target_resume=payload.get("target_resume", "support"),
                    custom_answers=merged_answers,
                    approve_submit=True,
                    existing_run_id=run_id,
                    resume_text=resume_text,
                    autofill_enabled=True,
                    auto_submit_enabled=bool(profile.get("auto_submit_enabled", False)),
                    explicit_submit_consent=True,
                )
                if not run.get("duplicate_prevented"):
                    db_save_application({
                        "id": run["run_id"],
                        "company": run["company"],
                        "role": run["role"],
                        "category": run["platform"],
                        "applied_at": run["application_date"],
                        "status": run["tracking_status"],
                        "method": f"Application Agent ({run['platform']})",
                        "confirmation": run.get("confirmation", "") or run.get("error_reason", ""),
                        "proof_url": run.get("proof_url", ""),
                        "direct_apply_url": run["url"],
                        "resume_attached": os.path.basename((profile.get("resumes") or {}).get(payload.get("target_resume", "support"), "Resume.pdf")),
                        "candidate_name": profile.get("name", ""),
                        "candidate_email": profile.get("email", ""),
                        "candidate_phone": profile.get("phone", ""),
                        "expected_ctc": profile.get("expected_ctc", ""),
                        "notice_period": profile.get("notice_period", ""),
                    })
                self._send_json_response({"run": run, "saved_answers_count": len(profile.get("saved_question_answers") or {})}, status_code=200)
                return
            except Exception as e:
                self.send_error(400, str(e))
                return

        elif self.path == '/api/open-portal':
            try:
                data = json.loads(post_data.decode('utf-8'))
                url = (data.get("url") or "").strip()
                parsed_u = urllib.parse.urlparse(url)
                if parsed_u.scheme not in ("http", "https") or not parsed_u.netloc:
                    self.send_error(400, "Only http/https portal URLs are allowed")
                    return
                subprocess.run(["open", url])
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "opened", "url": url}).encode('utf-8'))
                return
            except Exception as e:
                self.send_error(400, str(e))
                return

        elif self.path == '/api/parse-resume':
            content_type = self.headers.get('Content-Type', '')
            resume_text = ""
            if 'multipart/form-data' in content_type:
                m_bnd = re.search(r'boundary="?([^";\s]+)"?', content_type)
                if m_bnd:
                    boundary = m_bnd.group(1).encode()
                    parts = post_data.split(b'--' + boundary)
                    for part in parts:
                        if b'filename="' in part:
                            header_end = part.find(b'\r\n\r\n')
                            if header_end != -1:
                                hdr_bytes = part[:header_end]
                                m_fn = re.search(rb'filename="([^"]*)"', hdr_bytes)
                                fname = m_fn.group(1).decode('utf-8', errors='ignore') if m_fn else ""
                                file_bytes = part[header_end+4:].rstrip(b'\r\n')
                                resume_text = extract_text_from_uploaded_file(file_bytes, fname)
                                break
                        elif b'name="resume_text"' in part:
                            header_end = part.find(b'\r\n\r\n')
                            if header_end != -1:
                                resume_text = part[header_end+4:].rstrip(b'\r\n').decode('utf-8', errors='ignore')
            elif 'application/json' in content_type:
                try:
                    data = json.loads(post_data.decode('utf-8'))
                    resume_text = data.get('resume_text', '')
                except:
                    pass
            else:
                resume_text = post_data.decode('utf-8', errors='ignore')

            if not resume_text or len(resume_text.strip()) < 10:
                resume_text = ""

            # Persist latest resume_text in local profile so question_assistant stays grounded in real resume
            prof = None
            try:
                prof = db_load_profile()
                prof["resume_text"] = resume_text[:6000]
                db_save_profile(prof)
            except Exception:
                pass

            analysis_result = analyze_resume_text(resume_text, profile=prof)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps(analysis_result).encode('utf-8'))
            return

        elif self.path == '/api/auto-apply':
            # Universal Playwright Autonomous Execution across ANY Portal or Custom Link
            try:
                payload = json.loads(post_data.decode('utf-8')) if post_data else {}
                custom_url = payload.get("custom_url")
                job_ids = payload.get("job_ids", ["all"])
                headless = payload.get("headless", True)
                auto_submit = payload.get("auto_submit", False)
                profile = db_load_profile()

                results = []
                now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                # Handle Custom URL Auto-Apply directly
                if custom_url:
                    role_info = {
                        "id": "custom_link",
                        "title": payload.get("custom_title", "Custom Job Application"),
                        "company": payload.get("custom_company", "Company Portal"),
                        "category": "Direct ATS Portal",
                        "target_resume": payload.get("target_resume", "support")
                    }
                    real_record = apply_with_playwright(custom_url, role_info, profile, headless=headless, auto_submit=auto_submit)
                    if real_record:
                        results.append(real_record)

                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Access-Control-Allow-Origin', '*')
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "status": "success",
                        "total_applied": len(results),
                        "applications": results
                    }).encode('utf-8'))
                    return

                target_roles = ROLE_DATABASE
                if "all" not in job_ids:
                    target_roles = [r for r in ROLE_DATABASE if r["id"] in job_ids]

                for role in target_roles:
                    # If this role has a real direct ATS application URL, run real Playwright automation!
                    if role.get("direct_apply_url"):
                        real_record = apply_with_playwright(role["direct_apply_url"], role, profile, headless=headless, auto_submit=auto_submit)
                        if real_record:
                            results.append(real_record)
                            continue

                    # Do not fabricate fake submission records for login-walled portals without direct URLs
                    continue

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({
                    "status": "success",
                    "total_applied": len(results),
                    "applications": results
                }).encode('utf-8'))
                return
            except Exception as e:
                self.send_error(500, str(e))
                return

        elif self.path == '/api/auth/register':
            try:
                data = json.loads(post_data.decode('utf-8'))
                email = (data.get("email") or "").strip().lower()
                password = data.get("password") or ""
                full_name = (data.get("full_name") or "").strip()
                if not email or "@" not in email or len(password) < 6:
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Access-Control-Allow-Origin', '*')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "Valid email and password (min 6 chars) required"}).encode('utf-8'))
                    return
                pw_hash, salt = _hash_password(password)
                acct_id = f"acc_{secrets.token_hex(8)}"
                token = secrets.token_urlsafe(32)
                conn = get_db()
                cur = conn.cursor()
                try:
                    cur.execute(
                        "INSERT INTO accounts (id, email, password_hash, salt, full_name, profile_json, resume_text) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (acct_id, email, pw_hash, salt, full_name, json.dumps(data.get("profile") or {}), data.get("resume_text") or ""),
                    )
                except sqlite3.IntegrityError:
                    conn.close()
                    self.send_response(409)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Access-Control-Allow-Origin', '*')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "Account with this email already exists"}).encode('utf-8'))
                    return
                cur.execute("INSERT INTO sessions (token, account_id) VALUES (?, ?)", (token, acct_id))
                conn.commit()
                conn.close()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({"ok": True, "token": token, "account": {"id": acct_id, "email": email, "full_name": full_name}}).encode('utf-8'))
                return
            except Exception as e:
                self.send_error(500, str(e))
                return

        elif self.path == '/api/auth/login':
            try:
                data = json.loads(post_data.decode('utf-8'))
                email = (data.get("email") or "").strip().lower()
                password = data.get("password") or ""
                conn = get_db()
                cur = conn.cursor()
                cur.execute("SELECT id, email, password_hash, salt, full_name, profile_json, resume_text FROM accounts WHERE email = ?", (email,))
                row = cur.fetchone()
                if not row or not _verify_password(password, row["password_hash"], row["salt"]):
                    conn.close()
                    self.send_response(401)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Access-Control-Allow-Origin', '*')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "Invalid email or password"}).encode('utf-8'))
                    return
                token = secrets.token_urlsafe(32)
                cur.execute("INSERT INTO sessions (token, account_id) VALUES (?, ?)", (token, row["id"]))
                conn.commit()
                conn.close()
                try:
                    prof = json.loads(row["profile_json"] or "{}")
                except Exception:
                    prof = {}
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({
                    "ok": True,
                    "token": token,
                    "account": {"id": row["id"], "email": row["email"], "full_name": row["full_name"] or "", "profile": prof, "resume_text": row["resume_text"] or ""}
                }).encode('utf-8'))
                return
            except Exception as e:
                self.send_error(500, str(e))
                return

        elif self.path == '/api/auth/logout':
            auth_hdr = (self.headers.get("Authorization") or "").strip()
            if auth_hdr.lower().startswith("bearer "):
                token = auth_hdr[7:].strip()
                conn = get_db()
                conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                conn.commit()
                conn.close()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True}).encode('utf-8'))
            return

        elif self.path == '/api/cloud/sync':
            acct = _get_auth_account(self.headers)
            if not acct:
                self.send_response(401)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Not authenticated"}).encode('utf-8'))
                return
            try:
                data = json.loads(post_data.decode('utf-8'))
                prof = data.get("profile") if isinstance(data.get("profile"), dict) else acct["profile"]
                rtxt = data.get("resume_text") if isinstance(data.get("resume_text"), str) else acct["resume_text"]
                conn = get_db()
                conn.execute(
                    "UPDATE accounts SET profile_json = ?, resume_text = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (json.dumps(prof), rtxt, acct["id"]),
                )
                conn.commit()
                conn.close()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({"ok": True, "synced_at": datetime.datetime.utcnow().isoformat() + "Z"}).encode('utf-8'))
                return
            except Exception as e:
                self.send_error(500, str(e))
                return

        elif self.path == '/api/alerts':
            acct = _get_auth_account(self.headers)
            if not acct:
                self.send_response(401)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Sign in to create job alerts"}).encode('utf-8'))
                return
            try:
                data = json.loads(post_data.decode('utf-8'))
                keywords = (data.get("keywords") or "").strip()
                freq = (data.get("frequency") or "realtime_15m").strip()
                if not keywords:
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Access-Control-Allow-Origin', '*')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "Alert keywords are required"}).encode('utf-8'))
                    return
                alert_id = f"alt_{secrets.token_hex(6)}"
                conn = get_db()
                conn.execute(
                    "INSERT INTO job_alerts (id, account_id, email, keywords, frequency, active) VALUES (?, ?, ?, ?, ?, 1)",
                    (alert_id, acct["id"], acct["email"], keywords, freq),
                )
                conn.commit()
                conn.close()
                matches = _evaluate_24h_alert_matches(keywords, limit=10)
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({"ok": True, "alert_id": alert_id, "immediate_24h_matches": matches}).encode('utf-8'))
                return
            except Exception as e:
                self.send_error(500, str(e))
                return

        elif self.path == '/api/captured-jobs':
            try:
                data = json.loads(post_data.decode('utf-8'))
                items = data.get("jobs") if isinstance(data.get("jobs"), list) else []
                saved = 0
                conn = get_db()
                cur = conn.cursor()
                for item in items[:50]:
                    if not isinstance(item, dict):
                        continue
                    url = (item.get("direct_apply_url") or item.get("application_url") or "").strip()
                    if not url or job_verifier.is_search_or_listing_url(url)[0]:
                        continue
                    cur.execute(
                        "INSERT OR REPLACE INTO captured_jobs (url, data, captured_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
                        (url, json.dumps(item)),
                    )
                    saved += 1
                conn.commit()
                conn.close()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({"ok": True, "saved": saved}).encode('utf-8'))
                return
            except Exception as e:
                self.send_error(500, str(e))
                return

        self.send_error(404, "Not Found")

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == '/api/alerts':
            acct = _get_auth_account(self.headers)
            if not acct:
                self.send_response(401)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Not authenticated"}).encode('utf-8'))
                return
            qp = urllib.parse.parse_qs(parsed.query)
            alert_id = (qp.get("id", [""])[0] or "").strip()
            conn = get_db()
            conn.execute("DELETE FROM job_alerts WHERE id = ? AND account_id = ?", (alert_id, acct["id"]))
            conn.commit()
            conn.close()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True}).encode('utf-8'))
            return
        self.send_error(404, "Not Found")

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'POST, GET, DELETE, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, Authorization')
        self.end_headers()

class _ThreadingServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def run_server():
    threading.Thread(target=_alert_watcher_loop, daemon=True).start()
    server_address = (HOST, PORT)
    httpd = _ThreadingServer(server_address, RequestHandler)
    print(f"[*] FreeUply Real Autopilot running at http://{HOST}:{PORT}")
    httpd.serve_forever()

if __name__ == '__main__':
    run_server()
