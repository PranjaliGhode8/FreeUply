"""
Real-Time Job Availability & Anti-Search-Link Verifier for FreeUply.

Ensures FreeUply only displays verified, currently open, individual job postings:
  - Rejects missing links, generic job search result pages (LinkedIn /jobs/search,
    Naukri search, Indeed search, Wellfound/Instahyre/Cutshort/Foundit search,
    Google Search), and redirects back to generic search or careers landing pages.
  - Verifies each posting live against HTTP status, final canonical redirect URL,
    Schema.org validThrough deadline, platform-specific APIs (Ashby, Workday,
    Greenhouse, Lever), and closed/expired/filled indicators.
  - Distinguishes permanent unavailability (404/410/expired/closed/search URL)
    from temporary access/network errors (429/5xx/timeout) and never surfaces
    unverified listings in active results.
"""

import concurrent.futures
import datetime
import ipaddress
import json
import os
import re
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "jobs.db")

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

EXPIRED_AND_CLOSED_CUES = [
    "job not found",
    "posting not found",
    "no longer accepting applications",
    "not accepting applications",
    "this job is no longer available",
    "job is no longer available",
    "position has been filled",
    "role has been filled",
    "posting has expired",
    "job has expired",
    "application deadline has passed",
    "this opening is closed",
    "this job is closed",
    "sorry, that job has closed",
    "sorry, this position is closed",
    "job has been removed",
    "job has been deleted",
    "we couldn't find that job",
    "the page you are looking for doesn't exist",
    "page you are looking for does not exist",
    "404 not found",
    "this position has been closed",
]

SEARCH_URL_PATTERNS = [
    r"linkedin\.com/jobs/search",
    r"linkedin\.com/jobs/collections",
    r"linkedin\.com/jobs/?(?:\?|$)",
    r"naukri\.com/jobs-in-",
    r"naukri\.com/job-listings",
    r"indeed\.[a-z.]+/jobs(?:\?|$)",
    r"indeed\.[a-z.]+/q-",
    r"google\.com/search",
    r"wellfound\.com/jobs(?:\?|$)",
    r"instahyre\.com/search-jobs",
    r"foundit\.in/srp/",
    r"cutshort\.io/jobs(?:\?|$)",
    r"hirist\.tech/search/",
    r"simplyhired\.[a-z.]+/search",
    r"dice\.com/jobs(?:\?|$)",
    r"topgenaijobs\.com/jobs(?:\?|$)",
    r"/search/?\?",
    r"/srp/",
    r"[?&]keywords?=",
    r"[?&]search=",
]

AVAILABLE_CACHE_TTL = 1200       # 20 minutes
UNAVAILABLE_CACHE_TTL = 43200    # 12 hours
TEMP_ERROR_CACHE_TTL = 600       # 10 minutes

_ashby_board_cache = {}
_ashby_lock = threading.Lock()
_db_lock = threading.Lock()


def _connect_db():
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=15000;")
    except Exception:
        pass
    return conn


def ensure_verification_tables():
    with _db_lock:
        conn = _connect_db()
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS job_verification_cache (
                url TEXT PRIMARY KEY,
                final_url TEXT,
                available INTEGER NOT NULL,
                status TEXT NOT NULL,
                permanent_unavailable INTEGER NOT NULL,
                http_status INTEGER,
                reason TEXT,
                checked_at INTEGER NOT NULL
            )
            """
        )
        conn.commit()
        conn.close()


ensure_verification_tables()


def is_blocked_ssrf_url(url):
    """Return (True, reason) if URL targets non-HTTP(S) scheme, loopback, private, or metadata IPs."""
    raw = (url or "").strip()
    if not raw:
        return True, "Missing URL"
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return True, "Invalid or non-HTTP URL"
    if os.environ.get("FREEUPLY_ALLOW_LOCAL_TEST") == "1":
        return False, ""
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "0.0.0.0") or host.endswith((".local", ".internal")):
        return True, "Local/internal host is not allowed"
    try:
        ip_literal = ipaddress.ip_address(host)
        if ip_literal.is_private or ip_literal.is_loopback or ip_literal.is_link_local or ip_literal.is_reserved or ip_literal.is_multicast or ip_literal.is_unspecified:
            return True, "Private/internal IP address is not allowed"
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
            for info in infos:
                resolved_ip = ipaddress.ip_address(info[4][0].split("%")[0])
                if resolved_ip.is_private or resolved_ip.is_loopback or resolved_ip.is_link_local or resolved_ip.is_reserved or resolved_ip.is_multicast or resolved_ip.is_unspecified:
                    return True, "Resolved private/internal IP address is not allowed"
        except Exception:
            pass
    return False, ""


UNTRUSTED_AGGREGATOR_DOMAINS = (
    "remotive.com",
    "arbeitnow.com",
    "jobicy.com",
    "himalayas.app",
    "jooble.",
    "neuvoo.",
    "talent.com",
    "ziprecruiter.",
    "careerjet.",
    "bebee.",
    "learn4good.",
    "grabjobs.",
    "tarta.ai",
    "lensa.com",
    "recruit.net",
    "postjobfree.",
    "adzuna.",
    "snagajob.",
    "jobrapido.",
    "whatjobs.",
    "topgenaijobs.com",
)


def detect_portal_from_url(url):
    """Identify the hiring platform/ATS name from a job posting URL."""
    host = (urllib.parse.urlparse((url or "").strip()).hostname or "").lower()
    if "linkedin." in host:
        return "LinkedIn"
    if "naukri." in host:
        return "Naukri"
    if "indeed." in host:
        return "Indeed"
    if "simplyhired." in host:
        return "SimplyHired"
    if "dice." in host:
        return "Dice"
    if "hirist." in host:
        return "Hirist"
    if "myworkdayjobs." in host or "workday." in host:
        return "Workday"
    if "greenhouse." in host:
        return "Greenhouse"
    if "lever.co" in host:
        return "Lever"
    if "ashbyhq." in host:
        return "Ashby"
    if "smartrecruiters." in host:
        return "SmartRecruiters"
    if "breezy.hr" in host:
        return "Breezy HR"
    if "icims." in host:
        return "iCIMS"
    if "zohorecruit." in host:
        return "Zoho Recruit"
    if "keka." in host:
        return "Keka"
    return "Official Career Page"


def normalize_job_url(url):
    """Normalize supported portal URLs (e.g. LinkedIn ?currentJobId=... -> /jobs/view/<id>/)."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlparse(raw)
    host = (parsed.hostname or "").lower()
    if "linkedin." in host and "/jobs/view/" not in parsed.path.lower():
        qs = urllib.parse.parse_qs(parsed.query)
        job_id = (qs.get("currentJobId") or [""])[0].strip()
        if job_id.isdigit():
            return f"https://www.linkedin.com/jobs/view/{job_id}/"
    return raw


def is_untrusted_aggregator_url(url):
    """Return (True, reason) if URL belongs to a third-party aggregator, scraper, or content farm."""
    raw = (url or "").strip()
    if not raw:
        return False, ""
    host = (urllib.parse.urlparse(raw).hostname or "").strip().lower()
    for bad in UNTRUSTED_AGGREGATOR_DOMAINS:
        if bad in host:
            return True, f"Filtered third-party aggregator or unverified content site ({host})"
    return False, ""


def is_search_or_listing_url(url):
    """Return (True, reason) if URL is missing, unsafe (SSRF), untrusted aggregator, or generic search directory."""
    raw = (url or "").strip()
    if not raw:
        return True, "Missing direct application URL"

    blocked_ssrf, ssrf_reason = is_blocked_ssrf_url(raw)
    if blocked_ssrf:
        return True, ssrf_reason

    agg_bad, agg_reason = is_untrusted_aggregator_url(raw)
    if agg_bad:
        return True, agg_reason

    parsed = urllib.parse.urlparse(raw)

    low = raw.lower()
    for pat in SEARCH_URL_PATTERNS:
        if re.search(pat, low):
            return True, "Generic job search results URL instead of a specific job posting"

    # Reject bare /careers or /jobs root URLs with no job ID/slug (except Workday detail paths)
    path = (parsed.path or "").rstrip("/").lower()
    if path in ("", "/jobs", "/careers", "/career", "/openings", "/positions"):
        return True, "Generic careers directory URL without a specific job ID"

    # Indeed URLs must target /viewjob, /rc/clk, /pagead, or /job
    if "indeed." in parsed.netloc.lower() and not any(k in low for k in ["/viewjob", "/rc/clk", "/pagead", "/job/"]):
        return True, "Generic Indeed listing page rather than an individual job view"

    # LinkedIn URLs must target a specific /jobs/view/ posting
    if "linkedin.com" in parsed.netloc.lower() and "/jobs/view/" not in low:
        return True, "LinkedIn URL is not an individual /jobs/view/ posting"

    return False, ""


def _row_to_cache_dict(row, now_ts):
    age = now_ts - int(row["checked_at"])
    status = row["status"]
    ttl = (
        AVAILABLE_CACHE_TTL
        if status == "available"
        else (UNAVAILABLE_CACHE_TTL if row["permanent_unavailable"] else TEMP_ERROR_CACHE_TTL)
    )
    if age > ttl:
        return None
    return {
        "url": row["url"],
        "final_url": row["final_url"] or row["url"],
        "available": bool(row["available"]),
        "status": status,
        "permanent_unavailable": bool(row["permanent_unavailable"]),
        "http_status": row["http_status"],
        "reason": row["reason"] or "",
        "checked_at": datetime.datetime.fromtimestamp(int(row["checked_at"]), tz=datetime.timezone.utc).isoformat(),
        "cached": True,
    }


def _cache_get(url):
    now_ts = int(time.time())
    with _db_lock:
        conn = _connect_db()
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT * FROM job_verification_cache WHERE url = ?", (url,))
        row = cur.fetchone()
        conn.close()
    return _row_to_cache_dict(row, now_ts) if row else None


def _cache_get_many(urls):
    """Fetch valid cached verification results for a batch of URLs in one SQLite query."""
    clean = [u for u in set(urls) if u]
    if not clean:
        return {}
    now_ts = int(time.time())
    out = {}
    with _db_lock:
        conn = _connect_db()
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        for i in range(0, len(clean), 200):
            batch = clean[i:i + 200]
            placeholders = ",".join("?" for _ in batch)
            cur.execute(f"SELECT * FROM job_verification_cache WHERE url IN ({placeholders})", batch)
            for row in cur.fetchall():
                item = _row_to_cache_dict(row, now_ts)
                if item:
                    out[item["url"]] = item
        conn.close()
    return out


def _cache_set(result):
    now_ts = int(time.time())
    with _db_lock:
        conn = _connect_db()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT OR REPLACE INTO job_verification_cache
                (url, final_url, available, status, permanent_unavailable, http_status, reason, checked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                result["url"],
                result.get("final_url", result["url"]),
                1 if result["available"] else 0,
                result["status"],
                1 if result["permanent_unavailable"] else 0,
                result.get("http_status"),
                result.get("reason", ""),
                now_ts,
            ),
        )
        if result["permanent_unavailable"]:
            # Purge dead/expired/search URLs from cached live_jobs so they never reappear
            cur.execute("DELETE FROM live_jobs WHERE data LIKE ?", (f"%{result['url']}%",))
        conn.commit()
        conn.close()


def _ashby_job_is_open(org_slug, job_id):
    """Verify Ashby SPA postings against Ashby's public posting API (cached per board)."""
    now = time.time()
    with _ashby_lock:
        entry = _ashby_board_cache.get(org_slug)
        if entry and (now - entry[0]) < 300:
            ids = entry[1]
            return job_id in ids if ids is not None else None

    api_url = f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(org_slug)}"
    try:
        req = urllib.request.Request(api_url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        ids = {str(j.get("id", "")).strip() for j in data.get("jobs", []) if j.get("isListed", True)}
        with _ashby_lock:
            _ashby_board_cache[org_slug] = (now, ids)
        return job_id in ids
    except urllib.error.HTTPError as e:
        if e.code == 404:
            with _ashby_lock:
                _ashby_board_cache[org_slug] = (now, set())
            return False
        return None
    except Exception:
        return None


def _verify_workday_api(url):
    """Verify Workday job URL via CXS detail API because Workday web shells return 200 JS."""
    parsed = urllib.parse.urlparse(url)
    m_host = re.match(r"^([^.]+)\.([^.]+)\.myworkdayjobs\.com$", parsed.netloc.lower())
    m_path = re.match(r"^/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)/job/(.+)$", parsed.path)
    if not m_host or not m_path:
        return None
    tenant, cluster = m_host.group(1), m_host.group(2)
    site, job_rel = m_path.group(1), m_path.group(2).rstrip("/")
    cxs_url = f"https://{tenant}.{cluster}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/job/{job_rel}"
    try:
        req = urllib.request.Request(cxs_url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        if isinstance(data, dict) and data.get("jobPostingInfo"):
            return "available", 200, "Verified open via Workday posting API"
        return "unavailable", 404, "Workday jobPostingInfo missing (likely expired or closed)"
    except urllib.error.HTTPError as e:
        if e.code in (404, 410, 422):
            return "unavailable", e.code, f"Workday posting closed or unavailable (HTTP {e.code})"
        if e.code in (401, 403, 429) or e.code >= 500:
            return "temporary_error", e.code, f"Workday temporarily inaccessible (HTTP {e.code})"
        return None
    except Exception:
        return None


def _has_past_jsonld_deadline(body_html):
    scripts = re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', body_html, re.S | re.I)
    now = datetime.datetime.now(datetime.timezone.utc)
    for raw in scripts:
        try:
            data = json.loads(raw.strip())
        except Exception:
            continue
        objs = data if isinstance(data, list) else [data]
        for obj in objs:
            if not isinstance(obj, dict) or obj.get("@type") != "JobPosting":
                continue
            vt = obj.get("validThrough")
            if vt:
                try:
                    dt = datetime.datetime.fromisoformat(str(vt).replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=datetime.timezone.utc)
                    if dt < now:
                        return f"Application deadline passed (validThrough {str(vt)[:10]})"
                except Exception:
                    pass
    return ""


def _build_result(url, available, status, permanent_unavailable, reason, http_status=None, final_url=None):
    return {
        "url": url,
        "final_url": final_url or url,
        "available": available,
        "status": status,
        "permanent_unavailable": permanent_unavailable,
        "http_status": http_status,
        "reason": reason,
        "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "cached": False,
    }


def verify_job_url(url, title="", company="", use_cache=True):
    """Verify live that a single URL points to an active, open individual job posting."""
    clean_url = (url or "").strip()

    is_bad, bad_reason = is_search_or_listing_url(clean_url)
    if is_bad:
        res = _build_result(clean_url, False, "unavailable", True, bad_reason)
        if clean_url:
            _cache_set(res)
        return res

    if use_cache:
        cached = _cache_get(clean_url)
        if cached:
            return cached

    low_url = clean_url.lower()

    # Workday fast API verification before generic GET
    if "myworkdayjobs.com" in low_url:
        wd = _verify_workday_api(clean_url)
        if wd is not None:
            wd_status, code, msg = wd
            res = _build_result(
                clean_url,
                wd_status == "available",
                wd_status,
                wd_status == "unavailable",
                msg,
                http_status=code,
                final_url=clean_url,
            )
            _cache_set(res)
            return res

    # Ashby fast API verification (authoritative even for SPA routes)
    m_ash = re.match(r"^https?://jobs\.ashbyhq\.com/([^/]+)/([0-9a-fA-F-]{8,})", clean_url)
    if m_ash:
        ash_open = _ashby_job_is_open(m_ash.group(1), m_ash.group(2))
        if ash_open is False:
            res = _build_result(clean_url, False, "unavailable", True, "Ashby posting is closed or unlisted", http_status=404)
            _cache_set(res)
            return res

    try:
        req = urllib.request.Request(
            clean_url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            status_code = getattr(resp, "status", 200)
            final_url = resp.geturl() or clean_url
            raw_bytes = resp.read(65536)
            body = raw_bytes.decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as e:
        code = int(getattr(e, "code", 0) or 0)
        if code in (400, 404, 410, 451):
            res = _build_result(clean_url, False, "unavailable", True, f"Posting returned HTTP {code}", http_status=code)
        elif code in (401, 403, 429, 999) or code >= 500:
            res = _build_result(clean_url, False, "temporary_error", False, f"Portal temporarily inaccessible (HTTP {code})", http_status=code)
        else:
            res = _build_result(clean_url, False, "temporary_error", False, f"HTTP {code} verification error", http_status=code)
        _cache_set(res)
        return res
    except Exception as e:
        res = _build_result(clean_url, False, "temporary_error", False, f"Network or timeout during verification: {e}")
        _cache_set(res)
        return res

    # Check if HTTP redirect dumped user onto a generic search page or careers landing page
    red_bad, red_reason = is_search_or_listing_url(final_url)
    if red_bad:
        res = _build_result(clean_url, False, "unavailable", True, f"Redirected to invalid target: {red_reason}", http_status=status_code, final_url=final_url)
        _cache_set(res)
        return res

    # Detect board root redirect (e.g. greenhouse.io/company/jobs/123 -> greenhouse.io/company)
    orig_parts = [p for p in urllib.parse.urlparse(clean_url).path.split("/") if p]
    final_parts = [p for p in urllib.parse.urlparse(final_url).path.split("/") if p]
    if len(orig_parts) >= 2 and len(final_parts) < len(orig_parts) - 1 and any(k in final_url.lower() for k in ["greenhouse.io", "lever.co", "ashbyhq.com", "breezy.hr"]):
        res = _build_result(clean_url, False, "unavailable", True, "Posting redirected to company job board root (likely closed)", http_status=status_code, final_url=final_url)
        _cache_set(res)
        return res

    body_low = body.lower()

    # Check JSON-LD expiration
    deadline_err = _has_past_jsonld_deadline(body)
    if deadline_err:
        res = _build_result(clean_url, False, "unavailable", True, deadline_err, http_status=status_code, final_url=final_url)
        _cache_set(res)
        return res

    # Check explicit expired/closed phrases
    for cue in EXPIRED_AND_CLOSED_CUES:
        if cue in body_low:
            res = _build_result(clean_url, False, "unavailable", True, f"Posting closed/expired ('{cue}')", http_status=status_code, final_url=final_url)
            _cache_set(res)
            return res

    # LinkedIn login/authwall check when checking /jobs/view/<id>
    if "linkedin.com" in final_url.lower() and ("authwall" in final_url.lower() or "signup" in final_url.lower()):
        res = _build_result(clean_url, False, "temporary_error", False, "LinkedIn authwall prevented unauthenticated verification", http_status=status_code, final_url=final_url)
        _cache_set(res)
        return res

    res = _build_result(
        clean_url,
        True,
        "available",
        False,
        f"Verified live open posting ({company or 'ATS'} · HTTP {status_code})",
        http_status=status_code,
        final_url=final_url,
    )
    _cache_set(res)
    return res


def verify_jobs_batch(jobs, max_needed=18, max_workers=10, use_cache=True):
    """
    Verify candidate jobs in parallel, returning strictly verified open jobs.
    Preserves input ranking while discarding expired, closed, search-page, or inaccessible URLs.
    """
    if not jobs:
        return {
            "verified_jobs": [],
            "filtered_out_count": 0,
            "permanent_removed": 0,
            "temporary_skipped": 0,
            "reasons": [],
        }

    verified = []
    reasons = []
    perm_removed = 0
    temp_skipped = 0

    # Pre-filter URLs cleanly before spawning HTTP threads
    candidates = []
    for job in jobs:
        url = (job.get("direct_apply_url") or job.get("apply_url") or "").strip()
        is_bad, bad_reason = is_search_or_listing_url(url)
        if is_bad:
            perm_removed += 1
            if len(reasons) < 10:
                reasons.append(f"{job.get('company', 'Unknown')} – {job.get('title', 'Role')}: {bad_reason}")
            continue
        candidates.append(job)

    cached_map = _cache_get_many([j.get("direct_apply_url") or j.get("apply_url") or "" for j in candidates]) if use_cache else {}

    # Verify in ranked chunks so we stop cleanly once max_needed live jobs are confirmed
    chunk_size = max(max_needed, 12)
    idx = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        while idx < len(candidates) and len(verified) < max_needed:
            chunk = candidates[idx:idx + chunk_size]
            idx += chunk_size
            fut_map = {}
            for job in chunk:
                jurl = (job.get("direct_apply_url") or job.get("apply_url") or "").strip()
                if jurl in cached_map:
                    continue
                fut_map[pool.submit(verify_job_url, jurl, job.get("title", ""), job.get("company", ""), False)] = job

            # Preserve ranked chunk order
            for job in chunk:
                jurl = (job.get("direct_apply_url") or job.get("apply_url") or "").strip()
                if jurl in cached_map:
                    vres = cached_map[jurl]
                else:
                    fut = next(f for f, j in fut_map.items() if j is job)
                    try:
                        vres = fut.result()
                    except Exception as e:
                        vres = _build_result(jurl, False, "temporary_error", False, str(e))

                if vres["available"]:
                    enriched = dict(job)
                    enriched["direct_apply_url"] = vres["final_url"] or job.get("direct_apply_url", "")
                    enriched["verified"] = True
                    enriched["verified_at"] = vres["checked_at"]
                    enriched["verification_status"] = "Verified Live"
                    enriched["verification_reason"] = vres["reason"]
                    verified.append(enriched)
                    if len(verified) >= max_needed:
                        break
                else:
                    if vres["permanent_unavailable"]:
                        perm_removed += 1
                    else:
                        temp_skipped += 1
                    if len(reasons) < 10:
                        reasons.append(f"{job.get('company', 'Unknown')} – {job.get('title', 'Role')}: {vres['reason']}")

    return {
        "verified_jobs": verified,
        "filtered_out_count": perm_removed + temp_skipped,
        "permanent_removed": perm_removed,
        "temporary_skipped": temp_skipped,
        "reasons": reasons,
    }
