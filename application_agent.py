"""
Intelligent Job Application State-Machine Agent for FreeUply.

Architecture:
  - Explicit 11-state lifecycle (never claims success without confirmation evidence).
  - Pre-flight duplicate & live-job verification (HTTP + rendered DOM availability).
  - Platform-aware handlers: Greenhouse, Lever, Ashby, Breezy HR, Workday,
    LinkedIn, Naukri, Indeed, Instahyre, Wellfound, Generic ATS.
  - Zero infinite loops: tracks visited step signatures, never overwrites filled
    fields, pauses cleanly on validation errors, custom questions, CAPTCHAs,
    auth walls, or Awaiting Approval before final submission.
"""

import datetime
import json
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
import job_verifier
import question_assistant

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(BASE_DIR, "jobs.db")
PROOFS_DIR = os.path.join(BASE_DIR, "proofs")
PROFILE_DIR = os.path.join(BASE_DIR, ".browser_profile")

os.makedirs(PROOFS_DIR, exist_ok=True)

STATES = {
    "NOT_STARTED": "Not Started",
    "OPENING": "Opening Job",
    "VERIFYING": "Verifying Job",
    "FILLING": "Filling Application",
    "NEEDS_INFO": "Additional Information Required",
    "AWAITING_APPROVAL": "Awaiting Approval",
    "SUBMITTING": "Submitting Application",
    "APPLIED": "Successfully Applied",
    "ALREADY_APPLIED": "Already Applied",
    "FAILED": "Failed",
    "MANUAL": "Manual Application Required",
}

EXPIRED_CUES = [
    "job not found",
    "no longer accepting applications",
    "this job is no longer available",
    "position has been filled",
    "posting has expired",
    "page you are looking for doesn't exist",
    "this opening is closed",
    "404 not found",
]

CONFIRMATION_CUES = [
    "thank you for applying",
    "thanks for applying",
    "application has been submitted",
    "application submitted",
    "we have received your application",
    "your application was submitted",
    "application received",
    "successfully submitted",
    "confirmation number",
]


def ensure_agent_tables():
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_runs (
            run_id TEXT PRIMARY KEY,
            job_key TEXT NOT NULL,
            url TEXT NOT NULL,
            platform TEXT NOT NULL,
            company TEXT,
            role TEXT,
            status TEXT NOT NULL,
            current_step TEXT,
            filled_fields TEXT,
            pending_questions TEXT,
            missing_fields TEXT,
            custom_answers TEXT,
            error_reason TEXT,
            confirmation TEXT,
            proof_url TEXT,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()


ensure_agent_tables()


def detect_platform(url):
    low = (url or "").lower()
    if "greenhouse.io" in low:
        return "Greenhouse"
    if "lever.co" in low:
        return "Lever"
    if "ashbyhq.com" in low:
        return "Ashby"
    if "breezy.hr" in low:
        return "Breezy HR"
    if "myworkdayjobs.com" in low:
        return "Workday"
    if "linkedin.com" in low:
        return "LinkedIn"
    if "instahyre.com" in low:
        return "Instahyre"
    if "wellfound.com" in low:
        return "Wellfound"
    if "indeed." in low:
        return "Indeed"
    if "naukri.com" in low:
        return "Naukri"
    return "Company ATS"


def canonical_job_key(url, company="", role=""):
    clean_url = (url or "").split("#")[0].split("?")[0].rstrip("/").lower()
    if clean_url and not any(k in clean_url for k in ["/jobs/search", "/search-jobs", "google.com/search"]):
        return f"url::{clean_url}"
    return f"job::{(company or '').lower().strip()}::{(role or '').lower().strip()}"


def check_already_applied(job_key, url):
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(
        "SELECT * FROM agent_runs WHERE job_key = ? AND status = ? ORDER BY updated_at DESC LIMIT 1",
        (job_key, STATES["APPLIED"]),
    )
    row = cur.fetchone()
    if row:
        conn.close()
        return dict(row)
    cur.execute(
        "SELECT * FROM applications WHERE direct_apply_url = ? AND status LIKE '%Submitted%' LIMIT 1",
        (url,),
    )
    app_row = cur.fetchone()
    conn.close()
    return dict(app_row) if app_row else None


def save_agent_run(run):
    ensure_agent_tables()
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    run["updated_at"] = now_str
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT OR REPLACE INTO agent_runs (
            run_id, job_key, url, platform, company, role, status, current_step,
            filled_fields, pending_questions, missing_fields, custom_answers,
            error_reason, confirmation, proof_url, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run["run_id"],
            run["job_key"],
            run["url"],
            run["platform"],
            run.get("company", ""),
            run.get("role", ""),
            run["status"],
            run.get("current_step", ""),
            json.dumps(run.get("filled_fields", [])),
            json.dumps(run.get("pending_questions", [])),
            json.dumps(run.get("missing_fields", [])),
            json.dumps(run.get("custom_answers", {})),
            run.get("error_reason", ""),
            run.get("confirmation", ""),
            run.get("proof_url", ""),
            now_str,
        ),
    )
    conn.commit()
    conn.close()
    return run


def load_agent_runs(limit=50):
    ensure_agent_tables()
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM agent_runs ORDER BY updated_at DESC LIMIT ?", (limit,))
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    for r in rows:
        for col in ("filled_fields", "pending_questions", "missing_fields"):
            try:
                r[col] = json.loads(r.get(col) or "[]")
            except Exception:
                r[col] = []
        try:
            r["custom_answers"] = json.loads(r.get("custom_answers") or "{}")
        except Exception:
            r["custom_answers"] = {}
    return rows


def get_agent_run(run_id):
    for r in load_agent_runs(200):
        if r["run_id"] == run_id:
            return r
    return None


def verify_job_url_http(url):
    """Strict pre-flight check rejecting search pages, 404/expired postings, and dead links before Playwright."""
    is_bad, bad_reason = job_verifier.is_search_or_listing_url(url)
    if is_bad:
        return False, bad_reason

    vres = job_verifier.verify_job_url(url, use_cache=False)
    if vres["available"]:
        return True, vres["reason"]
    if vres["permanent_unavailable"]:
        return False, vres["reason"]
    # On bot-protected/rate-limited portals returning 401/403/429/999 to urllib, allow Playwright DOM check
    if vres.get("http_status") in (401, 403, 429, 999):
        return True, f"Portal requires browser context ({vres['reason']})"
    return False, vres["reason"]


class BasePlatformHandler:
    """Reusable state-safe form filling & inspection logic."""

    platform_name = "Company ATS"

    def is_auth_or_captcha_blocked(self, page):
        return page.evaluate(
            """() => {
                const isVis = (el) => {
                    if (!el) return false;
                    const s = getComputedStyle(el);
                    const r = el.getBoundingClientRect();
                    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
                };
                const captcha = document.querySelector('iframe[src*="captcha"], iframe[src*="recaptcha"], iframe[src*="turnstile"], iframe[src*="hcaptcha"], .g-recaptcha, .cf-turnstile');
                if (captcha && isVis(captcha)) return "CAPTCHA verification required";
                const titleLow = (document.title || '').toLowerCase();
                const hLow = Array.from(document.querySelectorAll('h1, h2')).slice(0, 3).map(h => h.innerText || '').join(' ').toLowerCase();
                if (titleLow.includes('security check') || hLow.includes('security check') || hLow.includes('verify you are human')) {
                    return "Security check / bot verification required";
                }
                const pwd = document.querySelector('input[type="password"]');
                if (pwd && isVis(pwd)) return "Account sign-in or creation required";
                return "";
            }"""
        )

    def check_expired_dom(self, page):
        body_low = (page.inner_text("body") or "")[:4000].lower()
        for cue in EXPIRED_CUES:
            if cue in body_low:
                return cue
        return ""

    def check_confirmation_dom(self, page):
        body_low = (page.inner_text("body") or "")[:5000].lower()
        url_low = (page.url or "").lower()
        for cue in CONFIRMATION_CUES:
            if cue in body_low:
                return f"Confirmed on portal: '{cue}'"
        if any(k in url_low for k in ["/thank_you", "/thanks", "/confirmation", "submitted=true"]):
            return f"Confirmation URL reached: {page.url}"
        return ""

    def enter_apply_form(self, page):
        """Override per platform to move from job description page into the form if needed."""
        return False

    def fill_current_step(self, page, profile, resume_path, custom_answers):
        """
        Fills ONLY empty factual fields from profile/resume & explicit custom_answers.
        Never overwrites existing non-empty values.
        Returns dict: {filled: [...], missing_required: [...], pending_questions: [...]}
        """
        full_name = (profile.get("name") or "").strip()
        parts = full_name.split()
        first_name = parts[0] if parts else ""
        last_name = " ".join(parts[1:]) if len(parts) > 1 else ""

        expected_sal = str(profile.get("expected_ctc") or "")
        sal_nums = re.findall(r"\d+(?:\.\d+)?", expected_sal)
        clean_sal = sal_nums[-1] if sal_nums else expected_sal

        payload = {
            "full_name": full_name,
            "first_name": first_name,
            "last_name": last_name,
            "email": profile.get("email", ""),
            "phone": re.sub(r"[^0-9+]", "", profile.get("phone", ""))[-10:],
            "location": profile.get("location", ""),
            "country": profile.get("country", "India"),
            "state": profile.get("state", ""),
            "postal": profile.get("postal_code", ""),
            "linkedin": profile.get("linkedin_url", ""),
            "github": profile.get("github_url", ""),
            "notice": profile.get("notice_period", "15 Days"),
            "current_ctc": profile.get("current_ctc", ""),
            "expected_ctc": expected_sal,
            "numeric_salary": clean_sal,
            "experience": profile.get("experience", ""),
            "current_title": profile.get("current_title", ""),
            "current_company": profile.get("current_company", ""),
            "degree": profile.get("degree", ""),
            "major": profile.get("field_of_study", ""),
            "university": profile.get("university", ""),
            "grad_year": profile.get("grad_year", ""),
            "cover_note": profile.get("default_cover_note", ""),
            "custom_answers": custom_answers or {},
        }

        result = page.evaluate(
            """(p) => {
                const isVis = (el) => {
                    if (!el) return false;
                    const s = getComputedStyle(el);
                    const r = el.getBoundingClientRect();
                    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 2 && r.height > 2;
                };
                const isHoneypot = (el) => {
                    const id = (el.id || '').toLowerCase();
                    const nm = (el.name || '').toLowerCase();
                    return id.startsWith('hp_') || nm.startsWith('hp_');
                };
                const isGenericPlaceholder = (txt) => /^(type here|enter|select|answer|\\.\\.\\.)/i.test((txt || '').trim());
                const getHumanLabel = (el) => {
                    const parts = [];
                    if (el.id) {
                        try {
                            const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                            if (l && l.innerText) parts.push(l.innerText.trim());
                        } catch(_) {}
                    }
                    const lblBy = el.getAttribute('aria-labelledby');
                    if (lblBy) {
                        lblBy.split(/\\s+/).forEach((idRef) => {
                            const refEl = document.getElementById(idRef);
                            if (refEl && refEl.innerText) parts.push(refEl.innerText.trim());
                        });
                    }
                    const pl = el.closest('label');
                    if (pl && pl.innerText) parts.push(pl.innerText.trim());
                    const wrap = el.closest('[data-automation-id], [class*="field"], [class*="question"], .form-group, li, section');
                    if (wrap) {
                        const ql = wrap.querySelector('label, legend, h3, h4, [class*="label"], [class*="title"]');
                        if (ql && ql.innerText) parts.push(ql.innerText.trim());
                    }
                    const aria = (el.getAttribute('aria-label') || '').trim();
                    if (aria && !isGenericPlaceholder(aria)) parts.push(aria);
                    const ph = (el.getAttribute('placeholder') || '').trim();
                    if (parts.length === 0 && ph && !isGenericPlaceholder(ph)) parts.push(ph);
                    return [...new Set(parts.filter(Boolean))].join(' ').replace(/\\s+/g, ' ').trim();
                };
                const getLabel = (el) => {
                    const arr = [
                        getHumanLabel(el),
                        el.getAttribute('placeholder') || '',
                        el.getAttribute('name') || '',
                        el.getAttribute('id') || '',
                        el.getAttribute('data-automation-id') || ''
                    ];
                    return arr.join(' ').replace(/\\s+/g, ' ').trim();
                };
                const setVal = (el, val) => {
                    if (!val || (el.value && el.value.trim() !== '')) return false;
                    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
                    if (setter) setter.call(el, val);
                    else el.value = val;
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    el.dispatchEvent(new Event('blur', { bubbles: true }));
                    return true;
                };

                const filled = [];
                const missing_required = [];
                const pending_questions = [];

                const inputs = Array.from(document.querySelectorAll('input, textarea'));
                for (const el of inputs) {
                    if (!isVis(el) || isHoneypot(el)) continue;
                    const type = (el.type || '').toLowerCase();
                    if (['hidden', 'submit', 'button', 'file', 'checkbox', 'radio', 'password'].includes(type)) continue;

                    const humanLabel = getHumanLabel(el);
                    const rawLabel = getLabel(el);
                    const lbl = rawLabel.toLowerCase();
                    const fieldKey = el.name || el.id || humanLabel.slice(0, 60) || rawLabel.slice(0, 60);

                    // Check custom user-supplied answer first
                    if (p.custom_answers[fieldKey] && setVal(el, p.custom_answers[fieldKey])) {
                        filled.push(fieldKey);
                        continue;
                    }

                    let matched = false;
                    if (/\\b(first[\\s_-]*name|legalname\\.firstname)\\b/.test(lbl)) {
                        if (setVal(el, p.first_name)) filled.push('First Name');
                        matched = true;
                    } else if (/\\b(last[\\s_-]*name|surname|legalname\\.lastname)\\b/.test(lbl)) {
                        if (setVal(el, p.last_name)) filled.push('Last Name');
                        matched = true;
                    } else if (/\\b(full[\\s_-]*name|your name|cname)\\b/.test(lbl) || (lbl.includes('name') && !lbl.includes('company') && !lbl.includes('school') && !lbl.includes('university'))) {
                        if (setVal(el, p.full_name)) filled.push('Full Name');
                        matched = true;
                    } else if (type === 'email' || lbl.includes('email')) {
                        if (setVal(el, p.email)) filled.push('Email');
                        matched = true;
                    } else if (type === 'tel' || lbl.includes('phone') || lbl.includes('mobile')) {
                        if (setVal(el, p.phone)) filled.push('Phone');
                        matched = true;
                    } else if (lbl.includes('linkedin')) {
                        if (setVal(el, p.linkedin)) filled.push('LinkedIn');
                        matched = true;
                    } else if (lbl.includes('github') || lbl.includes('portfolio') || lbl.includes('website')) {
                        if (setVal(el, p.github)) filled.push('GitHub/Portfolio');
                        matched = true;
                    } else if (lbl.includes('postal') || lbl.includes('zip') || lbl.includes('pin code')) {
                        if (setVal(el, p.postal)) filled.push('Postal Code');
                        matched = true;
                    } else if (lbl.includes('country')) {
                        if (setVal(el, p.country)) filled.push('Country');
                        matched = true;
                    } else if (lbl.includes('state') || lbl.includes('province')) {
                        if (setVal(el, p.state)) filled.push('State');
                        matched = true;
                    } else if (lbl.includes('city') || lbl.includes('location') || lbl.includes('address')) {
                        if (setVal(el, p.location)) filled.push('Location');
                        matched = true;
                    } else if (lbl.includes('notice')) {
                        if (setVal(el, p.notice)) filled.push('Notice Period');
                        matched = true;
                    } else if ((lbl.includes('expected') || lbl.includes('desired') || lbl.includes('csalary')) && (lbl.includes('salary') || lbl.includes('ctc'))) {
                        const v = lbl.includes('csalary') ? p.numeric_salary : p.expected_ctc;
                        if (setVal(el, v)) filled.push('Expected Compensation');
                        matched = true;
                    } else if (lbl.includes('current') && (lbl.includes('salary') || lbl.includes('ctc'))) {
                        if (setVal(el, p.current_ctc)) filled.push('Current CTC');
                        matched = true;
                    } else if (lbl.includes('job title') || lbl.includes('current title')) {
                        if (setVal(el, p.current_title)) filled.push('Current Title');
                        matched = true;
                    } else if (lbl.includes('company') || lbl.includes('employer')) {
                        if (setVal(el, p.current_company)) filled.push('Current Company');
                        matched = true;
                    } else if (lbl.includes('university') || lbl.includes('college') || lbl.includes('school')) {
                        if (setVal(el, p.university)) filled.push('University');
                        matched = true;
                    } else if (lbl.includes('degree')) {
                        if (setVal(el, p.degree)) filled.push('Degree');
                        matched = true;
                    } else if (el.tagName === 'TEXTAREA' && (lbl.includes('cover') || lbl.includes('summary') || lbl.includes('csummary') || lbl.includes('ccoverletter'))) {
                        if (setVal(el, p.cover_note)) filled.push('Summary/Cover Note');
                        matched = true;
                    }

                    const isReq = el.required || el.getAttribute('aria-required') === 'true' || humanLabel.includes('*') || rawLabel.includes('*');
                    if (isReq && (!el.value || !el.value.trim())) {
                        const displayLbl = (humanLabel || rawLabel).slice(0, 120) || fieldKey;
                        missing_required.push(displayLbl.slice(0, 80));
                        pending_questions.push({ key: fieldKey, label: displayLbl, type: el.tagName.toLowerCase() });
                    }
                }

                // Consent checkboxes
                document.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
                    if (!isVis(cb) || cb.checked) return;
                    const lbl = getLabel(cb).toLowerCase();
                    if (lbl.includes('agree') || lbl.includes('consent') || lbl.includes('terms') || lbl.includes('acknowledge')) {
                        cb.click();
                        filled.push('Consent Checkbox');
                    }
                });

                return { filled, missing_required, pending_questions };
            }""",
            payload,
        )

        # Attach resume PDF on the first non-cover file input that doesn't already have a file
        if resume_path and os.path.exists(resume_path):
            file_inputs = page.query_selector_all('input[type="file"]')
            for fi in file_inputs:
                try:
                    existing = fi.evaluate("el => el.files && el.files.length > 0")
                    if existing:
                        continue
                    fi_lbl = (fi.evaluate("el => (el.id + ' ' + el.name + ' ' + (el.closest('div, li')?.innerText || '')).toLowerCase()") or "")
                    if "cover" in fi_lbl and len(file_inputs) > 1:
                        continue
                    fi.set_input_files(resume_path)
                    result["filled"].append(f"Resume ({os.path.basename(resume_path)})")
                except Exception:
                    pass

        return result

    def find_next_button(self, page):
        return page.query_selector(
            '[data-automation-id="bottom-navigation-next-button"], '
            'button:has-text("Save and Continue"), '
            'button:has-text("Next"), '
            'button:has-text("Continue")'
        )

    def find_submit_button(self, page):
        for sel in [
            '[data-automation-id="submit"]',
            '#submit_app',
            'button.postings-btn-submit',
            'button[type="submit"]:has-text("Submit")',
            'button:has-text("Submit Application")',
            'input[type="submit"]',
        ]:
            btn = page.query_selector(sel)
            if btn and btn.is_visible():
                return btn
        return None


class WorkdayHandler(BasePlatformHandler):
    platform_name = "Workday"

    def enter_apply_form(self, page):
        try:
            apply_btn = page.query_selector('[data-automation-id="adventureButton"], a:has-text("Apply")')
            if apply_btn and apply_btn.is_visible():
                apply_btn.click()
                page.wait_for_timeout(1800)
            af_btn = page.query_selector('[data-automation-id="autofillWithResume"], a[href*="autofillWithResume"], button:has-text("Autofill with Resume")')
            if af_btn and af_btn.is_visible():
                af_btn.click()
                page.wait_for_timeout(2500)
                return True
        except Exception:
            pass
        return False


class AshbyHandler(BasePlatformHandler):
    platform_name = "Ashby"

    def enter_apply_form(self, page):
        try:
            if "/application" not in page.url:
                btn = page.query_selector('a[href*="/application"], button:has-text("Apply for this Job")')
                if btn and btn.is_visible():
                    btn.click()
                    page.wait_for_timeout(2000)
                    return True
        except Exception:
            pass
        return False


class GreenhouseHandler(BasePlatformHandler):
    platform_name = "Greenhouse"

    def enter_apply_form(self, page):
        try:
            btn = page.query_selector('#apply_button, a:has-text("Apply for this job")')
            if btn and btn.is_visible():
                btn.click()
                page.wait_for_timeout(1500)
                return True
        except Exception:
            pass
        return False


class LeverHandler(BasePlatformHandler):
    platform_name = "Lever"

    def enter_apply_form(self, page):
        try:
            if "/apply" not in page.url:
                btn = page.query_selector('a.postings-btn[href*="/apply"], a:has-text("Apply for this job")')
                if btn and btn.is_visible():
                    btn.click()
                    page.wait_for_timeout(1500)
                    return True
        except Exception:
            pass
        return False


class BreezyHandler(BasePlatformHandler):
    platform_name = "Breezy HR"

    def enter_apply_form(self, page):
        try:
            if "/apply" not in page.url:
                btn = page.query_selector('a[href*="/apply"], a:has-text("Apply")')
                if btn and btn.is_visible():
                    btn.click()
                    page.wait_for_timeout(1500)
                    return True
        except Exception:
            pass
        return False


class AuthPortalHandler(BasePlatformHandler):
    """LinkedIn, Naukri, Indeed, Instahyre, Wellfound — require authenticated session or manual action."""

    def __init__(self, platform_name):
        self.platform_name = platform_name


def get_platform_handler(platform):
    mapping = {
        "Workday": WorkdayHandler(),
        "Ashby": AshbyHandler(),
        "Greenhouse": GreenhouseHandler(),
        "Lever": LeverHandler(),
        "Breezy HR": BreezyHandler(),
    }
    if platform in mapping:
        return mapping[platform]
    if platform in ("LinkedIn", "Naukri", "Indeed", "Instahyre", "Wellfound"):
        return AuthPortalHandler(platform)
    return BasePlatformHandler()


def _capture_proof(page, run_id):
    filename = f"agent_{re.sub(r'[^a-zA-Z0-9_-]', '_', run_id)}.png"
    path = os.path.join(PROOFS_DIR, filename)
    page.screenshot(path=path, full_page=True)
    return f"/proofs/{filename}"


def run_application_agent(url, company, role, profile, target_resume="support", custom_answers=None, approve_submit=False, existing_run_id=None, resume_text=""):
    """
    Deterministic State-Machine Runner for a single job application.
    Never loops indefinitely, checks duplicates & job existence, pauses on missing
    info / CAPTCHA / Auth / Approval, and verifies confirmation after submission.
    """
    platform = detect_platform(url)
    job_key = canonical_job_key(url, company, role)
    run_id = existing_run_id or f"RUN-{int(time.time())}-{abs(hash(job_key)) % 10000}"

    run = {
        "run_id": run_id,
        "job_key": job_key,
        "url": url,
        "platform": platform,
        "company": company or "Employer",
        "role": role or "Target Role",
        "status": STATES["OPENING"],
        "current_step": "Checking duplicate history",
        "filled_fields": [],
        "pending_questions": [],
        "missing_fields": [],
        "custom_answers": custom_answers or {},
        "error_reason": "",
        "confirmation": "",
        "proof_url": "",
    }

    # 1. Prevent duplicate submission
    if not approve_submit:
        dup = check_already_applied(job_key, url)
        if dup:
            run["status"] = STATES["ALREADY_APPLIED"]
            run["current_step"] = "Duplicate prevented"
            run["confirmation"] = dup.get("confirmation", "Previously submitted")
            return save_agent_run(run)

    # 2. Verify job exists over HTTP first
    run["status"] = STATES["VERIFYING"]
    run["current_step"] = "Verifying job URL accessibility"
    save_agent_run(run)

    ok_http, http_msg = verify_job_url_http(url)
    if not ok_http:
        run["status"] = STATES["FAILED"]
        run["error_reason"] = http_msg
        run["current_step"] = "Pre-flight verification failed"
        return save_agent_run(run)

    resume_path = (profile.get("resumes") or {}).get(target_resume, "")
    handler = get_platform_handler(platform)

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                PROFILE_DIR,
                headless=True,
                viewport={"width": 1280, "height": 900},
                args=["--disable-blink-features=AutomationControlled"],
            )
            page = context.pages[0] if context.pages else context.new_page()
            page.set_default_timeout(25000)

            page.goto(url, wait_until="domcontentloaded")
            page.wait_for_timeout(2200)

            # Confirm job is still live in rendered DOM
            expired_cue = handler.check_expired_dom(page)
            if expired_cue:
                run["status"] = STATES["FAILED"]
                run["error_reason"] = f"Job expired or unavailable ('{expired_cue}')"
                run["proof_url"] = _capture_proof(page, run_id)
                context.close()
                return save_agent_run(run)

            # Enter application form if currently on description page
            handler.enter_apply_form(page)

            # Check for auth wall / CAPTCHA right away
            blocked = handler.is_auth_or_captcha_blocked(page)
            if blocked:
                run["status"] = STATES["MANUAL"]
                run["error_reason"] = f"{blocked} on {platform}"
                run["current_step"] = f"Blocked at {platform}"
                run["proof_url"] = _capture_proof(page, run_id)
                context.close()
                return save_agent_run(run)

            # Multi-step loop with STRICT visited step signatures (zero infinite loops)
            run["status"] = STATES["FILLING"]
            visited_signatures = set()
            all_filled = []
            max_steps = 5

            for step_idx in range(max_steps):
                heading = (page.locator("h1, h2").first.inner_text() if page.locator("h1, h2").count() > 0 else "")[:60]
                sig = f"{page.url}::{heading.strip()}"
                if sig in visited_signatures:
                    # Page did not transition after previous Next/Continue -> stop instead of looping!
                    run["status"] = STATES["NEEDS_INFO"]
                    run["error_reason"] = "Form stayed on the same step after advancing; please review validation or missing fields."
                    run["proof_url"] = _capture_proof(page, run_id)
                    context.close()
                    return save_agent_run(run)
                visited_signatures.add(sig)

                step_res = handler.fill_current_step(page, profile, resume_path, custom_answers)
                all_filled.extend(step_res["filled"])
                run["filled_fields"] = list(dict.fromkeys(all_filled))
                run["current_step"] = f"Step {step_idx + 1}: {heading or platform}"

                blocked_mid = handler.is_auth_or_captcha_blocked(page)
                if blocked_mid:
                    run["status"] = STATES["MANUAL"]
                    run["error_reason"] = blocked_mid
                    run["proof_url"] = _capture_proof(page, run_id)
                    context.close()
                    return save_agent_run(run)

                if step_res["missing_required"]:
                    run["status"] = STATES["NEEDS_INFO"]
                    run["missing_fields"] = step_res["missing_required"]
                    run["pending_questions"] = step_res["pending_questions"]
                    try:
                        jd_ctx = (page.inner_text("body") or "")[:1200]
                        drafted = question_assistant.generate_answers(
                            company=company or "Employer",
                            role=role or "Target Role",
                            jd_snippet=jd_ctx,
                            questions=step_res["pending_questions"],
                            resume_text=resume_text or profile.get("resume_text", ""),
                            profile=profile,
                        )
                        run["draft_answers"] = drafted.get("answers", {})
                        run["draft_engine"] = drafted.get("engine", "local_grounded")
                        run["draft_smart_prompt"] = drafted.get("smart_prompt", "")
                    except Exception:
                        run["draft_answers"] = {}
                        run["draft_engine"] = "none"
                    run["error_reason"] = f"Missing required information: {', '.join(step_res['missing_required'][:4])}"
                    run["proof_url"] = _capture_proof(page, run_id)
                    context.close()
                    return save_agent_run(run)

                submit_btn = handler.find_submit_button(page)
                next_btn = handler.find_next_button(page)

                if submit_btn:
                    if not approve_submit:
                        run["status"] = STATES["AWAITING_APPROVAL"]
                        run["current_step"] = "Ready for final approval"
                        run["proof_url"] = _capture_proof(page, run_id)
                        context.close()
                        return save_agent_run(run)

                    # Approved: submit and VERIFY confirmation!
                    run["status"] = STATES["SUBMITTING"]
                    run["current_step"] = "Submitting application"
                    save_agent_run(run)

                    submit_btn.click()
                    page.wait_for_timeout(3500)

                    confirm = handler.check_confirmation_dom(page)
                    run["proof_url"] = _capture_proof(page, run_id)
                    if confirm:
                        run["status"] = STATES["APPLIED"]
                        run["confirmation"] = confirm
                        run["current_step"] = "Submission verified"
                    else:
                        run["status"] = STATES["FAILED"]
                        run["error_reason"] = "Submitted click performed, but no confirmation message or reference was detected on portal."
                    context.close()
                    return save_agent_run(run)

                if next_btn and next_btn.is_visible():
                    next_btn.click()
                    page.wait_for_timeout(2200)
                else:
                    run["status"] = STATES["MANUAL"]
                    run["error_reason"] = f"No Next or Submit control found on {platform}; complete manually via direct link."
                    run["proof_url"] = _capture_proof(page, run_id)
                    context.close()
                    return save_agent_run(run)

            run["status"] = STATES["MANUAL"]
            run["error_reason"] = "Exceeded max wizard steps without reaching Submit."
            run["proof_url"] = _capture_proof(page, run_id)
            context.close()
            return save_agent_run(run)

    except Exception as e:
        run["status"] = STATES["FAILED"]
        run["error_reason"] = str(e)
        return save_agent_run(run)
