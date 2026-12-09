"""
Configurable 6-Criteria ATS Evaluation Engine for FreeUply.

Evaluates a candidate's resume against a complete job description across:
  1. Required skills match (30%)
  2. Relevant work experience (25%)
  3. Job responsibilities match (20%)
  4. Technical tools and technologies (10%)
  5. Educational qualifications (10%)
  6. Preferred skills and certifications (5%)

Design principles:
  - No double-counting across skills, tools, and responsibility phrases.
  - Semantic / transferable skill matching with partial credit (0.65 - 0.75),
    never treating related skills as 100% identical to exact matches.
  - Differentiates mandatory vs. preferred/optional requirements.
  - Penalizes missing critical mandatory requirements without fabricating data.
  - Flags insufficient JD or resume data instead of inflating scores.
  - Explicitly states this is an estimated compatibility score, not an employer ATS score.
"""

import datetime
import re

DEFAULT_ATS_WEIGHTS = {
    "required_skills": 0.30,
    "experience": 0.25,
    "responsibilities": 0.20,
    "tools": 0.10,
    "qualifications": 0.10,
    "preferred_and_certs": 0.05,
}

# Canonical technical & functional skills (distinct from tools & responsibilities)
CANONICAL_SKILLS = [
    "python", "java", "javascript", "typescript", "c++", "c#", "golang", "rust", "ruby",
    "flutter", "react", "node.js", "sql", "linux", "bash",
    "incident management", "root cause analysis", "sla management",
    "production support", "application support", "cloud support", "technical support",
    "troubleshooting", "monitoring", "log analysis", "sre", "devops",
    "ci/cd", "rest api", "microservices", "machine learning",
    "generative ai", "rag", "prompt engineering", "vector search",
    "ui/ux design", "wireframing", "prototyping", "user research",
    "usability testing", "design systems", "visual design",
    "ai agents", "json",
    "relational databases", "cloud infrastructure", "container orchestration",
    "automation scripting", "cybersecurity", "network security", "penetration testing",
    "sales development", "outbound sales", "b2b sales", "account management",
    "recruiting", "talent acquisition", "human resources", "payroll", "accounting",
    "product management", "legal",
]

# Technical tools, platforms, and frameworks (kept separate from conceptual skills to avoid double-counting)
CANONICAL_TOOLS = [
    "aws", "azure", "gcp", "kubernetes", "docker", "rancher", "terraform",
    "ansible", "jenkins", "github actions", "gitlab ci", "grafana",
    "prometheus", "datadog", "opsgenie", "pagerduty", "servicenow", "zendesk", "jira",
    "splunk", "elk", "postgresql", "mysql", "mongodb", "redis", "faiss",
    "langchain", "llamaindex", "openai", "azure openai", "gemini", "chromadb", "pinecone", "streamlit", "pandas", "scikit-learn", "figma",
    "sketch", "adobe xd", "git", "github", "postman", "django", "fastapi", "flask",
    "spring boot", ".net",
    "salesforce", "hubspot", "llvm", "gcc",
]

# Conceptual responsibility patterns (action/duty phrases, not bare tool names)
RESPONSIBILITY_PATTERNS = {
    "incident_triage": ["incident management", "incident response", "triage", "p0", "p1", "on-call", "escalation", "sla"],
    "root_cause_debugging": ["root cause", "rca", "debug", "troubleshoot", "diagnos", "log analysis", "correlating"],
    "monitoring_reliability": ["monitoring", "alert", "telemetry", "observability", "uptime", "availability", "mttr", "runbook"],
    "automation_scripting": ["automat", "scripting", "reduce manual", "toil", "workflow"],
    "deployment_cicd": ["deploy", "ci/cd", "pipeline", "release", "autoscaling", "container lifecycle"],
    "api_db_investigation": ["database", "query", "stored procedure", "api integration", "microservice"],
    "ai_rag_building": ["rag", "retrieval", "vector", "embedding", "llm", "agentic", "prompt"],
    "ux_design_process": ["wireframe", "prototyping", "interactive prototype", "ui prototype", "ux prototype", "user research", "usability testing", "journey map", "component system", "case study"],
    "gtm_and_sales_ops": ["quota attainment", "outbound prospecting", "cold outreach", "pipeline generation", "contract negotiation", "account management"],
}

# Semantic / equivalent / transferable groups (partial credit when exact term is absent)
# Format: canonical_term -> [(equivalent_term, credit_ratio), ...]
SEMANTIC_EQUIVALENTS = {
    "sql": [("postgresql", 0.75), ("mysql", 0.75), ("relational databases", 0.75), ("oracle", 0.70)],
    "relational databases": [("sql", 0.75), ("postgresql", 0.75), ("mysql", 0.75)],
    "postgresql": [("sql", 0.70), ("mysql", 0.70), ("relational databases", 0.65)],
    "mysql": [("sql", 0.70), ("postgresql", 0.70), ("relational databases", 0.65)],
    "aws": [("cloud infrastructure", 0.65), ("azure", 0.55), ("gcp", 0.55), ("ec2", 0.80), ("s3", 0.80)],
    "cloud infrastructure": [("aws", 0.75), ("azure", 0.75), ("gcp", 0.75)],
    "kubernetes": [("rancher", 0.80), ("container orchestration", 0.75), ("docker", 0.60)],
    "docker": [("kubernetes", 0.65), ("container orchestration", 0.65)],
    "grafana": [("prometheus", 0.70), ("datadog", 0.65), ("monitoring", 0.60)],
    "datadog": [("grafana", 0.65), ("prometheus", 0.65), ("splunk", 0.60)],
    "opsgenie": [("pagerduty", 0.80), ("servicenow", 0.55)],
    "pagerduty": [("opsgenie", 0.80)],
    "ci/cd": [("jenkins", 0.75), ("github actions", 0.75), ("gitlab ci", 0.75)],
    "jenkins": [("github actions", 0.65), ("gitlab ci", 0.65), ("ci/cd", 0.70)],
    "production support": [("application support", 0.80), ("technical support", 0.70), ("cloud support", 0.75), ("sre", 0.70)],
    "application support": [("production support", 0.80), ("technical support", 0.70)],
    "devops": [("sre", 0.75), ("cloud infrastructure", 0.70), ("ci/cd", 0.65)],
    "sre": [("devops", 0.75), ("production support", 0.70), ("incident management", 0.65)],
    "zendesk": [("servicenow", 0.70), ("technical support", 0.70)],
    "servicenow": [("zendesk", 0.70), ("incident management", 0.60)],
    "incident management": [("incident response", 0.85), ("sla management", 0.70)],
    "root cause analysis": [("rca", 0.90), ("troubleshooting", 0.75), ("log analysis", 0.70)],
    "generative ai": [("llm", 0.80), ("rag", 0.75), ("openai", 0.70)],
    "rag": [("vector search", 0.75), ("langchain", 0.70), ("faiss", 0.70)],
    "figma": [("sketch", 0.70), ("adobe xd", 0.70), ("prototyping", 0.60)],
    "ui/ux design": [("wireframing", 0.75), ("prototyping", 0.75), ("user research", 0.70)],
}

QUALIFICATION_TERMS = [
    "b.tech", "b.e", "bachelor", "master", "m.tech", "mca", "bca", "b.sc", "m.sc",
    "mba", "degree", "computer science", "information technology", "engineering",
    "diploma", "graduate",
]

CERTIFICATION_TERMS = [
    "aws certified", "certified kubernetes", "cka", "ckad", "azure certified",
    "itil", "scrum", "google cloud certified", "certification", "certified",
]


def _word_present(term, text_low):
    escaped = re.escape(term)
    return bool(re.search(r"(?<![a-z0-9])" + escaped + r"(?![a-z0-9])", text_low))


_SECTION_BREAK_RX = re.compile(
    r"^(?:work\s+experience|professional\s+experience|experience|employment(?:\s+history)?|"
    r"education(?:al)?(?:\s+qualifications?)?|academic(?:\s+background)?|"
    r"(?:technical\s+|core\s+|key\s+|professional\s+)?skills?|tools?(?:\s+&\s+technologies)?|"
    r"certifications?|licenses?|achievements?|key\s+achievements|awards?|publications?|"
    r"additional\s+information|professional\s+development|extracurricular|volunteering|personal\s+details|strengths|"
    r"summary|professional\s+summary|profile|objective|languages?|interests?|hobbies?|references?|declaration|contact)\b",
    re.I,
)
_PROJECT_HEADER_RX = re.compile(
    r"^(?:[A-Za-z0-9/+.#&-]+\s+){0,4}projects?(?:\s+(?:experience|work|summary|undertaken|highlights))?(?:\s*\([^)]*\))?\s*[:\-–—]?\s*(.*)$",
    re.I,
)
_EDU_HEADER_RX = re.compile(
    r"^(?:education(?:al)?(?:\s+(?:qualifications?|background|details))?|academics?)\s*[:\-–—]?\s*(.*)$",
    re.I,
)
_DISPLAY_DEGREE_TERMS = [
    "b.tech", "m.tech", "b.e", "m.e", "bachelor", "master", "mca", "bca",
    "b.sc", "m.sc", "mba", "bba", "b.des", "m.des", "ph.d", "phd",
    "b.com", "m.com", "b.a", "m.a", "diploma", "computer science", "information technology",
]
_BULLET_PREFIX_RX = re.compile(r"^[•\-\*\u2022\u25cf\u25aa\u25e6]\s*")


def _extract_projects(text):
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    project_titles = []
    project_bullets = []
    in_projects = False
    in_bullet_wrap = False

    for raw in lines:
        is_bullet = bool(_BULLET_PREFIX_RX.match(raw))
        clean = _BULLET_PREFIX_RX.sub("", raw).strip() if is_bullet else raw
        if not in_projects:
            m_hdr = _PROJECT_HEADER_RX.match(clean)
            if m_hdr and not is_bullet and len(clean.split()) <= 6 and not _SECTION_BREAK_RX.match(clean):
                # Ensure it's a heading, not a sentence like "I worked on 3 projects in Python"
                if not re.search(r"\b(with|using|from|that|which|where|having|worked)\b", clean, re.I):
                    in_projects = True
                    in_bullet_wrap = False
                    rest = (m_hdr.group(1) or "").strip()
                    if rest and len(rest.split()) >= 2:
                        project_titles.append(rest)
                    continue
        else:
            if (_SECTION_BREAK_RX.match(clean) or _EDU_HEADER_RX.match(clean)) and not is_bullet and len(clean.split()) <= 6:
                in_projects = False
                in_bullet_wrap = False
                continue
            if is_bullet:
                in_bullet_wrap = True
                if not re.match(r"^(?:technologies|tech\s*stack|tools|skills)\s*:", clean, re.I):
                    project_bullets.append(clean)
            else:
                # If previous line was a bullet ending without terminal punctuation (or lowercase start), it's a wrapped bullet line
                if in_bullet_wrap and (clean[:1].islower() or not clean.endswith((".", ")", "]"))):
                    if len(clean.split()) > 10 or clean[:1].islower():
                        continue
                in_bullet_wrap = False
                item = re.sub(r"^(?:projects?\s*[:\-–—]\s*)", "", clean, flags=re.I).strip()
                if item and not _PROJECT_HEADER_RX.fullmatch(item) and not re.match(r"^(?:technologies|tech\s*stack|tools)\s*:", item, re.I):
                    project_titles.append(item)
            if len(project_titles) >= 6:
                break

    if project_titles:
        return list(dict.fromkeys(project_titles))[:6]
    if project_bullets:
        return list(dict.fromkeys(project_bullets))[:6]

    inline_projects = []
    for raw in lines:
        m_inline = _PROJECT_HEADER_RX.match(raw)
        if m_inline and m_inline.group(1).strip() and ":" in raw:
            inline_projects.append(m_inline.group(1).strip())
        elif re.search(r"\bproject\b", raw, re.I) and len(raw.split()) >= 3:
            cleaned = re.sub(r"^(?:projects?\s*[:\-–—]\s*)", "", raw, flags=re.I).strip()
            if cleaned:
                inline_projects.append(cleaned)
    return list(dict.fromkeys(inline_projects))[:5]


def _extract_education_lines(text, low_text):
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    sec_lines = []
    in_edu = False
    for raw in lines:
        m_hdr = _EDU_HEADER_RX.match(raw)
        if m_hdr and len(raw.split()) <= 5 and not m_hdr.group(1).strip():
            in_edu = True
            continue
        if in_edu:
            if (_SECTION_BREAK_RX.match(raw) or _PROJECT_HEADER_RX.match(raw)) and len(raw.split()) <= 6:
                in_edu = False
                continue
            sec_lines.append(raw)
            if len(sec_lines) >= 4:
                break
        elif m_hdr and m_hdr.group(1).strip():
            sec_lines.append(m_hdr.group(1).strip())
    if sec_lines:
        return sec_lines
    return [q.upper() for q in _DISPLAY_DEGREE_TERMS if _word_present(q, low_text)]


_MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_DATE_RANGE_RX = re.compile(
    r"(?:(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s*[\s,./-]*)?((?:19|20)\d{2})\s*(?:-|–|—|\bto\b)\s*(?:(present|current|now|till\s*date)|(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s*[\s,./-]*)?((?:19|20)\d{2})?",
    re.I,
)


def _estimate_years_from_dates(text):
    """Calculate merged work duration in years from employment date ranges, ignoring Education lines."""
    now = datetime.date.today()
    cur_ym = now.year * 12 + now.month
    intervals = []
    in_edu = False
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if _EDU_HEADER_RX.match(line) and len(line.split()) <= 5:
            in_edu = True
            continue
        if in_edu and _SECTION_BREAK_RX.match(line) and len(line.split()) <= 6:
            in_edu = False
        if in_edu or re.search(r"\b(b\.?tech|m\.?tech|b\.?e|bachelor|master|university|college|school|bca|mca|b\.?sc|m\.?sc|mba|b\.?com)\b", line, re.I):
            continue
        for m in _DATE_RANGE_RX.finditer(line):
            m1, y1, pres, m2, y2 = m.groups()
            if not y1 or (not pres and not y2):
                continue
            sy = int(y1)
            sm = _MONTH_MAP.get((m1 or "").lower(), 1)
            if pres:
                ey, em = now.year, now.month
            else:
                ey = int(y2)
                em = _MONTH_MAP.get((m2 or "").lower(), 12 if not m1 else 1)
            s_ym = sy * 12 + sm
            e_ym = min(cur_ym, ey * 12 + em)
            if 1970 <= sy <= now.year and e_ym > s_ym and (e_ym - s_ym) <= 45 * 12:
                intervals.append((s_ym, e_ym))
    if not intervals:
        return None
    intervals.sort()
    merged = [intervals[0]]
    for s_ym, e_ym in intervals[1:]:
        ps, pe = merged[-1]
        if s_ym <= pe:
            merged[-1] = (ps, max(pe, e_ym))
        else:
            merged.append((s_ym, e_ym))
    total_months = sum(e - s for s, e in merged)
    return round(total_months / 12.0, 1)


def _extract_years_experience(text, low):
    cleaned_low = re.sub(r"\([^)]*(?:hobby|academic|college|course|personal|self[- ]taught)[^)]*\)", " ", low)
    # Ignore explicit hobby/academic duration lines when scanning for "X years"
    non_hobby_lines = [
        l for l in cleaned_low.splitlines()
        if not re.search(r"\b(hobby|self[- ]taught|academic project|college project|coursework)\b", l)
    ]
    exp_blob = "\n".join(non_hobby_lines)
    m_exp = re.search(r"(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\s*(?:of)?\s*(?:work|professional|industry|relevant)?\s*(?:experience|exp)?", exp_blob)
    if m_exp:
        return float(m_exp.group(1))
    date_yrs = _estimate_years_from_dates(text)
    if date_yrs is not None:
        return date_yrs
    if re.search(r"\b(fresher|intern|internship|entry[- ]level)\b", low):
        return 0.0
    return None


def _normalize_common_aliases(skills, text, low):
    if _word_present("rca", low) and "root cause analysis" not in skills:
        skills.append("root cause analysis")
    if (_word_present("sla", low) or _word_present("slas", low)) and "sla management" not in skills:
        skills.append("sla management")
    if _word_present("rest apis", low) and "rest api" not in skills:
        skills.append("rest api")
    if (_word_present("ticket triage", low) or _word_present("triage", low)) and "troubleshooting" not in skills:
        skills.append("troubleshooting")
    if (_word_present("escalations", low) or _word_present("escalation", low)) and "incident management" not in skills:
        skills.append("incident management")
    if _word_present("ec2", low) or _word_present("s3", low) or _word_present("rds", low):
        if "aws" not in skills:
            skills.append("aws")
    if re.search(r"(?:^|[,/(\s])Go(?=[,/)\s]|$)", text or "") and "golang" not in skills:
        skills.append("golang")
    return skills


def parse_resume_comprehensive(resume_text):
    """Extract only facts explicitly present in the candidate's resume."""
    text = resume_text or ""
    low = text.lower()

    skills = _normalize_common_aliases([s for s in CANONICAL_SKILLS if _word_present(s, low)], text, low)

    tools = [t for t in CANONICAL_TOOLS if _word_present(t, low)]
    # Remove any overlap so a term is not double-counted in both skills and tools
    skills = [s for s in skills if s not in tools]

    years_exp = _extract_years_experience(text, low)

    qualifications = [q for q in QUALIFICATION_TERMS if _word_present(q, low)]
    certifications = [c for c in CERTIFICATION_TERMS if _word_present(c, low)]

    responsibilities = []
    for resp_key, cues in RESPONSIBILITY_PATTERNS.items():
        if any(c in low for c in cues):
            responsibilities.append(resp_key)

    projects = _extract_projects(text)
    education_details = _extract_education_lines(text, low)

    return {
        "raw_text_length": len(text.strip()),
        "skills": list(dict.fromkeys(skills)),
        "tools": list(dict.fromkeys(tools)),
        "years_exp": years_exp,
        "qualifications": list(dict.fromkeys(qualifications)),
        "education_details": list(dict.fromkeys(education_details)),
        "certifications": list(dict.fromkeys(certifications)),
        "responsibilities": responsibilities,
        "projects": projects,
    }


def parse_job_description(job):
    """Extract structured requirements from a job posting, separating mandatory vs preferred."""
    title = job.get("title", "")
    jd_full = job.get("jd_full") or job.get("jd_snippet") or job.get("pitch") or ""
    low = f"{title}\n{jd_full}".lower()

    # Split into mandatory vs preferred sections when headings/cues exist
    pref_split = re.split(
        r"\b(preferred|nice to have|good to have|bonus|optional|plus|desired)\b[:\s-]*",
        low,
        maxsplit=1,
    )
    mandatory_text = pref_split[0]
    preferred_text = pref_split[2] if len(pref_split) > 2 else ""

    explicit_skills = [s.lower() for s in (job.get("skills") or job.get("core_skills") or [])]

    req_skills = [s for s in CANONICAL_SKILLS if _word_present(s, mandatory_text)]
    for es in explicit_skills:
        if es not in CANONICAL_TOOLS and es not in req_skills and not _word_present(es, preferred_text):
            req_skills.append(es)

    pref_skills = [s for s in CANONICAL_SKILLS if _word_present(s, preferred_text) and s not in req_skills]

    req_tools = [t for t in CANONICAL_TOOLS if _word_present(t, mandatory_text) or (t in explicit_skills and t not in preferred_text)]
    pref_tools = [t for t in CANONICAL_TOOLS if _word_present(t, preferred_text) and t not in req_tools]

    # Ensure zero overlap between req_skills and req_tools
    req_skills = [s for s in req_skills if s not in req_tools]

    # Experience & seniority
    min_years = None
    exp_str = job.get("recommended_exp", "")
    m_exp = re.search(r"(\d+(?:\.\d+)?)", exp_str or "")
    if m_exp:
        min_years = float(m_exp.group(1))
    else:
        m_jd_exp = re.search(r"(\d+(?:\.\d+)?)\s*\+?\s*(?:[-–to]+\s*\d+\s*)?(?:years?|yrs?)", low)
        if m_jd_exp:
            min_years = float(m_jd_exp.group(1))
        elif re.search(r"\b(intern|internship|fresher|entry[- ]level|trainee)\b", low):
            min_years = 0.0

    seniority = "mid"
    t_low = title.lower()
    if any(k in t_low for k in ["senior", "sr.", "sr ", "staff", "lead", "principal", "architect", "manager", "vp", "vice president"]) or re.search(r"\b(iii|iv|v|l[5-7])\b", t_low):
        seniority = "senior"
        if min_years is None:
            min_years = 5.0
    elif any(k in t_low for k in ["junior", "jr.", "associate", "fresher", "intern", "trainee", "entry", "new grad", "graduate"]):
        seniority = "junior"

    req_quals = [q for q in QUALIFICATION_TERMS if _word_present(q, low)]
    req_certs = [c for c in CERTIFICATION_TERMS if _word_present(c, low)]

    req_resps = []
    for resp_key, cues in RESPONSIBILITY_PATTERNS.items():
        if any(c in low for c in cues):
            req_resps.append(resp_key)

    has_sufficient_jd = (len(req_skills) + len(req_tools) + len(req_resps)) >= 2

    return {
        "title": title,
        "required_skills": list(dict.fromkeys(req_skills)),
        "preferred_skills": list(dict.fromkeys(pref_skills + pref_tools)),
        "required_tools": list(dict.fromkeys(req_tools)),
        "min_years": min_years,
        "seniority": seniority,
        "required_qualifications": req_quals,
        "preferred_certifications": req_certs,
        "responsibilities": req_resps,
        "has_sufficient_jd": has_sufficient_jd,
    }


def _best_match_ratio(target, candidate_pool):
    """Return (ratio, match_label) using exact match first, then semantic equivalents."""
    if target in candidate_pool:
        return 1.0, f"{target} (exact)"
    for cand in candidate_pool:
        if target in cand or cand in target:
            return 0.85, f"{target} (~{cand})"
    for eq_term, credit in SEMANTIC_EQUIVALENTS.get(target, []):
        if eq_term in candidate_pool:
            return credit, f"{target} (transferable: {eq_term})"
    return 0.0, None


def evaluate_ats_compatibility(resume_profile, job, weights=None):
    """
    Evaluate candidate resume against a single job posting using 6 weighted criteria.
    Returns a transparent, explainable breakdown without inflating or fabricating data.
    """
    w = weights or DEFAULT_ATS_WEIGHTS
    jd = parse_job_description(job)

    cand_all_skills = set(resume_profile.get("skills", []))
    cand_tools = set(resume_profile.get("tools", []))
    cand_combined = cand_all_skills | cand_tools

    # 1. Required Skills Match (30%)
    req_skills = jd["required_skills"]
    matched_req_details = []
    missing_mandatory = []
    if req_skills:
        skill_pts = 0.0
        for rs in req_skills:
            ratio, label = _best_match_ratio(rs, cand_combined)
            if ratio > 0:
                skill_pts += ratio
                matched_req_details.append(label)
            else:
                missing_mandatory.append(rs)
        req_skills_score = round((skill_pts / len(req_skills)) * 100)
    else:
        req_skills_score = 35 if cand_combined else 0

    # 2. Relevant Work Experience (25%)
    cand_yrs = resume_profile.get("years_exp")
    req_min = jd["min_years"]
    if cand_yrs is None:
        exp_score = 20
        exp_note = "Years of experience not found in resume"
    elif req_min is None:
        exp_score = 65
        exp_note = f"{cand_yrs:g} yrs in resume (job min years unspecified)"
    elif cand_yrs >= req_min:
        if jd["seniority"] == "senior" and cand_yrs < 4:
            exp_score = 65
            exp_note = f"{cand_yrs:g} yrs vs senior-level role"
        else:
            exp_score = 95 if cand_yrs <= req_min + 5 else 85
            exp_note = f"{cand_yrs:g} yrs meets {req_min:g}+ yrs required"
    elif req_min > 0:
        exp_score = max(15, round((cand_yrs / req_min) * 85))
        exp_note = f"{cand_yrs:g} yrs vs {req_min:g}+ yrs required (gap)"
    else:
        exp_score = 90
        exp_note = "Entry-level experience aligned"

    # 3. Job Responsibilities Match (20%)
    jd_resps = jd["responsibilities"]
    cand_resps = set(resume_profile.get("responsibilities", []))
    if jd_resps:
        matched_resp = [r for r in jd_resps if r in cand_resps]
        resp_score = round((len(matched_resp) / len(jd_resps)) * 100)
        resp_note = f"{len(matched_resp)}/{len(jd_resps)} responsibility areas matched"
    else:
        resp_score = 35 if cand_resps else 15
        resp_note = "Limited responsibility detail in job posting"

    # 4. Technical Tools & Technologies (10%)
    req_tools = jd["required_tools"]
    matched_tools_details = []
    missing_tools = []
    if req_tools:
        tool_pts = 0.0
        for rt in req_tools:
            ratio, label = _best_match_ratio(rt, cand_combined)
            if ratio > 0:
                tool_pts += ratio
                matched_tools_details.append(label)
            else:
                missing_tools.append(rt)
        tools_score = round((tool_pts / len(req_tools)) * 100)
    else:
        tools_score = 55 if cand_tools else 25

    # 5. Educational Qualifications (10%)
    cand_quals = resume_profile.get("qualifications", [])
    req_quals = jd["required_qualifications"]
    matching_quals = []
    if not cand_quals:
        qual_score = 20
        qual_note = "Educational qualifications not found in resume"
    elif req_quals:
        matching_quals = [q for q in req_quals if q in cand_quals]
        if matching_quals:
            qual_score = 95
            qual_note = f"Matches {', '.join(matching_quals[:3])}"
        else:
            qual_score = 60
            qual_note = f"Resume lists {', '.join(cand_quals[:2])}"
    else:
        matching_quals = cand_quals[:2]
        qual_score = 80
        qual_note = f"Resume lists {', '.join(cand_quals[:2])}"

    # 6. Preferred Skills & Certifications (5%)
    pref_items = jd["preferred_skills"] + jd["preferred_certifications"]
    cand_certs = set(resume_profile.get("certifications", []))
    if pref_items:
        pref_hits = sum(1 for p in pref_items if _best_match_ratio(p, cand_combined | cand_certs)[0] > 0)
        pref_score = round((pref_hits / len(pref_items)) * 100)
    else:
        pref_score = 75 if cand_certs else 50

    raw_overall = (
        req_skills_score * w["required_skills"]
        + exp_score * w["experience"]
        + resp_score * w["responsibilities"]
        + tools_score * w["tools"]
        + qual_score * w["qualifications"]
        + pref_score * w["preferred_and_certs"]
    )

    # Penalty for missing critical mandatory requirements or zero technical overlap
    critical_missing = missing_mandatory + missing_tools
    total_critical = len(req_skills) + len(req_tools)
    if len(req_skills) >= 2 and len(missing_mandatory) == len(req_skills) and len(matched_tools_details) == 0:
        raw_overall = min(raw_overall, 35)
    elif total_critical > 0 and len(matched_req_details) == 0 and len(matched_tools_details) == 0:
        raw_overall = min(raw_overall, 32)
    elif total_critical == 0 and len(matched_resp if jd_resps else []) == 0:
        # Unknown stack / non-matching JD: avoid high inflated default from degree/years alone
        raw_overall = min(raw_overall, 38)
    elif total_critical > 0 and (len(critical_missing) / total_critical) > 0.5:
        raw_overall = max(10, raw_overall - min(8, len(critical_missing)))

    overall = max(0, min(99, round(raw_overall)))

    # Strengths & Gap Areas
    key_strengths = (matched_req_details + matched_tools_details)[:4]
    if exp_score >= 85 and cand_yrs is not None:
        key_strengths.append(exp_note)

    gap_areas = []
    if missing_mandatory:
        gap_areas.append(f"Missing required skills: {', '.join(missing_mandatory[:4])}")
    if missing_tools:
        gap_areas.append(f"Missing tools: {', '.join(missing_tools[:3])}")
    if exp_score < 60:
        gap_areas.append(exp_note)
    if not cand_quals:
        gap_areas.append("Educational qualification not found in resume")

    insufficient_data = (
        not jd["has_sufficient_jd"]
        or resume_profile.get("raw_text_length", 0) < 30
        or (len(cand_combined) == 0 and cand_yrs is None)
    )
    insufficient_warning = (
        "Insufficient data in resume or job description for a high-confidence estimate."
        if insufficient_data
        else ""
    )

    # Combined skills summary % (Required skills + tools weighted)
    combined_skills_pct = round((req_skills_score * 0.75) + (tools_score * 0.25))

    return {
        "overall": overall,
        "skills": {"score": combined_skills_pct, "note": f"Req skills {req_skills_score}%, Tools {tools_score}%"},
        "experience": {"score": exp_score, "note": exp_note},
        "responsibility": {"score": resp_score, "note": resp_note},
        "qualification": {"score": qual_score, "note": qual_note},
        "tools": {"score": tools_score, "note": f"{len(matched_tools_details)}/{len(req_tools) or 1} tools"},
        "preferred": {"score": pref_score, "note": "Preferred & certs"},
        "missing_mandatory_skills": critical_missing[:6],
        "matching_qualifications": matching_quals,
        "key_strengths": key_strengths[:4],
        "gap_areas": gap_areas[:4],
        "insufficient_data_warning": insufficient_warning,
        "disclaimer": "Estimated ATS compatibility based on your resume vs. this job posting — not an official employer ATS score.",
    }
