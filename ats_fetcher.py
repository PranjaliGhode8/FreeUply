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
import urllib.request
import ats_engine
import job_verifier

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "jobs.db")

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

# Curated active ATS boards (Greenhouse, Lever, Ashby, Workday)
DEFAULT_ATS_SOURCES = {
    "greenhouse": [
        ("postman", "Postman"),
        ("browserstack", "BrowserStack"),
        ("razorpay", "Razorpay"),
        ("gitlab", "GitLab"),
        ("databricks", "Databricks"),
        ("canonical", "Canonical"),
    ],
    "lever": [
        ("meesho", "Meesho"),
        ("cred", "CRED"),
        ("paytm", "Paytm"),
    ],
    "ashby": [
        ("linear", "Linear"),
        ("notion", "Notion"),
        ("perplexity", "Perplexity"),
        ("retool", "Retool"),
        ("vercel", "Vercel"),
    ],
    "workday": [
        ("citi", "wd5", "2", "Citi"),
    ],
}

KNOWN_SKILLS = [
    "python", "sql", "aws", "kubernetes", "docker", "linux", "rancher",
    "grafana", "opsgenie", "bash", "incident management", "rca", "sla",
    "langchain", "rag", "faiss", "openai", "generative ai", "llm", "vector",
    "figma", "ui/ux", "prototyping", "wireframing", "ci/cd", "jenkins",
    "git", "jira", "servicenow", "rest api", "pandas", "machine learning",
    "terraform", "ansible", "prometheus", "datadog", "troubleshooting",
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
    if any(k in title_low for k in ["ui/ux", "ui ux", "product designer", "ux designer", "ux researcher", "design"]):
        return "UI/UX & Product Design", "uiux"
    if any(k in title_low for k in ["generative ai", "genai", "llm", "ai engineer", "ml engineer", "machine learning", "ai/ml"]):
        return "Generative AI & LLMs", "genai"
    if any(k in title_low for k in ["support", "incident", "application support", "production support", "technical support", "cloud support"]):
        return "Support & Cloud Operations", "support"
    if any(k in title_low for k in ["sre", "site reliability", "devops", "infrastructure", "platform engineer", "cloud engineer"]):
        return "DevOps & Infrastructure", "support"
    if re.search(r"\b(figma|wireframe|prototyping|user research)\b", blob):
        return "UI/UX & Product Design", "uiux"
    if re.search(r"\b(langchain|rag|faiss|generative ai|llm)\b", blob):
        return "Generative AI & LLMs", "genai"
    if re.search(r"\b(production support|application support|incident management|servicenow|opsgenie)\b", blob):
        return "Support & Cloud Operations", "support"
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
    if not dt_utc:
        return 24, "Recently posted"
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


def fetch_greenhouse(board_slug, company_name):
    url = f"https://boards-api.greenhouse.io/v1/boards/{board_slug}/jobs?content=true"
    jobs = []
    try:
        data = _http_json(url)
        for item in data.get("jobs", []):
            title = item.get("title", "").strip()
            loc = (item.get("location") or {}).get("name", "Remote / Multiple")
            updated_at = item.get("updated_at") or item.get("first_published")
            dt_utc = _parse_iso_dt(updated_at)
            hours_ago, date_posted = _format_age(dt_utc)
            jd_plain = _strip_html(item.get("content", ""))
            category, target_resume = _classify_role(title, jd_plain)
            work_mode = "Full-time · Remote" if "remote" in loc.lower() else "Full-time"
            jobs.append({
                "id": f"gh_{board_slug}_{item.get('id')}",
                "title": title,
                "company": company_name,
                "location": loc,
                "source": "Greenhouse",
                "work_mode": work_mode,
                "recommended_exp": _extract_experience(jd_plain),
                "salary": "",
                "applicants": None,
                "hours_ago": hours_ago,
                "date_posted": date_posted,
                "posted_at_iso": dt_utc.isoformat() if dt_utc else "",
                "direct_apply_url": item.get("absolute_url", ""),
                "portal_type": "Greenhouse",
                "skills": _extract_skills(f"{title} {jd_plain}"),
                "category": category,
                "target_resume": target_resume,
                "jd_snippet": jd_plain[:260],
                "jd_full": jd_plain[:3000],
            })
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
            title = item.get("text", "").strip()
            cats = item.get("categories") or {}
            loc = cats.get("location") or "Remote / Multiple"
            commitment = cats.get("commitment") or "Full-time"
            created_ms = item.get("createdAt")
            dt_utc = None
            if created_ms:
                dt_utc = datetime.datetime.fromtimestamp(created_ms / 1000.0, tz=datetime.timezone.utc)
            hours_ago, date_posted = _format_age(dt_utc)
            jd_plain = item.get("descriptionPlain") or _strip_html(item.get("description", ""))
            category, target_resume = _classify_role(title, jd_plain)
            work_mode = f"{commitment} · Remote" if "remote" in loc.lower() else commitment
            jobs.append({
                "id": f"lv_{company_slug}_{item.get('id')}",
                "title": title,
                "company": company_name,
                "location": loc,
                "source": "Lever",
                "work_mode": work_mode,
                "recommended_exp": _extract_experience(jd_plain),
                "salary": "",
                "applicants": None,
                "hours_ago": hours_ago,
                "date_posted": date_posted,
                "posted_at_iso": dt_utc.isoformat() if dt_utc else "",
                "direct_apply_url": item.get("hostedUrl") or item.get("applyUrl", ""),
                "portal_type": "Lever",
                "skills": _extract_skills(f"{title} {jd_plain}"),
                "category": category,
                "target_resume": target_resume,
                "jd_snippet": jd_plain[:260],
                "jd_full": jd_plain[:3000],
            })
    except Exception:
        pass
    return jobs


def fetch_ashby(company_slug, company_name):
    url = f"https://api.ashbyhq.com/posting-api/job-board/{company_slug}"
    jobs = []
    try:
        data = _http_json(url)
        for item in data.get("jobs", []):
            title = item.get("title", "").strip()
            loc = item.get("location") or "Remote / Multiple"
            emp_type = (item.get("employmentType") or "FullTime").replace("FullTime", "Full-time")
            is_remote = item.get("isRemote")
            work_mode = f"{emp_type} · Remote" if is_remote else emp_type
            dt_utc = _parse_iso_dt(item.get("publishedDate"))
            hours_ago, date_posted = _format_age(dt_utc)
            jd_plain = item.get("descriptionPlain") or _strip_html(item.get("descriptionHtml", ""))
            comp = (item.get("compensation") or {}).get("compensationTierSummary", "")
            category, target_resume = _classify_role(title, jd_plain)
            jobs.append({
                "id": f"ash_{company_slug}_{item.get('id')}",
                "title": title,
                "company": company_name,
                "location": loc,
                "source": "Ashby",
                "work_mode": work_mode,
                "recommended_exp": _extract_experience(jd_plain),
                "salary": comp,
                "applicants": None,
                "hours_ago": hours_ago,
                "date_posted": date_posted,
                "posted_at_iso": dt_utc.isoformat() if dt_utc else "",
                "direct_apply_url": item.get("jobUrl") or item.get("applyUrl", ""),
                "portal_type": "Ashby",
                "skills": _extract_skills(f"{title} {jd_plain}"),
                "category": category,
                "target_resume": target_resume,
                "jd_snippet": jd_plain[:260],
                "jd_full": jd_plain[:3000],
            })
    except Exception:
        pass
    return jobs


def fetch_workday(tenant, wd_cluster, site, company_name, limit=20):
    api_url = f"https://{tenant}.{wd_cluster}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
    base_web = f"https://{tenant}.{wd_cluster}.myworkdayjobs.com/en-US/{site}"
    jobs = []
    try:
        data = _http_json(api_url, method="POST", payload={"appliedFacets": {}, "limit": limit, "offset": 0, "searchText": ""})
        for item in data.get("jobPostings", []):
            title = (item.get("title") or "").strip()
            loc = item.get("locationsText") or "Multiple Locations"
            posted_on = item.get("postedOn") or "Recently posted"
            ext_path = item.get("externalPath") or ""
            full_url = f"{base_web}{ext_path}" if ext_path else base_web
            hours_ago = 6 if "today" in posted_on.lower() else (24 if "yesterday" in posted_on.lower() else 48)
            category, target_resume = _classify_role(title, "")
            jobs.append({
                "id": f"wd_{tenant}_{abs(hash(ext_path or title)) % 10000000}",
                "title": title,
                "company": company_name,
                "location": loc,
                "source": "Workday",
                "work_mode": "Full-time",
                "recommended_exp": "See job posting",
                "salary": "",
                "applicants": None,
                "hours_ago": hours_ago,
                "date_posted": posted_on,
                "posted_at_iso": "",
                "direct_apply_url": full_url,
                "portal_type": "Workday",
                "skills": _extract_skills(title),
                "category": category,
                "target_resume": target_resume,
                "jd_snippet": " · ".join(item.get("bulletFields", [])),
            })
    except Exception:
        pass
    return jobs


def fetch_jsonld_job(url):
    """Extract exact Schema.org JobPosting JSON-LD from any public job URL."""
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
                    title = obj.get("title", "").strip()
                    org = (obj.get("hiringOrganization") or {}).get("name", "Company")
                    loc_obj = obj.get("jobLocation")
                    loc = "Remote / Multiple"
                    if isinstance(loc_obj, dict):
                        addr = loc_obj.get("address") or {}
                        loc = addr.get("addressLocality") or addr.get("addressRegion") or addr.get("addressCountry") or loc
                    elif isinstance(loc_obj, list) and loc_obj:
                        addr = (loc_obj[0] or {}).get("address") or {}
                        loc = addr.get("addressLocality") or addr.get("addressRegion") or loc
                    dt_utc = _parse_iso_dt(obj.get("datePosted"))
                    hours_ago, date_posted = _format_age(dt_utc)
                    jd_plain = _strip_html(obj.get("description", ""))
                    category, target_resume = _classify_role(title, jd_plain)
                    return {
                        "id": f"jsonld_{abs(hash(url)) % 10000000}",
                        "title": title,
                        "company": org,
                        "location": loc,
                        "source": "Direct Career Page",
                        "work_mode": str(obj.get("employmentType") or "Full-time"),
                        "recommended_exp": _extract_experience(jd_plain),
                        "salary": "",
                        "applicants": None,
                        "hours_ago": hours_ago,
                        "date_posted": date_posted,
                        "posted_at_iso": dt_utc.isoformat() if dt_utc else "",
                        "direct_apply_url": url,
                        "portal_type": "Direct ATS",
                        "skills": _extract_skills(f"{title} {jd_plain}"),
                        "category": category,
                        "target_resume": target_resume,
                        "jd_snippet": jd_plain[:260],
                    }
    except Exception:
        pass
    return None


def _ensure_cache_table():
    conn = sqlite3.connect(DB_PATH)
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
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT data, fetched_at FROM live_jobs")
        rows = cur.fetchall()
        conn.close()
        if rows and (now_ts - rows[0][1]) < ttl_seconds:
            return [json.loads(r[0]) for r in rows]

    tasks = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        for slug, name in DEFAULT_ATS_SOURCES["greenhouse"]:
            tasks.append(pool.submit(fetch_greenhouse, slug, name))
        for slug, name in DEFAULT_ATS_SOURCES["lever"]:
            tasks.append(pool.submit(fetch_lever, slug, name))
        for slug, name in DEFAULT_ATS_SOURCES["ashby"]:
            tasks.append(pool.submit(fetch_ashby, slug, name))
        for tenant, wd, site, name in DEFAULT_ATS_SOURCES["workday"]:
            tasks.append(pool.submit(fetch_workday, tenant, wd, site, name))

        all_jobs = []
        for fut in concurrent.futures.as_completed(tasks):
            try:
                all_jobs.extend(fut.result())
            except Exception:
                pass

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
        conn = sqlite3.connect(DB_PATH)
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


def match_live_jobs_to_resume(resume_text, extracted_skills, limit=18, verify_live=True, return_meta=False):
    """Filter, rank, and live-verify real ATS jobs against the candidate's resume."""
    jobs = fetch_all_live_jobs()
    low_text = (resume_text or "").lower()
    resume_profile = parse_resume_profile(resume_text)
    if extracted_skills:
        merged_skills = list(dict.fromkeys(resume_profile["skills"] + [s.lower() for s in extracted_skills if s.lower() not in resume_profile.get("tools", [])]))
        resume_profile["skills"] = merged_skills

    is_support = any(k in low_text for k in ["support", "incident", "sla", "rca", "sre", "devops", "kubernetes", "linux"])
    is_genai = any(k in low_text for k in ["rag", "langchain", "llm", "generative ai", "faiss", "ai/ml", "machine learning"])
    is_uiux = any(k in low_text for k in ["figma", "ui/ux", "wireframe", "prototyping", "product design"])

    matched = []
    for job in jobs:
        if not (job.get("direct_apply_url") or "").strip():
            continue
        is_bad, _ = job_verifier.is_search_or_listing_url(job.get("direct_apply_url", ""))
        if is_bad:
            continue

        cat = job.get("category", "")
        if cat == "Engineering & Tech":
            title_low = job["title"].lower()
            if not any(k in title_low for k in ["support", "devops", "sre", "cloud", "ai", "ml", "python", "design", "ux", "ui"]):
                continue

        track_hit = (
            (is_support and cat in ("Support & Cloud Operations", "DevOps & Infrastructure"))
            or (is_genai and cat == "Generative AI & LLMs")
            or (is_uiux and cat == "UI/UX & Product Design")
        )

        if not track_hit:
            continue

        ats = compute_job_ats_score(resume_profile, job)
        enriched = dict(job)
        enriched["match_score"] = ats["overall"]
        enriched["ats_breakdown"] = ats
        matched.append(enriched)

    # Sort freshest first, then highest ATS compatibility score
    matched.sort(key=lambda x: (x.get("hours_ago", 999), -x.get("match_score", 0)))

    if not verify_live:
        out = matched[:limit]
        return (out, {"filtered_out_count": 0, "reasons": []}) if return_meta else out

    check_pool = matched[:max(limit * 3, 45)]
    ver = job_verifier.verify_jobs_batch(check_pool, max_needed=limit, max_workers=10, use_cache=True)
    if return_meta:
        return ver["verified_jobs"], ver
    return ver["verified_jobs"]


def search_verified_live_jobs(query, location="", limit=18):
    """Search real live ATS postings by keyword/location and verify every returned URL live."""
    jobs = fetch_all_live_jobs()
    q_low = (query or "").strip().lower()
    loc_low = (location or "").strip().lower()
    q_terms = [t for t in re.findall(r"[a-z0-9]{2,}", q_low)]

    scored = []
    for job in jobs:
        url = (job.get("direct_apply_url") or "").strip()
        is_bad, _ = job_verifier.is_search_or_listing_url(url)
        if is_bad:
            continue

        title_low = (job.get("title") or "").lower()
        company_low = (job.get("company") or "").lower()
        jd_low = f"{job.get('jd_snippet', '')} {' '.join(job.get('skills', []))}".lower()
        job_loc_low = (job.get("location") or "").lower()

        rel = 0
        if q_low and q_low in title_low:
            rel += 10
        if q_low and q_low in company_low:
            rel += 6
        for t in q_terms:
            if t in title_low:
                rel += 4
            elif t in jd_low:
                rel += 2

        if q_terms and rel == 0:
            continue

        if loc_low and loc_low not in ("all", "india", "remote") and (loc_low in job_loc_low or "remote" in job_loc_low):
            rel += 2

        item = dict(job)
        item["_rel"] = rel
        scored.append(item)

    scored.sort(key=lambda x: (-x["_rel"], x.get("hours_ago", 999)))
    ver = job_verifier.verify_jobs_batch(scored[:max(limit * 3, 40)], max_needed=limit, max_workers=10, use_cache=True)
    for j in ver["verified_jobs"]:
        j.pop("_rel", None)
    return ver
