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
import ats_engine
import job_verifier
import question_assistant

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(BASE_DIR, "jobs.db")
PROOFS_DIR = os.path.join(BASE_DIR, "proofs")
PROFILE_DIR = os.path.join(BASE_DIR, ".browser_profile")

os.makedirs(PROOFS_DIR, exist_ok=True)

# Exact 6 user-facing application tracking statuses required by product spec
TRACKING_STATUSES = {
    "READY_TO_APPLY": "Ready to Apply",
    "AUTOFILLED": "Autofilled",
    "AWAITING_APPROVAL": "Awaiting Approval",
    "SUBMITTED": "Submitted",
    "SUBMISSION_FAILED": "Submission Failed",
    "MANUAL_ACTION_REQUIRED": "Manual Action Required",
}

STATES = {
    "NOT_STARTED": "Ready to Apply",
    "READY_TO_APPLY": "Ready to Apply",
    "OPENING": "Opening Job",
    "VERIFYING": "Verifying Job",
    "FILLING": "Autofilled",
    "AUTOFILLED": "Autofilled",
    "NEEDS_INFO": "Autofilled",
    "AWAITING_APPROVAL": "Awaiting Approval",
    "READY_TO_SUBMIT": "Awaiting Approval",
    "SUBMITTING": "Submitting Application",
    "APPLIED": "Submitted",
    "ALREADY_APPLIED": "Submitted",
    "FAILED": "Submission Failed",
    "MANUAL": "Manual Action Required",
}


def map_to_tracking_status(raw_status, filled_count=0):
    """Normalize any internal or legacy status string to one of the 6 canonical tracking statuses."""
    s = (raw_status or "").strip()
    if s in TRACKING_STATUSES.values():
        return s
    low = s.lower()
    if "already applied" in low or "successfully applied" in low or low == "submitted" or "submitted (" in low:
        return TRACKING_STATUSES["SUBMITTED"]
    if "awaiting approval" in low or "ready to submit" in low:
        return TRACKING_STATUSES["AWAITING_APPROVAL"]
    if "manual" in low:
        return TRACKING_STATUSES["MANUAL_ACTION_REQUIRED"]
    if "fail" in low:
        return TRACKING_STATUSES["SUBMISSION_FAILED"]
    if "additional information" in low or "filling" in low or "autofill" in low:
        return TRACKING_STATUSES["AUTOFILLED"] if filled_count > 0 or "autofill" in low or "additional" in low else TRACKING_STATUSES["READY_TO_APPLY"]
    return TRACKING_STATUSES["READY_TO_APPLY"]


def normalize_question_key(label):
    """Canonicalize form question labels so saved answers can be reused across job portals."""
    cleaned = re.sub(r"\*+", " ", str(label or ""))
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned.lower()).strip()
    return cleaned[:120]


def merge_saved_question_answers(existing_saved, new_answers, pending_questions=None):
    """Merge newly supplied applicant answers into persistent saved_question_answers dictionary."""
    merged = dict(existing_saved or {})
    key_to_label = {}
    for q in (pending_questions or []):
        if isinstance(q, dict) and q.get("key") and q.get("label"):
            key_to_label[str(q["key"])] = str(q["label"])
    for raw_k, raw_v in (new_answers or {}).items():
        if raw_v is None:
            continue
        val = str(raw_v).strip()
        if not val:
            continue
        nk = normalize_question_key(raw_k)
        if nk:
            merged[nk] = val
        human_lbl = key_to_label.get(str(raw_k))
        if human_lbl:
            nl = normalize_question_key(human_lbl)
            if nl:
                merged[nl] = val
    return merged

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


def _connect_db():
    conn = sqlite3.connect(DB_FILE, timeout=30.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=15000;")
    except Exception:
        pass
    return conn


def ensure_agent_tables():
    conn = _connect_db()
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
            tracking_status TEXT,
            current_step TEXT,
            filled_fields TEXT,
            pending_questions TEXT,
            missing_fields TEXT,
            custom_answers TEXT,
            error_reason TEXT,
            confirmation TEXT,
            proof_url TEXT,
            application_date TEXT,
            updated_at TEXT NOT NULL
        )
        """
    )
    for col_def in ("tracking_status TEXT", "application_date TEXT"):
        try:
            cur.execute(f"ALTER TABLE agent_runs ADD COLUMN {col_def}")
        except Exception:
            pass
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
    if "smartrecruiters.com" in low:
        return "SmartRecruiters"
    if "icims.com" in low:
        return "iCIMS"
    if "zohorecruit" in low or "recruit.zoho." in low:
        return "Zoho Recruit"
    if "keka.com" in low:
        return "Keka"
    if "recruitee.com" in low:
        return "Recruitee"
    if "workable.com" in low:
        return "Workable"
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
    conn = _connect_db()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(
        """
        SELECT * FROM agent_runs
        WHERE job_key = ?
          AND (status IN ('Submitted', 'Successfully Applied') OR tracking_status = 'Submitted')
          AND COALESCE(current_step, '') != 'Duplicate prevented'
        ORDER BY updated_at DESC LIMIT 1
        """,
        (job_key,),
    )
    row = cur.fetchone()
    if row:
        conn.close()
        return dict(row)
    cur.execute(
        "SELECT * FROM applications WHERE direct_apply_url = ? AND (status = 'Submitted' OR status LIKE '%Submitted%' OR status LIKE '%Successfully Applied%') LIMIT 1",
        (url,),
    )
    app_row = cur.fetchone()
    conn.close()
    return dict(app_row) if app_row else None


def save_agent_run(run):
    ensure_agent_tables()
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    run["updated_at"] = now_str
    if not run.get("application_date"):
        run["application_date"] = now_str
    run["tracking_status"] = map_to_tracking_status(
        run.get("tracking_status") or run.get("status"),
        filled_count=len(run.get("filled_fields") or []),
    )
    run["status"] = run["tracking_status"]
    conn = _connect_db()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT OR REPLACE INTO agent_runs (
            run_id, job_key, url, platform, company, role, status, tracking_status,
            current_step, filled_fields, pending_questions, missing_fields, custom_answers,
            error_reason, confirmation, proof_url, application_date, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run["run_id"],
            run["job_key"],
            run["url"],
            run["platform"],
            run.get("company", ""),
            run.get("role", ""),
            run["status"],
            run["tracking_status"],
            run.get("current_step", ""),
            json.dumps(run.get("filled_fields", [])),
            json.dumps(run.get("pending_questions", [])),
            json.dumps(run.get("missing_fields", [])),
            json.dumps(run.get("custom_answers", {})),
            run.get("error_reason", ""),
            run.get("confirmation", ""),
            run.get("proof_url", ""),
            run["application_date"],
            now_str,
        ),
    )
    conn.commit()
    conn.close()
    return run


def load_agent_runs(limit=50):
    ensure_agent_tables()
    conn = _connect_db()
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
        r["tracking_status"] = map_to_tracking_status(
            r.get("tracking_status") or r.get("status"),
            filled_count=len(r.get("filled_fields") or []),
        )
        r["status"] = r["tracking_status"]
        if not r.get("application_date"):
            r["application_date"] = r.get("updated_at", "")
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

    def get_active_frame(self, page):
        """Return the frame containing the most visible form controls (handles embedded ATS iframes)."""
        best_ctx = page
        best_score = -1
        try:
            frames = [page.main_frame] + [f for f in page.frames if f != page.main_frame]
            for fr in frames:
                try:
                    cnt = fr.evaluate(
                        """() => document.querySelectorAll('input:not([type="hidden"]), select, textarea').length"""
                    )
                    if cnt > best_score:
                        best_score = cnt
                        best_ctx = fr
                except Exception:
                    continue
        except Exception:
            return page
        return best_ctx

    def get_step_signature(self, ctx):
        """Compute a rich step signature so SPA wizards don't false-trigger duplicate-step aborts."""
        try:
            return ctx.evaluate(
                """() => {
                    const isVis = (el) => {
                        if (!el) return false;
                        const s = getComputedStyle(el);
                        const r = el.getBoundingClientRect();
                        return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 2 && r.height > 2;
                    };
                    const visHeading = Array.from(document.querySelectorAll('[data-automation-id="pageHeaderTitle"], h1, h2')).find(isVis);
                    const h = (visHeading?.innerText || '').trim().slice(0, 60);
                    const stepTxt = (document.querySelector('[aria-current="step"], .step.active, [data-automation-id="progressBarActiveStep"]')?.innerText || '').trim().slice(0, 40);
                    const fields = Array.from(document.querySelectorAll('input:not([type="hidden"]), select, textarea')).filter(isVis);
                    const firstKey = fields[0] ? (fields[0].name || fields[0].id || fields[0].type || '') : '';
                    return `${location.href}::${h}::${stepTxt}::${fields.length}::${firstKey}`;
                }"""
            )
        except Exception:
            return getattr(ctx, "url", "")

    def fill_current_step(self, page, profile, resume_path, custom_answers, frame=None, resume_text=""):
        """
        Fills ONLY empty factual fields from profile/resume, saved_question_answers, & explicit custom_answers
        across inputs, textareas, <select> dropdowns, radio groups, checkboxes, and file uploads.
        Never invents missing qualifications and never overwrites existing non-empty values.
        Returns dict: {filled: [...], missing_required: [...], pending_questions: [...], validation_errors: [...]}
        """
        ctx = frame or self.get_active_frame(page)
        parsed_res = {}
        raw_rtext = (resume_text or profile.get("resume_text") or "").strip()
        if raw_rtext:
            try:
                parsed_res = ats_engine.parse_resume_comprehensive(raw_rtext)
            except Exception:
                parsed_res = {}

        confirmed_prof = profile.get("confirmed_applicant_profile") or {}
        full_name = (profile.get("name") or "").strip()
        parts = full_name.split()
        first_name = parts[0] if parts else ""
        last_name = " ".join(parts[1:]) if len(parts) > 1 else ""

        expected_sal = str(profile.get("expected_ctc") or "")
        sal_nums = re.findall(r"\d+(?:\.\d+)?", expected_sal)
        clean_sal = sal_nums[-1] if sal_nums else expected_sal

        exp_raw = str(profile.get("experience") or "")
        if not exp_raw and parsed_res.get("years_exp") is not None:
            exp_raw = f"{parsed_res['years_exp']} years"
        exp_nums = re.findall(r"\d+(?:\.\d+)?", exp_raw)
        exp_years = exp_nums[0] if exp_nums else ""

        loc_city = (
            profile.get("location")
            or ((confirmed_prof.get("location") or {}).get("city"))
            or ((parsed_res.get("location") or {}).get("city"))
            or ""
        )
        loc_state = (
            profile.get("state")
            or ((confirmed_prof.get("location") or {}).get("state"))
            or ((parsed_res.get("location") or {}).get("state"))
            or ""
        )
        loc_country = (
            profile.get("country")
            or ((confirmed_prof.get("location") or {}).get("country"))
            or ((parsed_res.get("location") or {}).get("country"))
            or ""
        )

        verified_skills_list = (
            confirmed_prof.get("core_skills")
            or parsed_res.get("core_skills")
            or parsed_res.get("skills")
            or []
        )
        verified_skills_str = ", ".join(str(s) for s in verified_skills_list[:12] if s)

        verified_degree = (
            profile.get("degree")
            or ((parsed_res.get("education_details") or [None])[0])
            or ((parsed_res.get("qualifications") or [None])[0])
            or ""
        )
        verified_title = (
            profile.get("current_title")
            or confirmed_prof.get("primary_title")
            or parsed_res.get("primary_title")
            or ""
        )

        # Merge persistent saved_question_answers with run-specific custom_answers (explicit custom_answers win)
        norm_custom = {}
        for src_dict in (profile.get("saved_question_answers") or {}, custom_answers or {}):
            for ck, cv in src_dict.items():
                if cv is None or str(cv).strip() == "":
                    continue
                norm_custom[str(ck)] = str(cv)
                norm_custom[normalize_question_key(ck)] = str(cv)

        payload = {
            "full_name": full_name,
            "first_name": first_name,
            "last_name": last_name,
            "email": profile.get("email", ""),
            "phone": re.sub(r"[^0-9+]", "", profile.get("phone", ""))[-10:],
            "location": loc_city,
            "country": loc_country,
            "state": loc_state,
            "postal": profile.get("postal_code", ""),
            "linkedin": profile.get("linkedin_url", ""),
            "github": profile.get("github_url", ""),
            "notice": profile.get("notice_period", ""),
            "current_ctc": profile.get("current_ctc", ""),
            "expected_ctc": expected_sal,
            "numeric_salary": clean_sal,
            "experience": exp_raw,
            "experience_years": exp_years,
            "current_title": verified_title,
            "current_company": profile.get("current_company", ""),
            "degree": verified_degree,
            "major": profile.get("field_of_study", ""),
            "university": profile.get("university", ""),
            "grad_year": str(profile.get("grad_year", "")),
            "skills": verified_skills_str,
            "work_authorized": str(profile.get("work_authorized", "")),
            "require_sponsorship": str(profile.get("require_sponsorship", "")),
            "willing_to_relocate": str(profile.get("willing_to_relocate", "")),
            "cover_note": profile.get("default_cover_note", ""),
            "custom_answers": norm_custom,
        }

        result = ctx.evaluate(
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
                const normText = (txt) => (txt || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
                const isGenericPlaceholder = (txt) => /^(type here|enter|select|answer|\\.\\.\\.|choose|--)/i.test((txt || '').trim());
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
                    const wrap = el.closest('[data-automation-id], [class*="field"], [class*="question"], .form-group, li, section, fieldset');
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
                const lookupCustom = (fieldKey, humanLabel, rawLabel) => {
                    const candidates = [fieldKey, normText(fieldKey), normText(humanLabel), normText(rawLabel)];
                    for (const k of candidates) {
                        if (k && p.custom_answers[k]) return p.custom_answers[k];
                    }
                    for (const [ck, cv] of Object.entries(p.custom_answers)) {
                        if (ck.length >= 6 && normText(humanLabel).includes(ck)) return cv;
                    }
                    return '';
                };
                const setVal = (el, val) => {
                    if (val === undefined || val === null || String(val).trim() === '') return false;
                    if (el.value && el.value.trim() !== '') return false;
                    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
                    if (setter) setter.call(el, String(val));
                    else el.value = String(val);
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    el.dispatchEvent(new Event('blur', { bubbles: true }));
                    return true;
                };
                const resolveProfileValueForLabel = (lbl, type) => {
                    if (/\\b(first[\\s_-]*name|legalname\\.firstname|legalnamesection_firstname)\\b/.test(lbl)) return ['First Name', p.first_name];
                    if (/\\b(last[\\s_-]*name|surname|legalname\\.lastname|legalnamesection_lastname)\\b/.test(lbl)) return ['Last Name', p.last_name];
                    if (/\\b(full[\\s_-]*name|your name|cname)\\b/.test(lbl) || (lbl.includes('name') && !lbl.includes('company') && !lbl.includes('school') && !lbl.includes('university') && !lbl.includes('user'))) return ['Full Name', p.full_name];
                    if (type === 'email' || lbl.includes('email')) return ['Email', p.email];
                    if (type === 'tel' || lbl.includes('phone') || lbl.includes('mobile')) return ['Phone', p.phone];
                    if (lbl.includes('linkedin')) return ['LinkedIn', p.linkedin];
                    if (lbl.includes('github') || lbl.includes('portfolio') || lbl.includes('website') || type === 'url') return ['GitHub/Portfolio', p.github || p.linkedin];
                    if (lbl.includes('postal') || lbl.includes('zip') || lbl.includes('pin code')) return ['Postal Code', p.postal];
                    if (lbl.includes('country')) return ['Country', p.country];
                    if (lbl.includes('state') || lbl.includes('province')) return ['State', p.state];
                    if (lbl.includes('city') || lbl.includes('location') || lbl.includes('address')) return ['Location', p.location];
                    if (lbl.includes('notice')) return ['Notice Period', p.notice];
                    if ((lbl.includes('expected') || lbl.includes('desired') || lbl.includes('csalary')) && (lbl.includes('salary') || lbl.includes('ctc') || lbl.includes('compensation'))) {
                        return ['Expected Compensation', (lbl.includes('csalary') || type === 'number') ? p.numeric_salary : p.expected_ctc];
                    }
                    if (lbl.includes('current') && (lbl.includes('salary') || lbl.includes('ctc') || lbl.includes('compensation'))) return ['Current CTC', p.current_ctc];
                    if (lbl.includes('years of experience') || lbl.includes('total experience') || lbl.includes('work experience') || (type === 'number' && lbl.includes('experience'))) {
                        return ['Years of Experience', p.experience_years || p.experience];
                    }
                    if (lbl.includes('skill') || lbl.includes('competenc') || lbl.includes('tech stack')) return ['Skills', p.skills];
                    if (lbl.includes('job title') || lbl.includes('current title') || lbl.includes('headline') || lbl.includes('jobtitle')) return ['Current Title', p.current_title];
                    if (lbl.includes('company') || lbl.includes('employer')) return ['Current Company', p.current_company];
                    if (lbl.includes('university') || lbl.includes('college') || lbl.includes('school')) return ['University', p.university];
                    if (lbl.includes('major') || lbl.includes('field of study') || lbl.includes('field-of-study') || lbl.includes('discipline')) return ['Field of Study', p.major];
                    if (lbl.includes('grad') && lbl.includes('year')) return ['Graduation Year', p.grad_year];
                    if (lbl.includes('degree') || lbl.includes('education') || lbl.includes('qualification')) return ['Degree', p.degree];
                    if (lbl.includes('authorized') || lbl.includes('eligible to work') || lbl.includes('legally')) return ['Work Authorization', p.work_authorized];
                    if (lbl.includes('sponsor') || lbl.includes('visa')) return ['Visa Sponsorship', p.require_sponsorship];
                    if (lbl.includes('relocat')) return ['Willing to Relocate', p.willing_to_relocate];
                    if (lbl.includes('gender') || lbl.includes('veteran') || lbl.includes('disability') || lbl.includes('race') || lbl.includes('ethnicity') || lbl.includes('hispanic')) {
                        return ['Voluntary Disclosure', 'Prefer not to say'];
                    }
                    if (lbl.includes('how did you hear') || lbl.includes('referral source') || lbl.includes('source')) {
                        return ['Application Source', 'Company Website'];
                    }
                    return [null, ''];
                };

                const filled = [];
                const missing_required = [];
                const pending_questions = [];

                // 1. Fill text, email, tel, url, number, date inputs and textareas
                const inputs = Array.from(document.querySelectorAll('input, textarea'));
                for (const el of inputs) {
                    if (!isVis(el) || isHoneypot(el)) continue;
                    const type = (el.type || '').toLowerCase();
                    if (['hidden', 'submit', 'button', 'file', 'checkbox', 'radio', 'password'].includes(type)) continue;

                    const humanLabel = getHumanLabel(el);
                    const rawLabel = getLabel(el);
                    const lbl = rawLabel.toLowerCase();
                    const fieldKey = el.name || el.id || humanLabel.slice(0, 60) || rawLabel.slice(0, 60);

                    const customVal = lookupCustom(fieldKey, humanLabel, rawLabel);
                    if (customVal && setVal(el, customVal)) {
                        filled.push(fieldKey);
                        continue;
                    }

                    const [matchedName, matchedVal] = resolveProfileValueForLabel(lbl, type);
                    if (matchedName && setVal(el, matchedVal)) {
                        filled.push(matchedName);
                    } else if (el.tagName === 'TEXTAREA' && (lbl.includes('cover') || lbl.includes('summary') || lbl.includes('csummary') || lbl.includes('ccoverletter') || lbl.includes('additional information'))) {
                        if (setVal(el, p.cover_note)) filled.push('Summary/Cover Note');
                    }

                    const isReq = el.required || el.getAttribute('aria-required') === 'true' || humanLabel.includes('*') || rawLabel.includes('*');
                    if (isReq && (!el.value || !el.value.trim())) {
                        const displayLbl = (humanLabel || rawLabel).slice(0, 120) || fieldKey;
                        missing_required.push(displayLbl.slice(0, 80));
                        pending_questions.push({ key: fieldKey, label: displayLbl, type: el.tagName.toLowerCase() });
                    }
                }

                // 2. Fill <select> dropdowns
                const selects = Array.from(document.querySelectorAll('select'));
                for (const sel of selects) {
                    if (!isVis(sel)) continue;
                    const curOpt = sel.options[sel.selectedIndex];
                    const curText = (curOpt ? curOpt.text : '').trim();
                    const hasVal = sel.value && sel.value.trim() !== '' && !isGenericPlaceholder(curText);
                    if (hasVal) continue;

                    const humanLabel = getHumanLabel(sel);
                    const rawLabel = getLabel(sel);
                    const lbl = rawLabel.toLowerCase();
                    const fieldKey = sel.name || sel.id || humanLabel.slice(0, 60) || rawLabel.slice(0, 60);

                    let desired = lookupCustom(fieldKey, humanLabel, rawLabel);
                    let matchedName = desired ? fieldKey : null;
                    if (!desired) {
                        const [mName, mVal] = resolveProfileValueForLabel(lbl, 'select');
                        matchedName = mName;
                        desired = mVal;
                    }

                    let picked = false;
                    if (desired) {
                        const want = normText(desired);
                        const opts = Array.from(sel.options).filter(o => o.value !== '' && !isGenericPlaceholder(o.text));
                        let best = opts.find(o => normText(o.text) === want || normText(o.value) === want);
                        if (!best) best = opts.find(o => normText(o.text).includes(want) || want.includes(normText(o.text)));
                        if (!best && want.includes('prefer not')) {
                            best = opts.find(o => /decline|prefer not|do not wish|not to say/i.test(o.text));
                        }
                        if (!best && matchedName === 'Application Source') {
                            best = opts.find(o => /website|job board|online|career|other/i.test(o.text)) || opts[0];
                        }
                        if (!best && matchedName === 'Years of Experience' && p.experience_years) {
                            const yrs = parseFloat(p.experience_years);
                            best = opts.find(o => {
                                const nums = (o.text.match(/\\d+/g) || []).map(Number);
                                if (nums.length >= 2) return yrs >= nums[0] && yrs <= nums[1];
                                if (nums.length === 1) return Math.abs(yrs - nums[0]) <= 1;
                                return false;
                            });
                        }
                        if (best) {
                            sel.value = best.value;
                            sel.dispatchEvent(new Event('input', { bubbles: true }));
                            sel.dispatchEvent(new Event('change', { bubbles: true }));
                            filled.push(matchedName || fieldKey);
                            picked = true;
                        }
                    }

                    const isReq = sel.required || sel.getAttribute('aria-required') === 'true' || humanLabel.includes('*') || rawLabel.includes('*');
                    if (isReq && !picked) {
                        const optsList = Array.from(sel.options).filter(o => o.value !== '' && !isGenericPlaceholder(o.text)).map(o => o.text.trim()).slice(0, 8);
                        const displayLbl = (humanLabel || rawLabel).slice(0, 120) || fieldKey;
                        missing_required.push(displayLbl.slice(0, 80));
                        pending_questions.push({ key: fieldKey, label: displayLbl, type: 'select', options: optsList });
                    }
                }

                // 3. Fill <input type="radio"> groups
                const radioGroups = new Map();
                document.querySelectorAll('input[type="radio"]').forEach((rd) => {
                    if (!isVis(rd) && !rd.closest('label')) return;
                    const gKey = rd.name || getHumanLabel(rd.closest('fieldset, [role="radiogroup"]') || rd) || 'radio';
                    if (!radioGroups.has(gKey)) radioGroups.set(gKey, []);
                    radioGroups.get(gKey).push(rd);
                });
                for (const [gKey, radios] of radioGroups.entries()) {
                    if (radios.some(r => r.checked)) continue;
                    const container = radios[0].closest('fieldset, [role="radiogroup"], [class*="question"], [class*="field"], .form-group, li') || radios[0];
                    const qEl = container.querySelector('legend, label, h3, h4, [class*="label"], [class*="title"]');
                    const qLabel = (qEl ? qEl.innerText : getHumanLabel(radios[0])).replace(/\\s+/g, ' ').trim();
                    const lbl = qLabel.toLowerCase();

                    let desired = lookupCustom(gKey, qLabel, qLabel);
                    let matchedName = desired ? gKey : null;
                    if (!desired) {
                        const [mName, mVal] = resolveProfileValueForLabel(lbl, 'radio');
                        matchedName = mName;
                        desired = mVal;
                    }
                    if (!desired && /\\b(18 years|background check|consent|acknowledge|agree)\\b/.test(lbl)) {
                        desired = 'Yes';
                        matchedName = 'Eligibility Confirmation';
                    }

                    let clicked = false;
                    if (desired) {
                        const want = normText(desired);
                        for (const rd of radios) {
                            const rLbl = (rd.closest('label')?.innerText || document.querySelector(`label[for="${CSS.escape(rd.id || '')}"]`)?.innerText || rd.value || '').trim();
                            const rNorm = normText(rLbl);
                            if (rNorm === want || rNorm.includes(want) || (want.includes('prefer not') && /decline|prefer not|do not wish/i.test(rLbl))) {
                                rd.click();
                                rd.dispatchEvent(new Event('change', { bubbles: true }));
                                filled.push(matchedName || gKey);
                                clicked = true;
                                break;
                            }
                        }
                    }

                    const isReq = radios.some(r => r.required || r.getAttribute('aria-required') === 'true') || qLabel.includes('*');
                    if (isReq && !clicked) {
                        const optsList = radios.map(rd => (rd.closest('label')?.innerText || rd.value || '').trim()).filter(Boolean);
                        missing_required.push(qLabel.slice(0, 80));
                        pending_questions.push({ key: gKey, label: qLabel.slice(0, 120), type: 'radio', options: optsList });
                    }
                }

                // 4. Consent checkboxes
                document.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
                    if (!isVis(cb) || cb.checked) return;
                    const lbl = getLabel(cb).toLowerCase();
                    if (lbl.includes('agree') || lbl.includes('consent') || lbl.includes('terms') || lbl.includes('acknowledge') || lbl.includes('privacy')) {
                        cb.click();
                        filled.push('Consent Checkbox');
                    }
                });

                // 5. Collect any visible inline validation errors
                const validation_errors = [];
                document.querySelectorAll('[aria-invalid="true"], [data-automation-id="errorMessage"], .field-error, .error-message').forEach((errEl) => {
                    if (isVis(errEl) && errEl.innerText) {
                        const txt = errEl.innerText.trim().slice(0, 100);
                        if (txt) validation_errors.push(txt);
                    }
                });

                return { filled, missing_required, pending_questions, validation_errors };
            }""",
            payload,
        )

        # Attach resume PDF on the first non-cover file input that doesn't already have a file
        if resume_path and os.path.exists(resume_path):
            file_inputs = ctx.query_selector_all('input[type="file"]')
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

    def find_next_button(self, page, frame=None):
        ctx = frame or self.get_active_frame(page)
        for sel in [
            '[data-automation-id="bottom-navigation-next-button"]',
            'button:has-text("Save and Continue")',
            'button:has-text("Save & Continue")',
            'button:has-text("Continue to next step")',
            'button:has-text("Next Step")',
            'button:has-text("Next")',
            'button:has-text("Continue")',
            'button:has-text("Review")',
            'input[type="button"][value*="Next" i]',
            'input[type="button"][value*="Continue" i]',
            'a[role="button"]:has-text("Next")',
            'a[role="button"]:has-text("Continue")',
        ]:
            try:
                for btn in ctx.query_selector_all(sel):
                    if btn and btn.is_visible():
                        return btn
            except Exception:
                continue
        return None

    def find_submit_button(self, page, frame=None):
        ctx = frame or self.get_active_frame(page)
        for sel in [
            '[data-automation-id="bottom-navigation-submit-button"]',
            '[data-automation-id="submit"]',
            '#submit_app',
            'button.postings-btn-submit',
            'button[type="submit"]:has-text("Submit")',
            'button:has-text("Submit Application")',
            'button:has-text("Submit my application")',
            'button:has-text("Complete Application")',
            'button:has-text("Send Application")',
            'input[type="submit"]',
        ]:
            try:
                for btn in ctx.query_selector_all(sel):
                    if btn and btn.is_visible():
                        return btn
            except Exception:
                continue
        return None


class WorkdayHandler(BasePlatformHandler):
    platform_name = "Workday"

    def enter_apply_form(self, page):
        try:
            apply_btn = page.query_selector(
                '[data-automation-id="adventureButton"], [data-automation-id="applyButton"], a:has-text("Apply"), button:has-text("Apply")'
            )
            if apply_btn and apply_btn.is_visible():
                apply_btn.click()
                page.wait_for_timeout(1800)
            af_btn = page.query_selector(
                '[data-automation-id="autofillWithResume"], a[href*="autofillWithResume"], button:has-text("Autofill with Resume")'
            )
            if af_btn and af_btn.is_visible():
                af_btn.click()
                page.wait_for_timeout(2200)
                return True
            manual_btn = page.query_selector(
                '[data-automation-id="applyManually"], a[href*="applyManually"], button:has-text("Apply Manually"), a:has-text("Apply Manually")'
            )
            if manual_btn and manual_btn.is_visible():
                manual_btn.click()
                page.wait_for_timeout(2200)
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


class SmartRecruitersHandler(BasePlatformHandler):
    platform_name = "SmartRecruiters"

    def enter_apply_form(self, page):
        try:
            btn = page.query_selector('a[href*="/apply"], button:has-text("I\'m interested"), button:has-text("Apply")')
            if btn and btn.is_visible():
                btn.click()
                page.wait_for_timeout(1800)
                return True
        except Exception:
            pass
        return False


class RecruiteeHandler(BasePlatformHandler):
    platform_name = "Recruitee"

    def enter_apply_form(self, page):
        try:
            btn = page.query_selector('a[href*="#apply"], button:has-text("Apply for this job"), a:has-text("Apply")')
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
        "SmartRecruiters": SmartRecruitersHandler(),
        "Recruitee": RecruiteeHandler(),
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


SUPPORTED_AUTO_SUBMIT_PLATFORMS = {
    "Workday",
    "Greenhouse",
    "Lever",
    "Ashby",
    "Breezy HR",
    "SmartRecruiters",
    "Recruitee",
    "Company ATS",
}


def run_application_agent(
    url,
    company,
    role,
    profile,
    target_resume="support",
    custom_answers=None,
    approve_submit=False,
    existing_run_id=None,
    resume_text="",
    autofill_enabled=True,
    auto_submit_enabled=False,
    explicit_submit_consent=False,
):
    """
    Deterministic State-Machine Runner for a single job application.
    Enforces independent Autofill and Auto-Submit controls, explicit submission consent,
    saved-answer reuse, duplicate prevention, zero security-bypass, and exact 6-status tracking:
      Ready to Apply | Autofilled | Awaiting Approval | Submitted | Submission Failed | Manual Action Required
    """
    platform = detect_platform(url)
    job_key = canonical_job_key(url, company, role)
    run_id = existing_run_id or f"RUN-{int(time.time())}-{abs(hash(job_key)) % 10000}"

    # Submission is permitted ONLY when explicitly approved in review OR when both auto_submit_enabled and explicit_submit_consent are True
    effective_submit_allowed = bool(approve_submit or (auto_submit_enabled and explicit_submit_consent))

    run = {
        "run_id": run_id,
        "job_key": job_key,
        "url": url,
        "platform": platform,
        "company": company or "Employer",
        "role": role or "Target Role",
        "status": TRACKING_STATUSES["READY_TO_APPLY"],
        "tracking_status": TRACKING_STATUSES["READY_TO_APPLY"],
        "current_step": "Checking duplicate history",
        "filled_fields": [],
        "pending_questions": [],
        "missing_fields": [],
        "custom_answers": custom_answers or {},
        "autofill_enabled": bool(autofill_enabled),
        "auto_submit_enabled": bool(auto_submit_enabled),
        "explicit_submit_consent": bool(explicit_submit_consent),
        "duplicate_prevented": False,
        "error_reason": "",
        "confirmation": "",
        "proof_url": "",
    }

    # 1. Prevent duplicate submission to the same job
    dup = check_already_applied(job_key, url)
    if dup:
        run["status"] = TRACKING_STATUSES["SUBMITTED"]
        run["tracking_status"] = TRACKING_STATUSES["SUBMITTED"]
        run["duplicate_prevented"] = True
        run["current_step"] = "Duplicate prevented"
        run["confirmation"] = dup.get("confirmation") or "Already submitted to this job — duplicate application prevented."
        return save_agent_run(run)

    # 2. Verify job exists over HTTP first
    run["current_step"] = "Verifying job URL accessibility"
    save_agent_run(run)

    ok_http, http_msg = verify_job_url_http(url)
    if not ok_http:
        run["status"] = TRACKING_STATUSES["SUBMISSION_FAILED"]
        run["tracking_status"] = TRACKING_STATUSES["SUBMISSION_FAILED"]
        run["error_reason"] = http_msg
        run["current_step"] = "Pre-flight verification failed"
        return save_agent_run(run)

    # 3. Respect independent 'Enable Smart Autofill' user control
    if not autofill_enabled and not approve_submit:
        run["status"] = TRACKING_STATUSES["READY_TO_APPLY"]
        run["tracking_status"] = TRACKING_STATUSES["READY_TO_APPLY"]
        run["current_step"] = "Job verified — Smart Autofill disabled by user"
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
                run["status"] = TRACKING_STATUSES["SUBMISSION_FAILED"]
                run["tracking_status"] = TRACKING_STATUSES["SUBMISSION_FAILED"]
                run["error_reason"] = f"Job expired or unavailable ('{expired_cue}')"
                run["proof_url"] = _capture_proof(page, run_id)
                context.close()
                return save_agent_run(run)

            # Enter application form if currently on description page
            handler.enter_apply_form(page)

            # Never bypass CAPTCHAs, OTPs, or login protections
            blocked = handler.is_auth_or_captcha_blocked(page)
            if blocked:
                run["status"] = TRACKING_STATUSES["MANUAL_ACTION_REQUIRED"]
                run["tracking_status"] = TRACKING_STATUSES["MANUAL_ACTION_REQUIRED"]
                run["error_reason"] = f"{blocked} on {platform} — please complete sign-in/verification directly on the portal."
                run["current_step"] = f"Manual verification required on {platform}"
                run["proof_url"] = _capture_proof(page, run_id)
                context.close()
                return save_agent_run(run)

            # Multi-step loop with STRICT visited step signatures (zero infinite loops)
            visited_signatures = set()
            all_filled = []
            max_steps = 10

            for step_idx in range(max_steps):
                active_frame = handler.get_active_frame(page)
                heading = ""
                try:
                    if active_frame.locator("h1, h2").count() > 0:
                        heading = active_frame.locator("h1, h2").first.inner_text()[:60]
                except Exception:
                    heading = ""
                sig = handler.get_step_signature(active_frame)
                if sig in visited_signatures:
                    run["status"] = TRACKING_STATUSES["AUTOFILLED"] if all_filled else TRACKING_STATUSES["MANUAL_ACTION_REQUIRED"]
                    run["tracking_status"] = run["status"]
                    run["error_reason"] = "Form stayed on the same step after advancing; please review validation or complete manually."
                    run["proof_url"] = _capture_proof(page, run_id)
                    context.close()
                    return save_agent_run(run)
                visited_signatures.add(sig)

                step_res = handler.fill_current_step(
                    page,
                    profile,
                    resume_path,
                    custom_answers,
                    frame=active_frame,
                    resume_text=resume_text,
                )
                all_filled.extend(step_res["filled"])
                run["filled_fields"] = list(dict.fromkeys(all_filled))
                run["current_step"] = f"Step {step_idx + 1}: {heading or platform}"

                blocked_mid = handler.is_auth_or_captcha_blocked(page)
                if blocked_mid:
                    run["status"] = TRACKING_STATUSES["MANUAL_ACTION_REQUIRED"]
                    run["tracking_status"] = TRACKING_STATUSES["MANUAL_ACTION_REQUIRED"]
                    run["error_reason"] = f"{blocked_mid} — autofilled available fields; complete final step manually."
                    run["proof_url"] = _capture_proof(page, run_id)
                    context.close()
                    return save_agent_run(run)

                # Never submit incomplete applications
                if step_res["missing_required"] or step_res.get("validation_errors"):
                    run["status"] = TRACKING_STATUSES["AUTOFILLED"]
                    run["tracking_status"] = TRACKING_STATUSES["AUTOFILLED"]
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
                    val_note = f" (Validation: {'; '.join(step_res.get('validation_errors', [])[:2])})" if step_res.get("validation_errors") else ""
                    missing_txt = ", ".join(step_res["missing_required"][:4]) if step_res["missing_required"] else "Form validation requires attention"
                    run["error_reason"] = f"Autofilled verified fields; additional input required before submission: {missing_txt}{val_note}"
                    run["proof_url"] = _capture_proof(page, run_id)
                    context.close()
                    return save_agent_run(run)

                submit_btn = handler.find_submit_button(page, frame=active_frame)
                next_btn = handler.find_next_button(page, frame=active_frame)

                if submit_btn:
                    if platform not in SUPPORTED_AUTO_SUBMIT_PLATFORMS:
                        run["status"] = TRACKING_STATUSES["MANUAL_ACTION_REQUIRED"]
                        run["tracking_status"] = TRACKING_STATUSES["MANUAL_ACTION_REQUIRED"]
                        run["current_step"] = f"Autofilled on {platform} — complete final submission manually"
                        run["error_reason"] = f"{platform} does not support automated submission; available fields were autofilled."
                        run["proof_url"] = _capture_proof(page, run_id)
                        context.close()
                        return save_agent_run(run)

                    if not effective_submit_allowed:
                        run["status"] = TRACKING_STATUSES["AWAITING_APPROVAL"]
                        run["tracking_status"] = TRACKING_STATUSES["AWAITING_APPROVAL"]
                        run["current_step"] = "Autofilled & verified — awaiting applicant approval to submit"
                        run["proof_url"] = _capture_proof(page, run_id)
                        context.close()
                        return save_agent_run(run)

                    # Approved / consented on supported platform with 0 missing required fields: submit & verify!
                    submit_btn.click()
                    page.wait_for_timeout(3200)

                    confirm = handler.check_confirmation_dom(page)
                    run["proof_url"] = _capture_proof(page, run_id)
                    if confirm:
                        run["status"] = TRACKING_STATUSES["SUBMITTED"]
                        run["tracking_status"] = TRACKING_STATUSES["SUBMITTED"]
                        run["confirmation"] = confirm
                        run["current_step"] = "Submission verified"
                    else:
                        run["status"] = TRACKING_STATUSES["SUBMISSION_FAILED"]
                        run["tracking_status"] = TRACKING_STATUSES["SUBMISSION_FAILED"]
                        run["current_step"] = "Confirmation not detected"
                        run["error_reason"] = "Submit action triggered, but no confirmation message or reference was verified on the portal."
                    context.close()
                    return save_agent_run(run)

                if next_btn and next_btn.is_visible():
                    next_btn.click()
                    page.wait_for_timeout(2000)
                else:
                    run["status"] = TRACKING_STATUSES["MANUAL_ACTION_REQUIRED"]
                    run["tracking_status"] = TRACKING_STATUSES["MANUAL_ACTION_REQUIRED"]
                    run["error_reason"] = f"Autofilled available fields on {platform}; complete final step manually via original posting."
                    run["proof_url"] = _capture_proof(page, run_id)
                    context.close()
                    return save_agent_run(run)

            run["status"] = TRACKING_STATUSES["MANUAL_ACTION_REQUIRED"]
            run["tracking_status"] = TRACKING_STATUSES["MANUAL_ACTION_REQUIRED"]
            run["error_reason"] = "Reached multi-step wizard limit; please complete final submission manually."
            run["proof_url"] = _capture_proof(page, run_id)
            context.close()
            return save_agent_run(run)

    except Exception as e:
        run["status"] = TRACKING_STATUSES["SUBMISSION_FAILED"]
        run["tracking_status"] = TRACKING_STATUSES["SUBMISSION_FAILED"]
        run["error_reason"] = str(e)
        return save_agent_run(run)
