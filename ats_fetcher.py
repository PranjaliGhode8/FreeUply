"""
Live ATS Fetcher, Normalizer & SQLite Cache for FreeUply.
Pulls exact, real-time job postings from Greenhouse, Lever, Ashby, Workday,
and Schema.org JobPosting JSON-LD endpoints.
"""

import concurrent.futures
import datetime
import html
import json
import os
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
import ats_engine
import career_matcher
import job_verifier

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "jobs.db")

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

# Curated active official company career portals (Workday, Greenhouse, Lever, Ashby, SmartRecruiters, Breezy HR)
DEFAULT_ATS_SOURCES = {
    "greenhouse": [
        ("postman", "Postman"),
        ("browserstack", "BrowserStack"),
        ("razorpay", "Razorpay"),
        ("zscaler", "Zscaler"),
        ("mongodb", "MongoDB"),
        ("elastic", "Elastic"),
        ("okta", "Okta"),
        ("rubrik", "Rubrik"),
        ("twilio", "Twilio"),
        ("grafanalabs", "Grafana Labs"),
        ("cockroachlabs", "Cockroach Labs"),
        ("gitlab", "GitLab"),
        ("databricks", "Databricks"),
        ("canonical", "Canonical"),
        ("groww", "Groww"),
        ("stripe", "Stripe"),
        ("figma", "Figma"),
        ("discord", "Discord"),
        ("cloudflare", "Cloudflare"),
        ("coinbase", "Coinbase"),
        ("anthropic", "Anthropic"),
        ("airtable", "Airtable"),
        ("intercom", "Intercom"),
        ("datadog", "Datadog"),
        ("pagerduty", "PagerDuty"),
        ("hubspot", "HubSpot"),
        ("launchdarkly", "LaunchDarkly"),
        ("braze", "Braze"),
        ("algolia", "Algolia"),
        ("contentful", "Contentful"),
        ("confluent", "Confluent"),
        ("fastly", "Fastly"),
        ("sentry", "Sentry"),
    ],
    "lever": [
        ("meesho", "Meesho"),
        ("cred", "CRED"),
        ("paytm", "Paytm"),
        ("palantir", "Palantir"),
    ],
    "ashby": [
        ("linear", "Linear"),
        ("notion", "Notion"),
        ("perplexity", "Perplexity"),
        ("retool", "Retool"),
        ("vercel", "Vercel"),
        ("openai", "OpenAI"),
        ("ramp", "Ramp"),
        ("cohere", "Cohere"),
        ("elevenlabs", "ElevenLabs"),
        ("harvey", "Harvey"),
        ("replit", "Replit"),
    ],
    "workday": [
        ("citi", "wd5", "2", "Citi"),
        ("salesforce", "wd12", "External_Career_Site", "Salesforce"),
    ],
    "smartrecruiters": [
        ("BoschGroup", "Bosch"),
        ("NielsenIQ", "NielsenIQ"),
        ("WesternDigital", "Western Digital"),
    ],
    "breezy": [
        ("breezy", "Breezy HR"),
    ],
}

KNOWN_SKILLS = [
    "javascript", "typescript", "react", "next.js", "vue.js", "angular", "html", "css",
    "tailwind css", "redux", "graphql", "node.js", "java", "spring boot", "golang",
    "python", "sql", "postgresql", "mongodb", "aws", "kubernetes", "docker", "linux", "rancher",
    "grafana", "opsgenie", "bash", "incident management", "rca", "sla",
    "langchain", "rag", "faiss", "openai", "generative ai", "llm", "vector",
    "figma", "ui/ux", "prototyping", "wireframing", "ci/cd", "jenkins",
    "git", "jira", "servicenow", "rest api", "pandas", "machine learning",
    "terraform", "ansible", "prometheus", "datadog", "troubleshooting", "cypress", "playwright",
]


def _http_json(url, method="GET", payload=None, timeout=8):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def _http_text(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def _strip_html(raw_html):
    if not raw_html:
        return ""
    text = html.unescape(raw_html)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _html_to_structured_text(raw_html):
    """Convert HTML into readable plain text preserving paragraphs and bullet points."""
    if not raw_html:
        return ""
    text = html.unescape(html.unescape(raw_html))
    text = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", text, flags=re.I | re.S)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</(?:p|div|section|article|h[1-6]|tr)>", "\n\n", text, flags=re.I)
    text = re.sub(r"<li[^>]*>", "\n• ", text, flags=re.I)
    text = re.sub(r"</li>", "", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    lines = []
    for line in text.splitlines():
        cleaned = re.sub(r"[ \t\r\f\v]+", " ", line).strip()
        if cleaned:
            lines.append(cleaned)
        elif lines and lines[-1] != "":
            lines.append("")
    return "\n".join(lines).strip()


def _truncate_words(text, limit=260):
    """Truncate cleanly at a word boundary without cutting words in half."""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) <= limit:
        return clean
    cut = clean[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (cut or clean[:limit]).strip() + "..."


def _extract_experience(text):
    if not text:
        return "Not specified"
    m = re.search(r"(\d+\s*[-–to]+\s*\d+\s*\+?\s*(?:years?|yrs?))", text, re.I)
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()
    m2 = re.search(r"(\d+\+\s*(?:years?|yrs?))", text, re.I)
    if m2:
        return re.sub(r"\s+", " ", m2.group(1)).strip()
    if re.search(r"\b(intern|internship|fresher|entry[- ]level|0-1)\b", text, re.I):
        return "0–1 years (Fresher/Intern)"
    return "Not specified"


def _extract_skills(text):
    low = (text or "").lower()
    found = []
    for s in KNOWN_SKILLS:
        if re.search(r"(?<![a-z0-9])" + re.escape(s) + r"(?![a-z0-9])", low):
            found.append(s.upper() if len(s) <= 4 else s.title())
    return found[:8]


def _classify_role(title, jd_text):
    title_low = (title or "").lower()
    blob = f"{title_low} {(jd_text or '')[:600].lower()}"
    if any(k in title_low for k in ["ui/ux", "ui ux", "product designer", "ux designer", "ux researcher"]):
        return "UI/UX & Product Design", "uiux"
    if any(k in title_low for k in ["generative ai", "genai", "llm", "ai engineer", "ml engineer", "machine learning", "ai/ml", "forward deployed"]):
        return "Generative AI & LLMs", "genai"
    if any(k in title_low for k in ["customer success", "solutions engineer", "implementation", "developer advocate"]):
        return "Solutions & Customer Engineering", "support"
    if any(k in title_low for k in ["support", "incident", "application support", "production support", "technical support", "cloud support", "technical operations", "application operations"]):
        return "Support & Technical Operations", "support"
    if any(k in title_low for k in ["sre", "site reliability", "devops", "infrastructure", "platform engineer", "cloud engineer", "release engineer"]):
        return "DevOps & Infrastructure", "support"
    if any(k in title_low for k in ["ui developer", "ui engineer", "frontend", "front-end", "react", "angular", "vue", "web developer", "design systems engineer"]):
        return "Frontend & UI Engineering", "uiux"
    if any(k in title_low for k in ["qa", "sdet", "test automation", "quality engineer"]):
        return "QA & Reliability", "support"
    if any(k in title_low for k in ["data analyst", "analytics", "business analyst"]):
        return "Data & Analytics", "support"
    if any(k in title_low for k in ["full stack", "full-stack", "fullstack", "backend", "api", "integration engineer", "software engineer", "software developer", "python", "java", "golang", "node"]):
        return "Software & API Engineering", "support"
    if re.search(r"\b(figma|wireframe|prototyping|user research)\b", blob):
        return "UI/UX & Product Design", "uiux"
    if re.search(r"\b(langchain|rag|faiss|generative ai|llm)\b", blob):
        return "Generative AI & LLMs", "genai"
    if re.search(r"\b(production support|application support|incident management|servicenow|opsgenie)\b", blob):
        return "Support & Technical Operations", "support"
    return "Engineering & Tech", "support"


def _parse_iso_dt(iso_str):
    if not iso_str:
        return None
    try:
        cleaned = iso_str.replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except Exception:
        return None


def _format_age(dt_utc):
    """Format verified UTC posting timestamp; never fabricate dates when absent."""
    if not dt_utc:
        return None, ""
    now = datetime.datetime.now(datetime.timezone.utc)
    diff = now - dt_utc
    hours = max(0, int(diff.total_seconds() // 3600))
    if hours < 1:
        mins = max(1, int(diff.total_seconds() // 60))
        return 0, f"{mins}m ago"
    if hours < 24:
        return hours, f"{hours}h ago"
    days = hours // 24
    return hours, f"{days}d ago"


def _finalize_verified_job_fields(job, company_name, portal_type, original_url, apply_url=""):
    """Ensure every discovered job carries the 7 mandatory verified fields with zero fabrication."""
    orig = (original_url or apply_url or "").strip()
    app = (apply_url or original_url or "").strip()
    job["title"] = (job.get("title") or "").strip()
    job["company"] = (job.get("company") or company_name or "").strip()
    job["location"] = (job.get("location") or "Not specified").strip()
    job["source"] = portal_type
    job["source_platform"] = f"{job['company']} Official Career Page ({portal_type})" if job["company"] else portal_type
    job["original_job_url"] = orig
    job["application_url"] = app
    job["direct_apply_url"] = app
    job["date_posted"] = (job.get("date_posted") or "").strip()
    return job


def fetch_greenhouse(board_slug, company_name):
    url = f"https://boards-api.greenhouse.io/v1/boards/{board_slug}/jobs?content=true"
    jobs = []
    try:
        data = _http_json(url)
        for item in data.get("jobs", []):
            title = (item.get("title") or "").strip()
            abs_url = (item.get("absolute_url") or "").strip()
            if not title or not abs_url:
                continue
            loc = (item.get("location") or {}).get("name") or "Not specified"
            updated_at = item.get("first_published") or item.get("updated_at")
            dt_utc = _parse_iso_dt(updated_at)
            hours_ago, date_posted = _format_age(dt_utc)
            jd_structured = _html_to_structured_text(item.get("content", ""))
            jd_plain = _strip_html(item.get("content", ""))
            category, target_resume = _classify_role(title, jd_plain)
            work_mode = "Full-time · Remote" if "remote" in loc.lower() else "Full-time"
            jobs.append(_finalize_verified_job_fields({
                "id": f"gh_{board_slug}_{item.get('id')}",
                "title": title,
                "company": company_name,
                "location": loc,
                "source": "Greenhouse",
                "employment_type": "Full-time",
                "work_mode": work_mode,
                "recommended_exp": _extract_experience(jd_plain),
                "salary": "",
                "applicants": None,
                "hours_ago": hours_ago,
                "date_posted": date_posted,
                "posted_at_iso": dt_utc.isoformat() if dt_utc else "",
                "portal_type": "Greenhouse",
                "skills": _extract_skills(f"{title} {jd_plain}"),
                "category": category,
                "target_resume": target_resume,
                "jd_snippet": _truncate_words(jd_plain, 260),
                "jd_full": (jd_structured or jd_plain)[:5000],
            }, company_name, "Greenhouse", abs_url, abs_url))
    except Exception:
        pass
    return jobs


def fetch_lever(company_slug, company_name):
    url = f"https://api.lever.co/v0/postings/{company_slug}?mode=json"
    jobs = []
    try:
        data = _http_json(url)
        if not isinstance(data, list):
            return jobs
        for item in data:
            title = (item.get("text") or "").strip()
            hosted_url = (item.get("hostedUrl") or "").strip()
            apply_url = (item.get("applyUrl") or hosted_url).strip()
            if not title or not (hosted_url or apply_url):
                continue
            cats = item.get("categories") or {}
            loc = cats.get("location") or "Not specified"
            commitment = cats.get("commitment") or "Full-time"
            created_ms = item.get("createdAt")
            dt_utc = None
            if isinstance(created_ms, (int, float)) and created_ms > 0:
                dt_utc = datetime.datetime.fromtimestamp(created_ms / 1000.0, tz=datetime.timezone.utc)
            hours_ago, date_posted = _format_age(dt_utc)
            jd_structured = _html_to_structured_text(item.get("description", "")) or (item.get("descriptionPlain") or "").strip()
            jd_plain = item.get("descriptionPlain") or _strip_html(item.get("description", ""))
            category, target_resume = _classify_role(title, jd_plain)
            work_mode = f"{commitment} · Remote" if "remote" in loc.lower() else commitment
            jobs.append(_finalize_verified_job_fields({
                "id": f"lv_{company_slug}_{item.get('id')}",
                "title": title,
                "company": company_name,
                "location": loc,
                "source": "Lever",
                "employment_type": commitment,
                "work_mode": work_mode,
                "recommended_exp": _extract_experience(jd_plain),
                "salary": "",
                "applicants": None,
                "hours_ago": hours_ago,
                "date_posted": date_posted,
                "posted_at_iso": dt_utc.isoformat() if dt_utc else "",
                "portal_type": "Lever",
                "skills": _extract_skills(f"{title} {jd_plain}"),
                "category": category,
                "target_resume": target_resume,
                "jd_snippet": _truncate_words(jd_plain, 260),
                "jd_full": (jd_structured or jd_plain)[:5000],
            }, company_name, "Lever", hosted_url or apply_url, hosted_url or apply_url))
    except Exception:
        pass
    return jobs


def fetch_ashby(company_slug, company_name):
    url = f"https://api.ashbyhq.com/posting-api/job-board/{company_slug}"
    jobs = []
    try:
        data = _http_json(url)
        for item in data.get("jobs", []):
            title = (item.get("title") or "").strip()
            job_url = (item.get("jobUrl") or "").strip()
            apply_url = (item.get("applyUrl") or job_url).strip()
            if not title or not (job_url or apply_url):
                continue
            loc = item.get("location") or "Not specified"
            emp_type = (item.get("employmentType") or "FullTime").replace("FullTime", "Full-time")
            is_remote = item.get("isRemote")
            work_mode = f"{emp_type} · Remote" if is_remote else emp_type
            dt_utc = _parse_iso_dt(item.get("publishedDate"))
            hours_ago, date_posted = _format_age(dt_utc)
            jd_structured = _html_to_structured_text(item.get("descriptionHtml", "")) or (item.get("descriptionPlain") or "").strip()
            jd_plain = item.get("descriptionPlain") or _strip_html(item.get("descriptionHtml", ""))
            comp = (item.get("compensation") or {}).get("compensationTierSummary", "")
            category, target_resume = _classify_role(title, jd_plain)
            jobs.append(_finalize_verified_job_fields({
                "id": f"ash_{company_slug}_{item.get('id')}",
                "title": title,
                "company": company_name,
                "location": loc,
                "source": "Ashby",
                "employment_type": emp_type,
                "work_mode": work_mode,
                "recommended_exp": _extract_experience(jd_plain),
                "salary": comp,
                "applicants": None,
                "hours_ago": hours_ago,
                "date_posted": date_posted,
                "posted_at_iso": dt_utc.isoformat() if dt_utc else "",
                "portal_type": "Ashby",
                "skills": _extract_skills(f"{title} {jd_plain}"),
                "category": category,
                "target_resume": target_resume,
                "jd_snippet": _truncate_words(jd_plain, 260),
                "jd_full": (jd_structured or jd_plain)[:5000],
            }, company_name, "Ashby", job_url or apply_url, job_url or apply_url))
    except Exception:
        pass
    return jobs


def fetch_smartrecruiters(company_slug, company_name, limit=40):
    url = f"https://api.smartrecruiters.com/v1/companies/{company_slug}/postings?limit={limit}"
    jobs = []
    try:
        data = _http_json(url)
        for item in data.get("content", []):
            title = (item.get("name") or "").strip()
            post_id = item.get("id")
            if not title or not post_id:
                continue
            loc_obj = item.get("location") or {}
            city = loc_obj.get("city") or ""
            country = loc_obj.get("country") or ""
            loc = ", ".join([p for p in (city, country) if p]) or ("Remote" if loc_obj.get("remote") else "Not specified")
            dt_utc = _parse_iso_dt(item.get("releasedDate"))
            hours_ago, date_posted = _format_age(dt_utc)
            emp_type = ((item.get("typeOfEmployment") or {}).get("label")) or "Full-time"
            work_mode = f"{emp_type} · Remote" if loc_obj.get("remote") else emp_type
            posting_url = f"https://jobs.smartrecruiters.com/{company_slug}/{post_id}"
            dept = ((item.get("department") or {}).get("label")) or ""
            snippet = f"{title} at {company_name} ({loc}). Department: {dept or 'Engineering & Operations'}."
            category, target_resume = _classify_role(title, snippet)
            jobs.append(_finalize_verified_job_fields({
                "id": f"sr_{company_slug}_{post_id}",
                "title": title,
                "company": company_name,
                "location": loc,
                "source": "SmartRecruiters",
                "employment_type": emp_type,
                "work_mode": work_mode,
                "recommended_exp": _extract_experience(title),
                "salary": "",
                "applicants": None,
                "hours_ago": hours_ago,
                "date_posted": date_posted,
                "posted_at_iso": dt_utc.isoformat() if dt_utc else "",
                "portal_type": "SmartRecruiters",
                "skills": _extract_skills(f"{title} {dept}"),
                "category": category,
                "target_resume": target_resume,
                "jd_snippet": _truncate_words(snippet, 260),
                "jd_full": snippet,
            }, company_name, "SmartRecruiters", posting_url, posting_url))
    except Exception:
        pass
    return jobs


def fetch_breezy(company_slug, company_name):
    url = f"https://{company_slug}.breezy.hr/json"
    jobs = []
    try:
        data = _http_json(url)
        if not isinstance(data, list):
            return jobs
        for item in data:
            title = (item.get("name") or "").strip()
            apply_url = (item.get("url") or "").strip()
            if not title or not apply_url:
                continue
            loc_obj = item.get("location") or {}
            loc = loc_obj.get("name") or ("Remote" if loc_obj.get("is_remote") else "Not specified")
            emp_type = ((item.get("type") or {}).get("name")) or "Full-time"
            work_mode = f"{emp_type} · Remote" if loc_obj.get("is_remote") else emp_type
            dt_utc = _parse_iso_dt(item.get("published_date"))
            hours_ago, date_posted = _format_age(dt_utc)
            actual_company = (item.get("company") or {}).get("name") or company_name
            category, target_resume = _classify_role(title, "")
            jobs.append(_finalize_verified_job_fields({
                "id": f"breezy_{company_slug}_{item.get('id')}",
                "title": title,
                "company": actual_company,
                "location": loc,
                "source": "Breezy HR",
                "employment_type": emp_type,
                "work_mode": work_mode,
                "recommended_exp": "See job posting",
                "salary": item.get("salary") or "",
                "applicants": None,
                "hours_ago": hours_ago,
                "date_posted": date_posted,
                "posted_at_iso": dt_utc.isoformat() if dt_utc else "",
                "portal_type": "Breezy HR",
                "skills": _extract_skills(title),
                "category": category,
                "target_resume": target_resume,
                "jd_snippet": f"{title} at {actual_company} ({loc}).",
                "jd_full": "",
            }, actual_company, "Breezy HR", apply_url, apply_url))
    except Exception:
        pass
    return jobs


def _parse_workday_posted_on(raw_posted):
    """Parse genuine Workday relative 'postedOn' labels without fabricating missing dates."""
    txt = (raw_posted or "").strip()
    if not txt:
        return None, ""
    low = txt.lower()
    if "today" in low:
        return 6, txt
    if "yesterday" in low:
        return 24, txt
    m = re.search(r"(\d+)\+?\s*day", low)
    if m:
        return int(m.group(1)) * 24, txt
    return None, txt


def fetch_workday(tenant, wd_cluster, site, company_name, limit=25):
    api_url = f"https://{tenant}.{wd_cluster}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
    base_web = f"https://{tenant}.{wd_cluster}.myworkdayjobs.com/en-US/{site}"
    jobs = []
    try:
        data = _http_json(api_url, method="POST", payload={"appliedFacets": {}, "limit": limit, "offset": 0, "searchText": ""})
        for item in data.get("jobPostings", []):
            title = (item.get("title") or "").strip()
            ext_path = (item.get("externalPath") or "").strip()
            if not title or not ext_path:
                continue
            loc = item.get("locationsText") or "Not specified"
            hours_ago, posted_on = _parse_workday_posted_on(item.get("postedOn"))
            full_url = f"{base_web}{ext_path}"
            category, target_resume = _classify_role(title, "")
            jobs.append(_finalize_verified_job_fields({
                "id": f"wd_{tenant}_{abs(hash(ext_path or title)) % 10000000}",
                "title": title,
                "company": company_name,
                "location": loc,
                "source": "Workday",
                "employment_type": "Full-time",
                "work_mode": "Full-time",
                "recommended_exp": "See job posting",
                "salary": "",
                "applicants": None,
                "hours_ago": hours_ago,
                "date_posted": posted_on,
                "posted_at_iso": "",
                "portal_type": "Workday",
                "skills": _extract_skills(title),
                "category": category,
                "target_resume": target_resume,
                "jd_snippet": " · ".join(item.get("bulletFields", [])),
            }, company_name, "Workday", full_url, full_url))
    except Exception:
        pass
    return jobs


def fetch_jsonld_job(url):
    """Extract exact Schema.org JobPosting JSON-LD from any official company career or trusted job URL."""
    if job_verifier.is_untrusted_aggregator_url(url)[0]:
        return None
    try:
        page_html = _http_text(url)
        scripts = re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page_html, re.S | re.I)
        for raw in scripts:
            try:
                data = json.loads(raw.strip())
            except Exception:
                continue
            candidates = data if isinstance(data, list) else [data]
            for obj in candidates:
                if isinstance(obj, dict) and obj.get("@type") == "JobPosting":
                    title = (obj.get("title") or "").strip()
                    org = ((obj.get("hiringOrganization") or {}).get("name") or "").strip()
                    if not title or not org:
                        continue
                    loc_obj = obj.get("jobLocation")
                    loc = "Not specified"
                    if isinstance(loc_obj, dict):
                        addr = loc_obj.get("address") or {}
                        loc = addr.get("addressLocality") or addr.get("addressRegion") or addr.get("addressCountry") or loc
                    elif isinstance(loc_obj, list) and loc_obj:
                        addr = (loc_obj[0] or {}).get("address") or {}
                        loc = addr.get("addressLocality") or addr.get("addressRegion") or loc
                    dt_utc = _parse_iso_dt(obj.get("datePosted"))
                    hours_ago, date_posted = _format_age(dt_utc)
                    jd_structured = _html_to_structured_text(obj.get("description", ""))
                    jd_plain = _strip_html(obj.get("description", ""))
                    category, target_resume = _classify_role(title, jd_plain)
                    portal = job_verifier.detect_portal_from_url(url)
                    return _finalize_verified_job_fields({
                        "id": f"jsonld_{abs(hash(url)) % 10000000}",
                        "title": title,
                        "company": org,
                        "location": loc,
                        "source": portal,
                        "employment_type": str(obj.get("employmentType") or "Full-time"),
                        "work_mode": str(obj.get("employmentType") or "Full-time"),
                        "recommended_exp": _extract_experience(jd_plain),
                        "salary": "",
                        "applicants": None,
                        "hours_ago": hours_ago,
                        "date_posted": date_posted,
                        "posted_at_iso": dt_utc.isoformat() if dt_utc else "",
                        "portal_type": portal,
                        "skills": _extract_skills(f"{title} {jd_plain}"),
                        "category": category,
                        "target_resume": target_resume,
                        "jd_snippet": _truncate_words(jd_plain, 260),
                        "jd_full": (jd_structured or jd_plain)[:5000],
                    }, org, portal, url, url)
    except Exception:
        pass
    return None


def _connect_db():
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=15000;")
    except Exception:
        pass
    return conn


_LAST_DISCOVERY_META = {"duration_ms": 0, "sources": {}}


SOURCE_TRANSPARENCY_CATALOG = {
    "active_first_party_sources": [
        {
            "platform": "Workday Career Portals",
            "mode": "Authorized Public Employer Career Feed",
            "examples": "Salesforce, Citi",
            "autofill_support": "Multi-step Autofill + Review/Submit",
        },
        {
            "platform": "Greenhouse Official Career Pages",
            "mode": "Official Public Boards API",
            "examples": "Postman, Razorpay, BrowserStack, Zscaler, MongoDB, Elastic, Okta, Rubrik, Twilio, Grafana Labs, Databricks, Stripe, Cloudflare",
            "autofill_support": "Smart Autofill + Review/Auto-Submit",
        },
        {
            "platform": "Lever Official Career Pages",
            "mode": "Official Public Postings API",
            "examples": "Meesho, CRED, Paytm, Palantir",
            "autofill_support": "Smart Autofill + Review/Auto-Submit",
        },
        {
            "platform": "Ashby Official Career Pages",
            "mode": "Official Public Posting API",
            "examples": "Linear, Notion, Perplexity, Vercel, OpenAI, Retool, Cohere",
            "autofill_support": "Smart Autofill + Review/Auto-Submit",
        },
        {
            "platform": "SmartRecruiters & Breezy HR Career Pages",
            "mode": "Official Public Postings Feed",
            "examples": "Bosch, NielsenIQ, Western Digital, Breezy HR",
            "autofill_support": "Smart Autofill + Assisted/Manual Submit",
        },
    ],
    "restricted_external_platforms": [
        {
            "platform": "LinkedIn Jobs",
            "status": "No public unauthenticated job-search API",
            "supported_alternative": "Paste any individual LinkedIn job posting URL below to verify & score, or use the FreeUply Chrome Extension on the open posting.",
        },
        {
            "platform": "Naukri, Indeed & Hirist",
            "status": "Protected by login/anti-bot controls; not scraped",
            "supported_alternative": "Paste an individual job posting URL to import & evaluate compatibility, then complete final login/OTP step manually.",
        },
        {
            "platform": "SimplyHired & Dice",
            "status": "No free public job-search REST API or RSS feed",
            "supported_alternative": "Paste an individual SimplyHired or Dice job posting URL to verify & import, or launch filtered 24h portal searches directly.",
        },
        {
            "platform": "Google Jobs",
            "status": "Meta-index (Schema.org JobPosting) without free public REST feed",
            "supported_alternative": "Paste the underlying employer career page URL (Schema.org JobPosting JSON-LD supported directly).",
        },
    ],
    "excluded_sources_policy": (
        "Unknown third-party aggregators, scraped content farms, and unverified job boards "
        "(e.g., Remotive, Arbeitnow, Jobicy, Himalayas, Jooble, Talent.com, Careerjet) are strictly excluded."
    ),
}


def get_source_telemetry():
    """Return real-time job counts by source, source transparency metadata, and latest fetch latency metrics."""
    _ensure_cache_table()
    conn = _connect_db()
    cur = conn.cursor()
    cur.execute("SELECT data FROM live_jobs")
    rows = cur.fetchall()
    conn.close()
    by_source = {}
    for (raw,) in rows:
        try:
            job = json.loads(raw)
            if job_verifier.is_untrusted_aggregator_url(job.get("direct_apply_url") or "")[0]:
                continue
            src = job.get("source") or "Official Career Page"
            by_source[src] = by_source.get(src, 0) + 1
        except Exception:
            continue
    return {
        "total_indexed_jobs": sum(by_source.values()),
        "jobs_by_source": by_source,
        "last_refresh_duration_ms": _LAST_DISCOVERY_META.get("duration_ms", 0),
        "source_run_stats": _LAST_DISCOVERY_META.get("sources", {}),
        "source_transparency": SOURCE_TRANSPARENCY_CATALOG,
    }


def _ensure_cache_table():
    conn = _connect_db()
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS live_jobs (
            id TEXT PRIMARY KEY,
            data TEXT NOT NULL,
            fetched_at INTEGER NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()


def fetch_all_live_jobs(force_refresh=False, ttl_seconds=900):
    """Fetch and deduplicate live jobs from all configured ATS boards with SQLite TTL cache."""
    _ensure_cache_table()
    now_ts = int(datetime.datetime.now(datetime.timezone.utc).timestamp())

    if not force_refresh:
        conn = _connect_db()
        cur = conn.cursor()
        cur.execute("SELECT data, fetched_at FROM live_jobs")
        rows = cur.fetchall()
        conn.close()
        if rows and (now_ts - rows[0][1]) < ttl_seconds:
            return [json.loads(r[0]) for r in rows]

    tasks = []
    source_stats = {}
    t_start = datetime.datetime.now(datetime.timezone.utc)
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
        def _run_labeled(label, fn, *args):
            s0 = datetime.datetime.now(datetime.timezone.utc)
            try:
                res = fn(*args)
                ms = round((datetime.datetime.now(datetime.timezone.utc) - s0).total_seconds() * 1000)
                return label, res, ms, None
            except Exception as exc:
                ms = round((datetime.datetime.now(datetime.timezone.utc) - s0).total_seconds() * 1000)
                return label, [], ms, str(exc)[:100]

        for slug, name in DEFAULT_ATS_SOURCES["greenhouse"]:
            tasks.append(pool.submit(_run_labeled, "Greenhouse", fetch_greenhouse, slug, name))
        for slug, name in DEFAULT_ATS_SOURCES["lever"]:
            tasks.append(pool.submit(_run_labeled, "Lever", fetch_lever, slug, name))
        for slug, name in DEFAULT_ATS_SOURCES["ashby"]:
            tasks.append(pool.submit(_run_labeled, "Ashby", fetch_ashby, slug, name))
        for tenant, wd, site, name in DEFAULT_ATS_SOURCES["workday"]:
            tasks.append(pool.submit(_run_labeled, "Workday", fetch_workday, tenant, wd, site, name))
        for slug, name in DEFAULT_ATS_SOURCES.get("smartrecruiters", []):
            tasks.append(pool.submit(_run_labeled, "SmartRecruiters", fetch_smartrecruiters, slug, name))
        for slug, name in DEFAULT_ATS_SOURCES.get("breezy", []):
            tasks.append(pool.submit(_run_labeled, "Breezy HR", fetch_breezy, slug, name))

        all_jobs = []
        for fut in concurrent.futures.as_completed(tasks):
            try:
                lbl, res, ms, err = fut.result()
                all_jobs.extend(res)
                st = source_stats.setdefault(lbl, {"jobs": 0, "boards_ok": 0, "boards_err": 0, "max_ms": 0})
                st["jobs"] += len(res)
                if err:
                    st["boards_err"] += 1
                else:
                    st["boards_ok"] += 1
                st["max_ms"] = max(st["max_ms"], ms)
            except Exception:
                pass
    _LAST_DISCOVERY_META["duration_ms"] = round((datetime.datetime.now(datetime.timezone.utc) - t_start).total_seconds() * 1000)
    _LAST_DISCOVERY_META["sources"] = source_stats

    # Deduplicate by normalized (source, company, title, location) so each platform keeps its own card
    dedup = {}
    for job in all_jobs:
        key = (
            job.get("source", "").lower().strip(),
            job.get("company", "").lower().strip(),
            job.get("title", "").lower().strip(),
            job.get("location", "").lower().strip(),
        )
        if key not in dedup:
            dedup[key] = job

    unique_jobs = list(dedup.values())

    if unique_jobs:
        conn = _connect_db()
        cur = conn.cursor()
        cur.execute("DELETE FROM live_jobs")
        for job in unique_jobs:
            cur.execute(
                "INSERT OR REPLACE INTO live_jobs (id, data, fetched_at) VALUES (?, ?, ?)",
                (job["id"], json.dumps(job), now_ts),
            )
        conn.commit()
        conn.close()

    return unique_jobs


RESPONSIBILITY_TERMS = [
    "incident management", "troubleshooting", "root cause", "rca", "monitoring",
    "automation", "scripting", "deployment", "ci/cd", "debugging", "log analysis",
    "api", "database", "sql", "kubernetes", "cloud", "sla", "rag", "llm",
    "prototyping", "wireframing", "user research", "design", "testing", "support",
]

QUALIFICATION_TERMS = [
    "b.tech", "b.e", "bachelor", "master", "m.tech", "mca", "bca", "b.sc", "m.sc",
    "mba", "degree", "computer science", "information technology", "engineering",
    "certified", "certification", "diploma", "graduate",
]


def parse_resume_profile(resume_text):
    """Delegate to the comprehensive 6-criteria resume parser."""
    return ats_engine.parse_resume_comprehensive(resume_text)


def compute_job_ats_score(resume_profile, job):
    """Delegate to the configurable 6-criteria semantic ATS evaluator."""
    return ats_engine.evaluate_ats_compatibility(resume_profile, job)


def _collapse_duplicate_jobs(jobs):
    """Collapse multi-location regional clones sharing (source, company, normalized title) while preserving cross-platform listings."""
    grouped = {}
    order = []
    for job in jobs:
        key = (
            (job.get("source") or job.get("portal_type") or "").strip().lower(),
            (job.get("company") or "").strip().lower(),
            re.sub(r"\s+", " ", (job.get("title") or "").strip().lower()),
        )
        loc = (job.get("location") or "").strip()
        if key not in grouped:
            entry = dict(job)
            entry["_locs"] = [loc] if loc else []
            grouped[key] = entry
            order.append(entry)
        else:
            existing = grouped[key]
            if loc and loc not in existing["_locs"]:
                existing["_locs"].append(loc)
                # Prefer India/Remote location label if primary was US/Europe-only
                if any(k in loc.lower() for k in ("india", "pune", "bengaluru", "bangalore", "remote")) and not any(k in (existing.get("location") or "").lower() for k in ("india", "pune", "bengaluru", "bangalore", "remote")):
                    existing["location"] = loc
                    if job.get("direct_apply_url"):
                        existing["direct_apply_url"] = job["direct_apply_url"]

    out = []
    for item in order:
        locs = item.pop("_locs", [])
        if len(locs) > 1:
            item["alternate_locations"] = [l for l in locs if l != item.get("location")][:5]
            item["jd_snippet"] = _truncate_words(item.get("jd_snippet") or item.get("pitch") or "", 260)
        elif item.get("jd_snippet"):
            item["jd_snippet"] = _truncate_words(item["jd_snippet"], 260)
        out.append(item)
    return out


def _is_under_10_applicants(job):
    """Allow jobs with verified <10 applicants or undisclosed (None) ATS counts; exclude >=10."""
    cnt = job.get("applicants")
    if cnt is None or cnt == "":
        return True
    try:
        return int(cnt) < 10
    except (TypeError, ValueError):
        return True


def match_live_jobs_to_resume(resume_text, extracted_skills, limit=120, verify_live=True, return_meta=False, profile=None, discovery=None, confirmed_profile=None, location_filter=None):
    """Discover transferable roles and match, explain, and live-verify real ATS jobs."""
    all_valid = [
        _finalize_verified_job_fields(
            dict(j),
            j.get("company", ""),
            j.get("source") or j.get("portal_type") or "Official Career Page",
            j.get("original_job_url") or j.get("direct_apply_url", ""),
            j.get("application_url") or j.get("direct_apply_url", ""),
        )
        for j in fetch_all_live_jobs()
        if (j.get("direct_apply_url") or "").strip()
        and not job_verifier.is_search_or_listing_url(j.get("direct_apply_url", ""))[0]
        and _is_under_10_applicants(j)
    ]
    # Strict 24-hour filter: only include jobs uploaded within the last 24 hours
    jobs = [j for j in all_valid if (j.get("hours_ago") is not None and j.get("hours_ago") <= 24)]
    jobs.sort(key=lambda j: j.get("hours_ago"))

    if discovery is None:
        discovery = career_matcher.discover_related_roles(
            resume_text, profile=profile, use_ai=bool(profile), confirmed_profile=confirmed_profile
        )

    scored = career_matcher.score_and_explain_jobs(
        resume_text,
        jobs,
        profile=profile,
        discovery=discovery,
        limit=max(limit * 2, 160),
        confirmed_profile=confirmed_profile,
        location_filter=location_filter,
    )
    ranked_candidates = _collapse_duplicate_jobs(scored["jobs"])[:max(limit, 80)]

    if not verify_live:
        out = ranked_candidates[:limit]
        if return_meta:
            return out, {"filtered_out_count": 0, "reasons": [], "discovery": discovery, "applied_location_filter": scored.get("applied_location_filter", "all")}
        return out

    ver = job_verifier.verify_jobs_batch(ranked_candidates, max_needed=min(limit, 80), max_workers=20, use_cache=True)
    ver["discovery"] = discovery
    ver["applied_location_filter"] = scored.get("applied_location_filter", "all")
    if return_meta:
        return ver["verified_jobs"], ver
    return ver["verified_jobs"]


def search_verified_live_jobs(query, location="", limit=24):
    """Search verified official career postings using job-title variations + relevant domain keywords."""
    raw_jobs = [
        j for j in fetch_all_live_jobs()
        if not job_verifier.is_untrusted_aggregator_url(j.get("direct_apply_url") or "")[0]
    ]
    jobs = [
        j for j in raw_jobs
        if (j.get("hours_ago") is not None and j.get("hours_ago") <= 24)
        and _is_under_10_applicants(j)
    ]
    q_low = (query or "").strip().lower()
    loc_low = (location or "").strip().lower()
    q_terms = [t for t in re.findall(r"[a-z0-9]{2,}", q_low)]

    generic_nouns = {"engineer", "developer", "specialist", "analyst", "associate", "manager", "senior", "junior", "lead", "staff", "intern"}
    domain_terms = [t for t in q_terms if t not in generic_nouns and len(t) >= 2]

    variation_pack = career_matcher.expand_job_title_variations(query)
    related_phrases = variation_pack["title_phrases"]
    family_keywords = variation_pack["keywords"]

    scored = []
    for job in jobs:
        url = (job.get("application_url") or job.get("direct_apply_url") or "").strip()
        is_bad, _ = job_verifier.is_search_or_listing_url(url)
        if is_bad:
            continue

        if loc_low and loc_low not in ("all", "global"):
            inferred_country = "India" if (loc_low in ("india", "pune", "bengaluru", "mumbai", "nagpur", "hyderabad", "chennai", "delhi ncr", "remote") or loc_low.endswith("_smart")) else ""
            geo_ok, _ = ats_engine.is_job_geo_eligible(job, loc_low, applicant_country=inferred_country)
            if not geo_ok:
                continue

        title_low = (job.get("title") or "").lower()
        company_low = (job.get("company") or "").lower()
        jd_low = f"{job.get('jd_snippet', '')} {' '.join(job.get('skills', []))}".lower()
        job_loc_low = (job.get("location") or "").lower()

        rel = 0
        matched_via = ""
        if q_low and q_low in title_low:
            rel += 18
            matched_via = job.get("title", "")
        if q_low and q_low in company_low:
            rel += 8
        for t in domain_terms or q_terms:
            weight = 1 if t in generic_nouns else 5
            if t in title_low:
                rel += weight
            elif t in jd_low:
                rel += max(1, weight - 3)

        # Job-title variation expansion match (e.g. 'Production support' -> 'Technical Support Engineer', 'Application Support Engineer', etc.)
        if related_phrases:
            for rp in related_phrases:
                if rp and rp in title_low:
                    rel += 12 if rp != q_low else 4
                    if not matched_via:
                        matched_via = f"Title variation ({rp.title()})"
                    break

        # Relevant keyword fallback when title uses broader employer naming (e.g. 'Member of Technical Staff - Support')
        if family_keywords:
            kw_hits = [kw for kw in family_keywords if kw in title_low or kw in jd_low]
            if len(kw_hits) >= 2 and any(kw in title_low for kw in family_keywords + domain_terms):
                rel += min(6, len(kw_hits) * 2)
                if not matched_via:
                    matched_via = f"Relevant keywords ({', '.join(kw_hits[:2])})"

        if (domain_terms or q_terms) and rel < 5:
            continue

        if loc_low and loc_low not in ("all", "india", "remote") and (loc_low.replace("_smart", "") in job_loc_low or "remote" in job_loc_low):
            rel += 2

        item = _finalize_verified_job_fields(
            dict(job),
            job.get("company", ""),
            job.get("source") or job.get("portal_type") or "Official Career Page",
            job.get("original_job_url") or url,
            url,
        )
        if matched_via and (not q_low or q_low not in title_low):
            item["matched_via_role"] = matched_via
            item["why_it_matches"] = f"Discovered via '{query}' role family expansion ({matched_via})."
        item["_rel"] = rel
        scored.append(item)

    scored.sort(key=lambda x: (-x["_rel"], x.get("hours_ago") if x.get("hours_ago") is not None else 999999))
    deduped = _collapse_duplicate_jobs(scored)[:max(limit * 3, 45)]
    ver = job_verifier.verify_jobs_batch(deduped, max_needed=limit, max_workers=10, use_cache=True)
    for j in ver["verified_jobs"]:
        j.pop("_rel", None)
    ver["query_expansion"] = {
        "query": variation_pack["query"],
        "family": variation_pack["family"],
        "expanded_variations": variation_pack["variations"],
    }
    ver["source_transparency"] = SOURCE_TRANSPARENCY_CATALOG
    return ver


def fetch_full_job_details(target_url):
    """Safely fetch and parse full structured job description details for a verified job URL."""
    url = (target_url or "").strip()
    if not url:
        return {"ok": False, "error": "Missing job URL"}
    blocked, reason = job_verifier.is_blocked_ssrf_url(url)
    if blocked:
        return {"ok": False, "error": reason or "Blocked URL"}
    if job_verifier.is_search_or_listing_url(url)[0]:
        return {"ok": False, "error": "Generic search URLs are not supported for job details"}

    # Try Schema.org JobPosting JSON-LD first if available
    try:
        jsonld_job = fetch_jsonld_job(url)
    except Exception:
        jsonld_job = None

    if jsonld_job and len(jsonld_job.get("jd_full", "") or "") > 180:
        return {
            "ok": True,
            "jd_full": jsonld_job.get("jd_full", ""),
            "employment_type": jsonld_job.get("employment_type", "") or jsonld_job.get("work_mode", ""),
            "date_posted": jsonld_job.get("date_posted", ""),
            "recommended_exp": jsonld_job.get("recommended_exp", ""),
            "skills": jsonld_job.get("skills", []),
        }

    # Fallback: fetch page HTML and extract main/article/body text
    try:
        raw_html = _http_text(url, timeout=8)
        main_match = re.search(r"<(?:main|article)[^>]*>(.*?)</(?:main|article)>", raw_html, flags=re.I | re.S)
        body_html = main_match.group(1) if main_match else raw_html
        body_html = re.sub(r"<(?:nav|header|footer|aside)[^>]*>.*?</(?:nav|header|footer|aside)>", " ", body_html, flags=re.I | re.S)
        structured = _html_to_structured_text(body_html)
        if not structured or len(structured) < 80:
            return {"ok": False, "error": "Could not extract detailed job description from posting"}
        return {
            "ok": True,
            "jd_full": structured[:6000],
            "recommended_exp": _extract_experience(structured),
            "skills": _extract_skills(structured),
        }
    except Exception as exc:
        return {"ok": False, "error": f"Unable to fetch job details: {str(exc)[:120]}"}


def import_verified_job_from_url(target_url):
    """
    Verify and import an individual job posting URL from an official company career page
    or trusted job platform (Workday, Greenhouse, Lever, Ashby, SmartRecruiters, Breezy HR,
    LinkedIn, Naukri, Indeed, Hirist, etc.). Rejects search URLs and untrusted aggregators.
    Never fabricates posting dates or missing fields.
    """
    url = job_verifier.normalize_job_url(target_url)
    if not url:
        return {"ok": False, "error": "Please enter a job posting URL."}
    ssrf_bad, ssrf_msg = job_verifier.is_blocked_ssrf_url(url)
    if ssrf_bad:
        return {"ok": False, "error": ssrf_msg}
    bad_url, bad_reason = job_verifier.is_search_or_listing_url(url)
    if bad_url:
        return {"ok": False, "error": bad_reason}

    vres = job_verifier.verify_job_url(url, use_cache=False)
    if vres.get("permanent_unavailable"):
        return {"ok": False, "error": f"Job unavailable: {vres.get('reason')}"}

    jsonld = fetch_jsonld_job(url)
    if jsonld:
        jsonld["verified_status"] = vres.get("reason", "Verified")
        return {"ok": True, "job": jsonld}

    portal = job_verifier.detect_portal_from_url(url)
    try:
        raw_html = _http_text(url, timeout=8)
    except Exception:
        raw_html = ""

    title = ""
    company = ""
    if raw_html:
        og_t = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', raw_html, re.I)
        h1_m = re.search(r"<h1[^>]*>(.*?)</h1>", raw_html, re.I | re.S)
        t_m = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.I | re.S)
        title = _strip_html((h1_m.group(1) if h1_m else "") or (og_t.group(1) if og_t else "") or (t_m.group(1) if t_m else ""))
        og_site = re.search(r'<meta[^>]+property=["\']og:site_name["\'][^>]+content=["\']([^"\']+)["\']', raw_html, re.I)
        if og_site:
            site_val = _strip_html(og_site.group(1))
            if site_val.lower() not in ("linkedin", "indeed", "naukri.com", "greenhouse", "lever", "simplyhired", "dice"):
                company = site_val

    parsed_u = urllib.parse.urlparse(url) if hasattr(urllib, "parse") else None
    host = (parsed_u.netloc if parsed_u else url.split("/")[2]).lower().replace("www.", "")
    if not company:
        if " - " in title:
            parts = [p.strip() for p in title.split(" - ") if p.strip()]
            if len(parts) >= 2:
                title, company = parts[0], parts[1]
        elif " at " in title:
            parts = [p.strip() for p in title.split(" at ", 1) if p.strip()]
            if len(parts) == 2:
                title, company = parts[0], parts[1]
    if not company:
        company = host.split(".")[0].replace("-", " ").title()
    if not title:
        slug = [seg for seg in (url.split("?")[0].rstrip("/").split("/")) if seg][-1]
        title = re.sub(r"[-_]+", " ", slug).strip().title() or f"Job Opening ({portal})"

    details = fetch_full_job_details(url) if raw_html else {"ok": False}
    jd_full = details.get("jd_full", "") if details.get("ok") else ""
    category, target_resume = _classify_role(title, jd_full)
    job = _finalize_verified_job_fields({
        "id": f"import_{abs(hash(url)) % 10000000}",
        "title": title[:140],
        "company": company[:100],
        "location": "See original posting",
        "source": portal,
        "employment_type": "Full-time",
        "work_mode": "Full-time",
        "recommended_exp": _extract_experience(jd_full) if jd_full else "See job posting",
        "salary": "",
        "applicants": None,
        "hours_ago": None,
        "date_posted": "",
        "posted_at_iso": "",
        "portal_type": portal,
        "skills": _extract_skills(f"{title} {jd_full}"),
        "category": category,
        "target_resume": target_resume,
        "jd_snippet": _truncate_words(jd_full, 260) if jd_full else f"Imported direct posting from {portal} ({host}).",
        "jd_full": jd_full,
        "verified_status": vres.get("reason", "Accessible"),
    }, company[:100], portal, url, url)
    return {"ok": True, "job": job}
