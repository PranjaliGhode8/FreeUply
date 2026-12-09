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
    "python", "java", "javascript", "typescript", "c++", "c#", "golang", "rust", "ruby", "php", "kotlin", "swift",
    "html", "css", "sass", "scss", "tailwind css", "bootstrap",
    "flutter", "react", "react native", "next.js", "vue.js", "angular", "svelte", "redux", "zustand", "jquery",
    "graphql", "responsive design", "web accessibility", "wcag", "cross-browser compatibility",
    "ui development", "frontend development", "web performance", "single page applications",
    "node.js", "express.js", "nestjs", "sql", "linux", "bash",
    "incident management", "root cause analysis", "sla management",
    "production support", "application support", "cloud support", "technical support",
    "troubleshooting", "monitoring", "log analysis", "sre", "devops",
    "ci/cd", "rest api", "microservices", "system design", "data structures", "algorithms",
    "machine learning", "generative ai", "rag", "prompt engineering", "vector search",
    "ui/ux design", "wireframing", "prototyping", "user research",
    "usability testing", "design systems", "visual design",
    "ai agents", "json", "agile", "scrum",
    "relational databases", "cloud infrastructure", "container orchestration",
    "automation scripting", "test automation", "cybersecurity", "network security", "penetration testing",
    "sales development", "outbound sales", "b2b sales", "account management",
    "recruiting", "talent acquisition", "human resources", "payroll", "accounting",
    "product management", "legal",
]

# Technical tools, platforms, and frameworks (kept separate from conceptual skills to avoid double-counting)
CANONICAL_TOOLS = [
    "aws", "azure", "gcp", "kubernetes", "docker", "rancher", "terraform",
    "ansible", "jenkins", "github actions", "gitlab ci", "grafana",
    "prometheus", "datadog", "opsgenie", "pagerduty", "servicenow", "zendesk", "jira",
    "splunk", "elk", "elasticsearch", "postgresql", "mysql", "mongodb", "redis", "kafka",
    "snowflake", "bigquery", "spark", "airflow", "tableau", "power bi", "faiss",
    "langchain", "llamaindex", "openai", "azure openai", "gemini", "chromadb", "pinecone", "streamlit", "pandas", "scikit-learn",
    "figma", "sketch", "adobe xd", "storybook", "webpack", "vite", "material ui",
    "jest", "cypress", "playwright", "selenium",
    "git", "github", "postman", "django", "fastapi", "flask",
    "spring boot", ".net",
    "salesforce", "hubspot", "llvm", "gcc",
]

# Universal supporting tools/skills that appear across many professions and must not override primary identity
UNIVERSAL_SUPPORTING_ITEMS = {
    "jira", "git", "github", "postman", "json", "agile", "scrum",
    "rest api", "sql", "troubleshooting",
}

# Conceptual responsibility patterns (action/duty phrases, not bare tool names)
RESPONSIBILITY_PATTERNS = {
    "frontend_ui_development": [
        "responsive design", "responsive ui", "ui component", "reusable component", "cross-browser",
        "web accessibility", "wcag", "pixel-perfect", "design-to-code", "user interface", "frontend architecture",
        "single page application", "dom manipulation", "state management", "web performance",
    ],
    "backend_api_development": [
        "restful api", "backend service", "api endpoint", "microservice architecture", "schema design",
        "high throughput", "low latency", "distributed system", "authentication",
    ],
    "incident_triage": ["incident management", "incident response", "triage", "p0", "p1", "on-call", "escalation", "sla"],
    "root_cause_debugging": ["root cause", "rca", "debug", "troubleshoot", "diagnos", "log analysis", "correlating"],
    "monitoring_reliability": ["monitoring", "alert", "telemetry", "observability", "uptime", "availability", "mttr", "runbook"],
    "automation_scripting": ["automat", "scripting", "reduce manual", "toil", "workflow"],
    "deployment_cicd": ["deploy", "ci/cd", "pipeline", "release", "autoscaling", "container lifecycle"],
    "api_db_investigation": ["database", "query", "stored procedure", "api integration", "microservice"],
    "ai_rag_building": ["rag", "retrieval", "vector", "embedding", "llm", "agentic", "prompt"],
    "ux_design_process": ["wireframe", "prototyping", "interactive prototype", "ui prototype", "ux prototype", "user research", "usability testing", "journey map", "component system", "case study"],
    "qa_test_engineering": ["test automation", "unit testing", "end-to-end test", "e2e test", "regression testing"],
    "gtm_and_sales_ops": ["quota attainment", "outbound prospecting", "cold outreach", "pipeline generation", "contract negotiation", "account management"],
}

# Semantic / equivalent / transferable groups (partial credit when exact term is absent)
# Format: canonical_term -> [(equivalent_term, credit_ratio), ...]
SEMANTIC_EQUIVALENTS = {
    "html": [("ui development", 0.75), ("frontend development", 0.70)],
    "css": [("sass", 0.85), ("scss", 0.85), ("tailwind css", 0.80), ("bootstrap", 0.75), ("responsive design", 0.75)],
    "tailwind css": [("css", 0.75), ("bootstrap", 0.70), ("sass", 0.70)],
    "sass": [("scss", 0.95), ("css", 0.80)],
    "react": [("next.js", 0.85), ("vue.js", 0.65), ("angular", 0.60), ("javascript", 0.65)],
    "next.js": [("react", 0.80), ("typescript", 0.60)],
    "vue.js": [("react", 0.65), ("angular", 0.60), ("javascript", 0.65)],
    "angular": [("typescript", 0.70), ("react", 0.60), ("vue.js", 0.60)],
    "typescript": [("javascript", 0.75)],
    "javascript": [("typescript", 0.85)],
    "redux": [("zustand", 0.80), ("react", 0.65)],
    "webpack": [("vite", 0.85)],
    "vite": [("webpack", 0.80)],
    "cypress": [("playwright", 0.85), ("selenium", 0.75), ("jest", 0.65)],
    "playwright": [("cypress", 0.85), ("selenium", 0.75)],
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
    if (_word_present("html5", low) or _word_present("html", low)) and "html" not in skills:
        skills.append("html")
    if (_word_present("css3", low) or _word_present("css", low)) and "css" not in skills:
        skills.append("css")
    if (_word_present("reactjs", low) or _word_present("react.js", low)) and "react" not in skills:
        skills.append("react")
    if (_word_present("nextjs", low) or _word_present("next js", low)) and "next.js" not in skills:
        skills.append("next.js")
    if (_word_present("vuejs", low) or _word_present("vue", low)) and "vue.js" not in skills:
        skills.append("vue.js")
    if _word_present("angularjs", low) and "angular" not in skills:
        skills.append("angular")
    if (_word_present("tailwindcss", low) or _word_present("tailwind", low)) and "tailwind css" not in skills:
        skills.append("tailwind css")
    if (_word_present("nodejs", low) or _word_present("node js", low)) and "node.js" not in skills:
        skills.append("node.js")
    if (_word_present("front-end", low) or _word_present("frontend", low)) and "frontend development" not in skills:
        skills.append("frontend development")
    if (_word_present("ui developer", low) or _word_present("ui engineer", low) or _word_present("ui development", low)) and "ui development" not in skills:
        skills.append("ui development")
    if (_word_present("a11y", low) or _word_present("accessibility", low)) and "web accessibility" not in skills:
        skills.append("web accessibility")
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


_ROLE_TITLE_PATTERNS = re.compile(
    r"\b("
    r"(?:senior|sr\.?|junior|jr\.?|lead|principal|staff|associate|assistant|intern)?\s*"
    r"(?:"
    r"ui(?:/ux)?\s+(?:developer|engineer|designer)|"
    r"ux(?:/ui)?\s+(?:designer|researcher|engineer)|"
    r"front[- ]?end\s+(?:developer|engineer|architect)|"
    r"back[- ]?end\s+(?:developer|engineer|architect)|"
    r"full[- ]?stack\s+(?:developer|engineer)|"
    r"react(?:\.js)?\s+(?:developer|engineer)|"
    r"angular\s+(?:developer|engineer)|"
    r"vue(?:\.js)?\s+(?:developer|engineer)|"
    r"web\s+(?:developer|engineer|designer)|"
    r"software\s+(?:development\s+)?(?:engineer|developer)|"
    r"python\s+(?:developer|engineer)|"
    r"java\s+(?:developer|engineer)|"
    r"golang\s+(?:developer|engineer)|"
    r"node(?:\.js)?\s+(?:developer|engineer)|"
    r"mobile\s+(?:app\s+)?(?:developer|engineer)|"
    r"android\s+(?:developer|engineer)|"
    r"ios\s+(?:developer|engineer)|"
    r"product\s+support\s+(?:engineer|specialist|analyst)|"
    r"technical\s+support\s+(?:engineer|specialist|analyst)|"
    r"application\s+support\s+(?:engineer|analyst)|"
    r"production\s+support\s+(?:engineer|analyst)|"
    r"cloud\s+support\s+(?:engineer|associate)|"
    r"l[123]\s+support\s+engineer|"
    r"customer\s+success\s+(?:engineer|manager)|"
    r"solutions?\s+(?:engineer|architect)|"
    r"implementation\s+(?:support\s+)?(?:engineer|specialist)|"
    r"technical\s+operations\s+engineer|"
    r"devops\s+(?:engineer|specialist|architect)|"
    r"site\s+reliability\s+engineer|sre|"
    r"cloud\s+(?:infrastructure\s+)?(?:engineer|architect)|"
    r"platform\s+engineer|systems?\s+engineer|"
    r"qa\s+(?:automation\s+)?(?:engineer|analyst)|sdet|test\s+automation\s+engineer|quality\s+engineer|"
    r"data\s+(?:analyst|engineer|scientist)|business\s+analyst|"
    r"machine\s+learning\s+engineer|ml\s+engineer|ai\s+engineer|generative\s+ai\s+engineer|"
    r"product\s+(?:designer|manager)|cybersecurity\s+(?:analyst|engineer)|security\s+engineer"
    r")"
    r")\b",
    re.I,
)

_INDIAN_CITY_STATE = {
    "pune": ("Pune", "Maharashtra", "Pune"),
    "mumbai": ("Mumbai", "Maharashtra", "Mumbai"),
    "navi mumbai": ("Navi Mumbai", "Maharashtra", "Mumbai"),
    "thane": ("Thane", "Maharashtra", "Mumbai"),
    "nagpur": ("Nagpur", "Maharashtra", "Nagpur"),
    "nashik": ("Nashik", "Maharashtra", "India"),
    "bengaluru": ("Bengaluru", "Karnataka", "Bengaluru"),
    "bangalore": ("Bengaluru", "Karnataka", "Bengaluru"),
    "hyderabad": ("Hyderabad", "Telangana", "Hyderabad"),
    "chennai": ("Chennai", "Tamil Nadu", "Chennai"),
    "noida": ("Noida", "Uttar Pradesh", "Delhi NCR"),
    "gurugram": ("Gurugram", "Haryana", "Delhi NCR"),
    "gurgaon": ("Gurugram", "Haryana", "Delhi NCR"),
    "new delhi": ("New Delhi", "Delhi", "Delhi NCR"),
    "delhi": ("Delhi", "Delhi", "Delhi NCR"),
    "kolkata": ("Kolkata", "West Bengal", "India"),
    "ahmedabad": ("Ahmedabad", "Gujarat", "India"),
    "indore": ("Indore", "Madhya Pradesh", "India"),
    "jaipur": ("Jaipur", "Rajasthan", "India"),
    "kochi": ("Kochi", "Kerala", "India"),
    "coimbatore": ("Coimbatore", "Tamil Nadu", "India"),
    "chandigarh": ("Chandigarh", "Chandigarh", "India"),
}

_FOREIGN_RESTRICTION_RX = re.compile(
    r"\b("
    r"united\s+states|u\.s\.a\.?|u\.s\.?\s+only|us[- ]only|usa\b|north\s+america|"
    r"(?:us|u\.?s\.?)\s*[-–—,/]\s*remote|remote\s*[-–—,(/]\s*(?:us|u\.?s\.?)|(?:us|u\.?s\.?)\s+(?:based|remote)|"
    r"canada\b|toronto|vancouver|montreal|"
    r"united\s+kingdom|\buk\b|uk[- ]only|london|manchester|edinburgh|"
    r"europe\b|eu[- ]only|emea\b|germany|berlin|munich|france|paris|netherlands|amsterdam|ireland|dublin|spain|madrid|barcelona|poland|warsaw|sweden|stockholm|switzerland|zurich|"
    r"australia\b|sydney|melbourne|brisbane|new\s+zealand|"
    r"latam\b|latin\s+america|brazil|mexico|argentina|colombia|"
    r"japan\b|tokyo|south\s+korea|seoul|singapore\b"
    r")\b",
    re.I,
)

_US_STATE_CITY_RX = re.compile(
    r"(?i:\b("
    r"san\s+francisco|new\s+york|nyc\b|seattle|austin|boston|chicago|los\s+angeles|denver|atlanta|miami|dallas|"
    r"california|texas|washington,\s*dc|new\s+jersey|massachusetts|illinois|colorado|virginia"
    r")\b)"
    r"|(?:,\s*(?:CA|NY|TX|WA|MA|IL|CO|GA|FL|VA|PA|OH|NC|MI|NJ|OR|AZ)\b)",
)


def extract_job_titles_from_resume(text):
    """Extract primary professional identity and historical job titles in priority order."""
    raw = text or ""
    lines = [l.strip() for l in raw.splitlines() if l.strip()]
    header_titles = []
    exp_titles = []
    other_titles = []

    in_exp = False
    in_edu_or_proj = False

    for idx, line in enumerate(lines):
        low_line = line.lower()
        if re.match(r"^(?:work\s+experience|professional\s+experience|experience|employment(?:\s+history)?)\b", low_line) and len(line.split()) <= 5:
            in_exp = True
            in_edu_or_proj = False
            continue
        if (_EDU_HEADER_RX.match(line) or _PROJECT_HEADER_RX.match(line)) and len(line.split()) <= 5:
            in_exp = False
            in_edu_or_proj = True
            continue
        if _SECTION_BREAK_RX.match(line) and len(line.split()) <= 5 and not re.match(r"^(?:summary|professional\s+summary|profile|objective)\b", low_line):
            in_exp = False

        if in_edu_or_proj:
            continue

        # Also recognize "as a UI Developer" / "working as Frontend Engineer" in summary sentences
        for m in _ROLE_TITLE_PATTERNS.finditer(line):
            cand = re.sub(r"\s+", " ", m.group(1)).strip()
            # Normalize casing cleanly while preserving acronyms like UI, UX, QA, SRE, SDET, AI, ML, L2
            words = []
            for w in cand.split():
                up = w.upper().rstrip(".")
                if up in ("UI", "UX", "UI/UX", "UX/UI", "QA", "SRE", "SDET", "AI", "ML", "L1", "L2", "L3", "IOS"):
                    words.append("iOS" if up == "IOS" else up)
                elif up == "DEVOPS":
                    words.append("DevOps")
                else:
                    words.append(w.capitalize())
            norm_title = " ".join(words)
            if idx < 10:
                header_titles.append(norm_title)
            elif in_exp:
                exp_titles.append(norm_title)
            else:
                other_titles.append(norm_title)

    ordered = list(dict.fromkeys(header_titles + exp_titles + other_titles))
    primary_title = ordered[0] if ordered else ""
    return primary_title, ordered[:6]


def infer_primary_domain(primary_title, previous_titles, skills, tools, responsibilities):
    """Determine primary professional domain weighting Primary Title + Core Stack >> Secondary Tools."""
    domain_scores = {
        "frontend_ui": 0.0,
        "backend_software": 0.0,
        "fullstack": 0.0,
        "support_ops": 0.0,
        "devops_cloud": 0.0,
        "ai_ml": 0.0,
        "data_analytics": 0.0,
        "qa_testing": 0.0,
        "ui_ux_design": 0.0,
    }
    titles_Check = [primary_title] + list(previous_titles or [])
    for idx, t in enumerate(titles_Check):
        tl = (t or "").lower()
        if not tl:
            continue
        w = 6.0 if idx == 0 else 3.0
        if re.search(r"\b(ui\s+developer|ui\s+engineer|front[- ]?end|react|angular|vue|web\s+developer)\b", tl):
            domain_scores["frontend_ui"] += w
        if re.search(r"\bfull[- ]?stack\b", tl):
            domain_scores["fullstack"] += w
            domain_scores["frontend_ui"] += w * 0.45
            domain_scores["backend_software"] += w * 0.45
        if re.search(r"\b(back[- ]?end|python\s+developer|java\s+developer|golang|node|software\s+engineer|software\s+developer)\b", tl):
            domain_scores["backend_software"] += w
        if re.search(r"\b(support|customer\s+success|implementation|escalation|technical\s+operations)\b", tl):
            domain_scores["support_ops"] += w
        if re.search(r"\b(devops|site\s+reliability|sre|cloud\s+engineer|platform\s+engineer|infrastructure|systems?\s+engineer)\b", tl):
            domain_scores["devops_cloud"] += w
        if re.search(r"\b(ai\s+engineer|machine\s+learning|ml\s+engineer|generative\s+ai|data\s+scientist)\b", tl):
            domain_scores["ai_ml"] += w
        if re.search(r"\b(data\s+analyst|data\s+engineer|business\s+analyst)\b", tl):
            domain_scores["data_analytics"] += w
        if re.search(r"\b(qa\b|sdet|test\s+automation|quality\s+engineer)\b", tl):
            domain_scores["qa_testing"] += w
        if re.search(r"\b(ui/ux\s+designer|ux\s+designer|product\s+designer|ux\s+researcher|web\s+designer)\b", tl):
            domain_scores["ui_ux_design"] += w

    pool = set(skills or []) | set(tools or [])
    frontend_core = {"html", "css", "sass", "scss", "tailwind css", "bootstrap", "react", "next.js", "vue.js", "angular", "svelte", "redux", "zustand", "webpack", "vite", "storybook", "responsive design", "web accessibility", "wcag", "ui development", "frontend development"}
    backend_core = {"java", "spring boot", "golang", "rust", "c#", ".net", "django", "fastapi", "flask", "express.js", "nestjs", "microservices", "kafka", "redis", "mongodb"}
    support_core = {"production support", "application support", "technical support", "cloud support", "incident management", "sla management", "root cause analysis", "servicenow", "zendesk", "opsgenie", "pagerduty", "log analysis"}
    devops_core = {"devops", "sre", "kubernetes", "docker", "terraform", "ansible", "jenkins", "github actions", "gitlab ci", "aws", "azure", "gcp", "prometheus", "grafana", "rancher"}
    ai_core = {"generative ai", "rag", "langchain", "llamaindex", "faiss", "vector search", "prompt engineering", "machine learning", "openai", "scikit-learn"}
    design_core = {"ui/ux design", "wireframing", "prototyping", "user research", "usability testing", "design systems", "visual design", "figma", "sketch", "adobe xd"}
    qa_core = {"test automation", "selenium", "cypress", "playwright", "jest"}
    data_core = {"snowflake", "bigquery", "spark", "airflow", "tableau", "power bi", "pandas"}

    domain_scores["frontend_ui"] += len(pool & frontend_core) * 1.6 + (1.5 if "javascript" in pool or "typescript" in pool else 0.0)
    domain_scores["backend_software"] += len(pool & backend_core) * 1.6 + (1.2 if "python" in pool or "node.js" in pool else 0.0)
    domain_scores["support_ops"] += len(pool & support_core) * 1.6
    domain_scores["devops_cloud"] += len(pool & devops_core) * 1.5
    domain_scores["ai_ml"] += len(pool & ai_core) * 1.6
    domain_scores["ui_ux_design"] += len(pool & design_core) * 1.6
    domain_scores["qa_testing"] += len(pool & qa_core) * 1.6
    domain_scores["data_analytics"] += len(pool & data_core) * 1.6 + (0.8 if "sql" in pool else 0.0)

    if "frontend_ui_development" in (responsibilities or []):
        domain_scores["frontend_ui"] += 2.2
    if "backend_api_development" in (responsibilities or []):
        domain_scores["backend_software"] += 2.0
    if "incident_triage" in (responsibilities or []):
        domain_scores["support_ops"] += 2.0

    best_domain, best_val = max(domain_scores.items(), key=lambda kv: kv[1])
    return best_domain if best_val > 0 else "general"


def classify_core_vs_secondary(skills, tools, primary_domain):
    """Separate domain-defining core skills from secondary/supporting tools."""
    all_items = list(dict.fromkeys(list(skills or []) + list(tools or [])))
    domain_intrinsic_overrides = {
        "support_ops": {"sql", "rest api", "troubleshooting", "linux", "monitoring"},
        "backend_software": {"sql", "rest api"},
        "fullstack": {"sql", "rest api"},
        "data_analytics": {"sql"},
        "devops_cloud": {"linux", "monitoring", "git", "github"},
        "qa_testing": {"rest api", "postman", "jira"},
    }
    keep_as_core = domain_intrinsic_overrides.get(primary_domain, set())

    core_skills = []
    secondary_skills = []
    for item in all_items:
        if item in UNIVERSAL_SUPPORTING_ITEMS and item not in keep_as_core:
            secondary_skills.append(item)
        elif item in ("jira", "git", "github", "postman", "agile", "scrum", "json") and item not in keep_as_core:
            secondary_skills.append(item)
        else:
            core_skills.append(item)

    # If the resume ONLY listed universal items, keep them in core so it's never empty
    if not core_skills and secondary_skills:
        core_skills = secondary_skills[:]
        secondary_skills = []
    return core_skills, secondary_skills


def extract_applicant_location(text):
    """
    Detect applicant's current location, explicit preferred locations, and remote/relocation
    signals without fabricating missing information or confusing university lines with current residence.
    """
    raw = text or ""
    lines = [l.strip() for l in raw.splitlines() if l.strip()]
    preferred_locs = []
    open_to_remote = None
    open_to_relocation = None

    for line in lines:
        ll = line.lower()
        m_pref = re.search(r"(?:preferred\s+locations?|location\s+preference|looking\s+for\s+roles?\s+in)\s*[:\-–]\s*([^\n|]+)", line, re.I)
        if m_pref:
            for part in re.split(r"[,;/]+", m_pref.group(1)):
                p = part.strip()
                if 2 <= len(p) <= 35:
                    preferred_locs.append(p)
        if re.search(r"\b(open\s+to\s+remote|remote\s+preferred|seeking\s+remote)\b", ll):
            open_to_remote = True
        if re.search(r"\b(open\s+to\s+relocat|willing\s+to\s+relocat)\b", ll):
            open_to_relocation = True
        elif re.search(r"\b(not\s+open\s+to\s+relocat|cannot\s+relocat)\b", ll):
            open_to_relocation = False

    # Scan header/contact lines first (top 12 lines, excluding education institution lines), then explicit Location: lines
    candidate_lines = []
    for idx, line in enumerate(lines):
        if re.search(r"\b(location|address|based\s+in|residing\s+in|city)\s*[:\-–]", line, re.I):
            candidate_lines.insert(0, line)
        elif idx < 12 and not re.search(r"\b(university|college|institute|school|b\.?tech|b\.?e|bachelor|master)\b", line, re.I):
            candidate_lines.append(line)

    # 1. Check Indian cities
    for line in candidate_lines:
        ll = line.lower()
        for city_key, (city_disp, state_disp, filter_val) in _INDIAN_CITY_STATE.items():
            if _word_present(city_key, ll):
                return {
                    "city": city_disp,
                    "state": state_disp,
                    "country": "India",
                    "display": f"{city_disp}, {state_disp}, India",
                    "filter_value": filter_val,
                    "preferred_locations": preferred_locs or [city_disp, "India", "Remote (India)"],
                    "open_to_remote": open_to_remote,
                    "open_to_relocation": open_to_relocation,
                }
        if _word_present("india", ll):
            return {
                "city": "",
                "state": "",
                "country": "India",
                "display": "India",
                "filter_value": "India",
                "preferred_locations": preferred_locs or ["India", "Remote (India)"],
                "open_to_remote": open_to_remote,
                "open_to_relocation": open_to_relocation,
            }

    # 2. Check common international countries in header
    intl_checks = [
        ("united states", "United States"), ("usa", "United States"),
        ("united kingdom", "United Kingdom"), ("london", "United Kingdom"),
        ("canada", "Canada"), ("germany", "Germany"), ("australia", "Australia"), ("singapore", "Singapore"),
    ]
    for line in candidate_lines:
        ll = line.lower()
        for token, country_name in intl_checks:
            if _word_present(token, ll):
                return {
                    "city": token.title() if token == "london" else "",
                    "state": "",
                    "country": country_name,
                    "display": f"London, {country_name}" if token == "london" else country_name,
                    "filter_value": "all",
                    "preferred_locations": preferred_locs or [country_name],
                    "open_to_remote": open_to_remote,
                    "open_to_relocation": open_to_relocation,
                }

    # 3. Fallback: scan non-education lines in rest of resume for Indian city + India/PIN/+91 signal
    has_india_cue = bool(re.search(r"(?:\+91[\s-]?\d{5}|\b(?:india|maharashtra|karnataka|telangana|tamil\s+nadu)\b)", raw, re.I))
    if has_india_cue:
        in_edu = False
        for line in lines:
            if _EDU_HEADER_RX.match(line) and len(line.split()) <= 5:
                in_edu = True
                continue
            if in_edu and _SECTION_BREAK_RX.match(line) and len(line.split()) <= 6:
                in_edu = False
            if in_edu:
                continue
            ll = line.lower()
            for city_key, (city_disp, state_disp, filter_val) in _INDIAN_CITY_STATE.items():
                if _word_present(city_key, ll):
                    return {
                        "city": city_disp,
                        "state": state_disp,
                        "country": "India",
                        "display": f"{city_disp}, {state_disp}, India",
                        "filter_value": filter_val,
                        "preferred_locations": preferred_locs or [city_disp, "India", "Remote (India)"],
                        "open_to_remote": open_to_remote,
                        "open_to_relocation": open_to_relocation,
                    }
        return {
            "city": "",
            "state": "",
            "country": "India",
            "display": "India",
            "filter_value": "India",
            "preferred_locations": preferred_locs or ["India", "Remote (India)"],
            "open_to_remote": open_to_remote,
            "open_to_relocation": open_to_relocation,
        }

    return {
        "city": "",
        "state": "",
        "country": "",
        "display": "",
        "filter_value": "all",
        "preferred_locations": preferred_locs,
        "open_to_remote": open_to_remote,
        "open_to_relocation": open_to_relocation,
    }


def is_job_geo_eligible(job, location_filter="all", applicant_country=""):
    """
    Return (eligible: bool, geo_priority: int) where geo_priority:
      0 = Exact preferred city match (e.g. Pune)
      1 = Same country / domestic match (e.g. Bengaluru / India)
      2 = Globally / domestically eligible Remote (not restricted to a foreign country)
      3 = Other / Global (only when location_filter == 'all' and no domestic restriction applies)
    """
    loc_raw = f"{job.get('location') or ''} {' '.join(job.get('alternate_locations') or [])}".strip()
    work_raw = f"{job.get('work_mode') or ''}".strip()
    jd_head = (job.get("jd_snippet") or job.get("pitch") or "")[:300]
    loc_low = loc_raw.lower()
    combined_loc = f"{loc_raw} {work_raw}".lower()

    india_tokens = (
        "india", "pune", "bengaluru", "bangalore", "mumbai", "navi mumbai", "thane",
        "nagpur", "hyderabad", "delhi", "ncr", "chennai", "noida", "gurugram", "gurgaon",
        "kolkata", "ahmedabad", "kochi", "indore", "jaipur", "coimbatore", "chandigarh",
        "maharashtra", "karnataka",
    )
    has_india_loc = any(tok in loc_low for tok in india_tokens)
    has_global_cue = bool(re.search(r"\b(worldwide|global|anywhere|apac|asia)\b", loc_low))
    has_foreign_restriction = bool(
        (_FOREIGN_RESTRICTION_RX.search(loc_raw) or _US_STATE_CITY_RX.search(loc_raw))
        and not has_india_loc
        and not has_global_cue
    )
    if not has_foreign_restriction and re.search(r"\b(must\s+reside\s+in\s+the\s+u\.?s\.?|us\s+citizens?\s+only|authorized\s+to\s+work\s+in\s+the\s+united\s+states)\b", jd_head, re.I):
        if not has_india_loc:
            has_foreign_restriction = True

    is_remote = any(k in combined_loc for k in ("remote", "anywhere", "distributed", "work from home"))
    filt = (location_filter or "all").strip().lower()

    if filt in ("", "all", "global"):
        if (applicant_country or "").lower() == "india":
            # Even under 'all', rank India & India-eligible remote above foreign-restricted jobs
            if has_india_loc:
                return True, 0
            if is_remote and not has_foreign_restriction:
                return True, 1
            return True, 3
        return True, 1

    # India-centric filters (Pune, Bengaluru, Mumbai, Nagpur, Hyderabad, Chennai, Delhi NCR, India, Remote)
    if filt == "remote":
        if not is_remote:
            return False, 9
        if (applicant_country or "").lower() == "india" and has_foreign_restriction:
            return False, 9
        return True, (0 if has_india_loc else 1)

    if filt == "india":
        if has_india_loc:
            return True, 0
        if is_remote and not has_foreign_restriction:
            return True, 1
        return False, 9

    # Specific Indian city filter (e.g., 'pune', 'bengaluru', 'mumbai', 'hyderabad', 'nagpur')
    city_aliases = {
        "bengaluru": ("bengaluru", "bangalore"),
        "delhi ncr": ("delhi", "noida", "gurugram", "gurgaon", "ncr"),
        "mumbai": ("mumbai", "navi mumbai", "thane"),
    }
    target_tokens = city_aliases.get(filt, (filt,))
    if any(tok in loc_low for tok in target_tokens):
        return True, 0

    # When filtering by applicant's detected Indian city in smart-default mode ("pune_smart" / city+India+Remote)
    if filt.endswith("_smart"):
        base_city = filt[:-6]
        base_tokens = city_aliases.get(base_city, (base_city,))
        if any(tok in loc_low for tok in base_tokens):
            return True, 0
        if has_india_loc:
            return True, 1
        if is_remote and not has_foreign_restriction:
            return True, 2
        return False, 9

    return False, 9


def infer_seniority_level(years_exp, primary_title=""):
    tl = (primary_title or "").lower()
    if re.search(r"\b(principal|staff|lead|architect|manager)\b", tl) or (years_exp is not None and years_exp >= 7):
        return "Lead / Staff"
    if re.search(r"\b(senior|sr\.?)\b", tl) or (years_exp is not None and years_exp >= 4.5):
        return "Senior"
    if years_exp is not None and years_exp >= 1.5:
        return "Mid-Level"
    if re.search(r"\b(fresher|intern|trainee)\b", tl) or (years_exp is not None and years_exp == 0):
        return "Entry / Fresher"
    if years_exp is not None and years_exp < 1.5:
        return "Junior"
    return "Mid-Level"


def parse_resume_comprehensive(resume_text):
    """Extract multi-dimensional candidate profile: identity, core vs secondary stack, location, experience."""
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
    primary_title, previous_titles = extract_job_titles_from_resume(text)
    primary_domain = infer_primary_domain(primary_title, previous_titles, skills, tools, responsibilities)
    core_skills, secondary_skills = classify_core_vs_secondary(skills, tools, primary_domain)
    location_info = extract_applicant_location(text)
    seniority_level = infer_seniority_level(years_exp, primary_title)

    return {
        "raw_text_length": len(text.strip()),
        "primary_title": primary_title,
        "previous_titles": previous_titles,
        "primary_domain": primary_domain,
        "seniority_level": seniority_level,
        "skills": list(dict.fromkeys(skills)),
        "tools": list(dict.fromkeys(tools)),
        "core_skills": core_skills,
        "secondary_skills": secondary_skills,
        "years_exp": years_exp,
        "qualifications": list(dict.fromkeys(qualifications)),
        "education_details": list(dict.fromkeys(education_details)),
        "certifications": list(dict.fromkeys(certifications)),
        "responsibilities": responsibilities,
        "projects": projects,
        "location": location_info,
    }


_GENERIC_EXPLICIT_NOISE = {
    "senior", "junior", "lead", "staff", "principal", "manager", "director",
    "engineer", "developer", "specialist", "analyst", "associate", "intern",
    "remote", "hybrid", "india", "full", "time", "software", "team", "head",
}


def parse_job_description(job):
    """Extract structured requirements from a job posting, separating mandatory vs preferred."""
    title = job.get("title", "")
    jd_full = job.get("jd_full") or job.get("jd_snippet") or job.get("pitch") or ""
    full_text = f"{title}\n{jd_full}"
    low = full_text.lower()

    # Split into mandatory vs preferred sections when headings/cues exist
    pref_split = re.split(
        r"\b(preferred|nice to have|good to have|bonus|optional|plus|desired)\b[:\s-]*",
        low,
        maxsplit=1,
    )
    mandatory_text = pref_split[0]
    preferred_text = pref_split[2] if len(pref_split) > 2 else ""

    explicit_skills = [
        s.lower().strip()
        for s in (job.get("skills") or job.get("core_skills") or [])
        if s and s.lower().strip() not in _GENERIC_EXPLICIT_NOISE and len(s.strip()) > 1
    ]

    req_skills = _normalize_common_aliases(
        [s for s in CANONICAL_SKILLS if _word_present(s, mandatory_text)],
        mandatory_text,
        mandatory_text,
    )
    for es in explicit_skills:
        if (es in CANONICAL_SKILLS or es not in CANONICAL_TOOLS) and es not in req_skills and not _word_present(es, preferred_text):
            if es in CANONICAL_SKILLS or _word_present(es, low):
                req_skills.append(es)

    pref_skills = _normalize_common_aliases(
        [s for s in CANONICAL_SKILLS if _word_present(s, preferred_text) and s not in req_skills],
        preferred_text,
        preferred_text,
    )
    pref_skills = [s for s in pref_skills if s not in req_skills]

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

    has_sufficient_jd = len(jd_full.strip()) >= 45 and (len(req_skills) + len(req_tools) + len(req_resps)) >= 2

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
        if len(cand) >= 3 and len(target) >= 3 and (target in cand or cand in target):
            return 0.85, f"{target} (~{cand})"
    for eq_term, credit in SEMANTIC_EQUIVALENTS.get(target, []):
        if eq_term in candidate_pool:
            return credit, f"{target} (transferable: {eq_term})"
    return 0.0, None


def evaluate_ats_compatibility(resume_profile, job, weights=None):
    """
    Evaluate candidate resume against a single job posting using 6 weighted criteria.
    Weights core/pinned skills above secondary supporting tools and avoids generic clone scores.
    """
    w = weights or DEFAULT_ATS_WEIGHTS
    jd = parse_job_description(job)

    cand_all_skills = set(s.lower() for s in resume_profile.get("skills", []))
    cand_tools = set(t.lower() for t in resume_profile.get("tools", []))
    cand_core = set(s.lower() for s in resume_profile.get("core_skills", []))
    cand_secondary = set(s.lower() for s in resume_profile.get("secondary_skills", []))
    cand_pinned = set(s.lower() for s in resume_profile.get("pinned_skills", []))
    cand_combined = cand_all_skills | cand_tools | cand_core | cand_pinned

    # 1. Required Skills Match (30%) — weighted by core/pinned vs secondary supporting items
    req_skills = jd["required_skills"]
    matched_req_details = []
    matched_domain_items = []
    missing_mandatory = []
    if req_skills:
        skill_pts = 0.0
        total_weight = 0.0
        for rs in req_skills:
            item_w = 1.35 if rs in cand_pinned else (0.55 if (rs in cand_secondary and rs not in cand_core) else 1.0)
            total_weight += item_w
            ratio, label = _best_match_ratio(rs, cand_combined)
            if ratio > 0:
                skill_pts += ratio * item_w
                matched_req_details.append(label)
                if rs not in {"jira", "git", "github", "postman", "json", "agile", "scrum"}:
                    matched_domain_items.append(rs)
            else:
                missing_mandatory.append(rs)
        req_skills_score = round((skill_pts / max(0.01, total_weight)) * 100)
    else:
        req_skills_score = 20 if cand_combined else 0

    # 2. Relevant Work Experience (25%)
    cand_yrs = resume_profile.get("years_exp")
    req_min = jd["min_years"]
    if cand_yrs is None:
        exp_score = 20
        exp_note = "Years of experience not found in resume"
    elif req_min is None:
        exp_score = 60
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
    matched_resp = []
    if jd_resps:
        matched_resp = [r for r in jd_resps if r in cand_resps]
        resp_score = round((len(matched_resp) / len(jd_resps)) * 100)
        resp_note = f"{len(matched_resp)}/{len(jd_resps)} responsibility areas matched"
    else:
        resp_score = 25 if cand_resps else 10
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
                if rt not in {"jira", "git", "github", "postman", "json", "agile", "scrum"}:
                    matched_domain_items.append(rt)
            else:
                missing_tools.append(rt)
        tools_score = round((tool_pts / len(req_tools)) * 100)
    else:
        tools_score = 40 if cand_tools else 20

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
        qual_score = 75
        qual_note = f"Resume lists {', '.join(cand_quals[:2])}"

    # 6. Preferred Skills & Certifications (5%)
    pref_items = jd["preferred_skills"] + jd["preferred_certifications"]
    cand_certs = set(resume_profile.get("certifications", []))
    if pref_items:
        pref_hits = sum(1 for p in pref_items if _best_match_ratio(p, cand_combined | cand_certs)[0] > 0)
        pref_score = round((pref_hits / len(pref_items)) * 100)
    else:
        pref_score = 65 if cand_certs else 40

    raw_overall = (
        req_skills_score * w["required_skills"]
        + exp_score * w["experience"]
        + resp_score * w["responsibilities"]
        + tools_score * w["tools"]
        + qual_score * w["qualifications"]
        + pref_score * w["preferred_and_certs"]
    )

    # Penalty for missing critical mandatory requirements, secondary-only overlap, or insufficient JD
    critical_missing = missing_mandatory + missing_tools
    total_critical = len(req_skills) + len(req_tools)
    if not jd["has_sufficient_jd"]:
        raw_overall = min(raw_overall, 30)
    elif len(req_skills) >= 2 and len(missing_mandatory) == len(req_skills) and len(matched_tools_details) == 0:
        raw_overall = min(raw_overall, 35)
    elif total_critical > 0 and len(matched_req_details) == 0 and len(matched_tools_details) == 0:
        raw_overall = min(raw_overall, 32)
    elif total_critical >= 2 and len(matched_domain_items) == 0 and len(critical_missing) >= 1:
        # Matched ONLY generic workflow tools (e.g. Jira/Git) while missing domain stack
        raw_overall = min(raw_overall, 34)
    elif total_critical == 0 and len(matched_resp) == 0:
        raw_overall = min(raw_overall, 34)
    elif total_critical > 0 and (len(critical_missing) / total_critical) > 0.5:
        raw_overall = max(10, raw_overall - min(8, len(critical_missing)))

    overall = max(0, min(99, round(raw_overall)))

    # Strengths & Gap Areas
    key_strengths = (matched_req_details + matched_tools_details)[:5]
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

    insufficient_jd = not jd["has_sufficient_jd"]
    insufficient_data = (
        insufficient_jd
        or resume_profile.get("raw_text_length", 0) < 30
        or (len(cand_combined) == 0 and cand_yrs is None)
    )
    insufficient_warning = (
        "Insufficient data in resume or job description for a high-confidence estimate."
        if insufficient_data
        else ""
    )

    combined_skills_pct = round((req_skills_score * 0.75) + (tools_score * 0.25))

    return {
        "overall": overall,
        "insufficient_jd": insufficient_jd,
        "assessment_status": "Limited Assessment" if insufficient_data else "Full JD Evaluated",
        "skills": {"score": combined_skills_pct, "note": f"Req skills {req_skills_score}%, Tools {tools_score}%"},
        "experience": {"score": exp_score, "note": exp_note},
        "responsibility": {"score": resp_score, "note": resp_note},
        "qualification": {"score": qual_score, "note": qual_note},
        "tools": {"score": tools_score, "note": f"{len(matched_tools_details)}/{len(req_tools) or 1} tools"},
        "preferred": {"score": pref_score, "note": "Preferred & certs"},
        "required_skills_detected": req_skills,
        "required_tools_detected": req_tools,
        "preferred_skills_detected": jd["preferred_skills"],
        "matched_responsibilities": matched_resp,
        "missing_mandatory_skills": critical_missing[:6],
        "matching_qualifications": matching_quals,
        "key_strengths": key_strengths[:5],
        "gap_areas": gap_areas[:4],
        "insufficient_data_warning": insufficient_warning,
        "disclaimer": "Estimated ATS compatibility based on your resume vs. this job posting — not an official employer ATS score.",
    }
