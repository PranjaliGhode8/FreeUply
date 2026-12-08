"""
Intelligent Transferable Skills & Dynamic Career Role Matching Engine for FreeUply.

Evaluates a candidate's demonstrated capabilities, tools, responsibilities, and
proficiency depth (distinguishing production work experience from foundational /
project-only knowledge) to:
  1. Extract transferable capabilities across terminology differences.
  2. Dynamically discover related career paths & alternative employer job titles
     using Google Gemini / ChatGPT (when configured) or capability-vector inference.
  3. Score and classify both recommended roles and live ATS postings into:
     - High Match
     - Transferable Match
     - Career Transition
     - Low Match
  4. Provide transparent per-job explanations ("Why this matches") and search
     live verified postings across all discovered related titles.
"""

import json
import re
import urllib.request
import ats_engine
import question_assistant


# Dynamic capability vectors mapping resume signals (skills, tools, responsibilities)
# to broader competencies rather than trusting previous job titles alone.
CAPABILITY_CLUSTERS = {
    "incident_and_production_ops": {
        "label": "Incident Triage & Production Operations",
        "signals": {
            "production support", "application support", "incident management",
            "incident_triage", "monitoring_reliability", "sla management", "rca",
            "root cause analysis", "opsgenie", "pagerduty", "servicenow", "grafana",
            "datadog", "prometheus", "splunk", "elk", "log analysis", "runbooks",
        },
    },
    "technical_and_api_troubleshooting": {
        "label": "Technical, API & Integration Troubleshooting",
        "signals": {
            "troubleshooting", "root_cause_debugging", "api_db_investigation",
            "rest api", "postman", "sql", "postgresql", "mysql", "jira",
            "log analysis", "debugging", "webhooks", "microservices",
        },
    },
    "customer_facing_enablement": {
        "label": "Customer & Product Enablement",
        "signals": {
            "application support", "production support", "cloud support",
            "technical support", "customer support", "onboarding", "escalation",
            "documentation", "stakeholder", "cross-functional",
        },
    },
    "cloud_and_infrastructure": {
        "label": "Cloud Infrastructure & Systems Administration",
        "signals": {
            "aws", "azure", "gcp", "cloud infrastructure", "linux", "bash",
            "docker", "kubernetes", "rancher", "networking", "vpc", "iam", "ec2", "s3",
        },
    },
    "devops_and_release_automation": {
        "label": "CI/CD, Containers & Release Automation",
        "signals": {
            "devops", "sre", "ci/cd", "deployment_cicd", "automation_scripting",
            "jenkins", "github actions", "gitlab ci", "terraform", "ansible",
            "docker", "kubernetes", "git", "python", "bash",
        },
    },
    "software_and_backend_engineering": {
        "label": "Software & API Engineering",
        "signals": {
            "python", "java", "javascript", "typescript", "rest api", "microservices",
            "sql", "postgresql", "mongodb", "redis", "git", "docker", "backend",
        },
    },
    "ai_ml_and_llm_systems": {
        "label": "Applied AI, RAG & LLM Engineering",
        "signals": {
            "generative ai", "rag", "llm", "langchain", "faiss", "openai",
            "vector search", "prompt engineering", "machine learning", "ai_rag_building",
            "python", "pandas", "scikit-learn",
        },
    },
    "data_and_sql_analytics": {
        "label": "Data Investigation, SQL & Analytics",
        "signals": {
            "sql", "postgresql", "mysql", "relational databases", "pandas",
            "log analysis", "grafana", "datadog", "reporting",
        },
    },
    "qa_and_reliability_testing": {
        "label": "QA, Testing & Reliability Verification",
        "signals": {
            "automation_scripting", "postman", "rest api", "ci/cd", "jira",
            "python", "javascript", "root_cause_debugging",
        },
    },
    "product_and_ux_design": {
        "label": "UI/UX Design & Prototyping",
        "signals": {
            "ui/ux design", "figma", "sketch", "adobe xd", "wireframing",
            "prototyping", "visual design", "user research", "usability testing",
            "design systems", "ux_design_process",
        },
    },
    "gtm_and_business_ops": {
        "label": "B2B Sales, GTM & Revenue Operations",
        "signals": {
            "sales development", "outbound sales", "b2b sales", "account management",
            "salesforce", "hubspot", "gtm_and_sales_ops", "customer support",
        },
    },
    "product_and_program_mgmt": {
        "label": "Product Strategy & Technical Program Management",
        "signals": {
            "product management", "jira", "stakeholder", "user research",
            "sql", "rest api", "metrics", "roadmap",
        },
    },
}

# Cross-industry role archetypes weighted by capabilities, tools, and min realistic experience.
# Used for capability-to-role synthesis AND combined dynamically when a resume spans multiple paths.
ROLE_ARCHETYPES = [
    {
        "title": "Product Support Engineer",
        "search_terms": ["product support engineer", "product support", "customer support engineer"],
        "clusters": ["technical_and_api_troubleshooting", "customer_facing_enablement", "incident_and_production_ops"],
        "core_skills": ["troubleshooting", "rest api", "sql", "root cause analysis", "jira"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "Technical Support Engineer",
        "search_terms": ["technical support engineer", "technical support", "support engineer"],
        "clusters": ["technical_and_api_troubleshooting", "customer_facing_enablement"],
        "core_skills": ["troubleshooting", "linux", "sql", "rest api", "log analysis"],
        "min_years": 0.5,
        "typical_seniority": "junior",
    },
    {
        "title": "Application Support Engineer",
        "search_terms": ["application support engineer", "application support analyst", "app support"],
        "clusters": ["incident_and_production_ops", "technical_and_api_troubleshooting"],
        "core_skills": ["application support", "sql", "linux", "incident management", "log analysis"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "Production Support Engineer",
        "search_terms": ["production support engineer", "production support", "production operations"],
        "clusters": ["incident_and_production_ops", "cloud_and_infrastructure"],
        "core_skills": ["production support", "incident management", "sla management", "sql", "linux"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "L2 Support Engineer",
        "search_terms": ["l2 support", "tier 2 support", "escalation engineer"],
        "clusters": ["incident_and_production_ops", "technical_and_api_troubleshooting"],
        "core_skills": ["troubleshooting", "root cause analysis", "sql", "rest api", "monitoring"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "SaaS Support Engineer",
        "search_terms": ["saas support", "cloud support", "software support engineer"],
        "clusters": ["customer_facing_enablement", "technical_and_api_troubleshooting", "cloud_and_infrastructure"],
        "core_skills": ["troubleshooting", "rest api", "sql", "sla management", "aws"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "Customer Success Engineer (Technical)",
        "search_terms": ["customer success engineer", "technical customer success", "solutions support"],
        "clusters": ["customer_facing_enablement", "technical_and_api_troubleshooting"],
        "core_skills": ["rest api", "troubleshooting", "sql", "python"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "Implementation Support Engineer",
        "search_terms": ["implementation engineer", "implementation specialist", "onboarding engineer", "solutions engineer"],
        "clusters": ["customer_facing_enablement", "technical_and_api_troubleshooting", "data_and_sql_analytics"],
        "core_skills": ["rest api", "sql", "troubleshooting", "postman"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "Technical Operations Engineer",
        "search_terms": ["technical operations", "techops", "application operations", "it operations"],
        "clusters": ["incident_and_production_ops", "cloud_and_infrastructure", "devops_and_release_automation"],
        "core_skills": ["monitoring", "linux", "sql", "incident management", "python"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "Cloud Support Engineer",
        "search_terms": ["cloud support engineer", "cloud support associate", "cloud operations"],
        "clusters": ["cloud_and_infrastructure", "incident_and_production_ops"],
        "core_skills": ["aws", "linux", "networking", "monitoring", "troubleshooting"],
        "min_years": 0.5,
        "typical_seniority": "junior",
    },
    {
        "title": "Junior DevOps Engineer",
        "search_terms": ["junior devops", "devops associate", "devops engineer"],
        "clusters": ["devops_and_release_automation", "cloud_and_infrastructure"],
        "core_skills": ["linux", "git", "docker", "ci/cd", "aws"],
        "min_years": 0.5,
        "typical_seniority": "junior",
    },
    {
        "title": "DevOps Engineer",
        "search_terms": ["devops engineer", "platform engineer", "build and release engineer"],
        "clusters": ["devops_and_release_automation", "cloud_and_infrastructure"],
        "core_skills": ["kubernetes", "docker", "ci/cd", "terraform", "aws", "linux"],
        "min_years": 2.0,
        "typical_seniority": "mid",
    },
    {
        "title": "Site Reliability Engineer (SRE)",
        "search_terms": ["site reliability engineer", "sre", "junior sre", "platform support engineer"],
        "clusters": ["incident_and_production_ops", "devops_and_release_automation", "cloud_and_infrastructure"],
        "core_skills": ["linux", "kubernetes", "monitoring", "incident management", "python", "automation scripting"],
        "min_years": 2.0,
        "typical_seniority": "mid",
    },
    {
        "title": "Infrastructure & Systems Engineer",
        "search_terms": ["infrastructure engineer", "systems engineer", "infrastructure support", "ci/cd support"],
        "clusters": ["cloud_and_infrastructure", "devops_and_release_automation"],
        "core_skills": ["linux", "aws", "docker", "monitoring", "troubleshooting"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "Junior Generative AI / LLM Engineer",
        "search_terms": ["generative ai", "ai engineer", "llm engineer", "ml engineer", "ai developer"],
        "clusters": ["ai_ml_and_llm_systems", "software_and_backend_engineering"],
        "core_skills": ["python", "generative ai", "rag", "langchain", "vector search"],
        "min_years": 0.0,
        "typical_seniority": "junior",
    },
    {
        "title": "AI Operations & Solutions Engineer",
        "search_terms": ["ai operations", "ai solutions", "mlops", "forward deployed", "applied ai"],
        "clusters": ["ai_ml_and_llm_systems", "technical_and_api_troubleshooting", "cloud_and_infrastructure"],
        "core_skills": ["python", "generative ai", "rest api", "docker", "monitoring"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "Backend / API Integration Engineer",
        "search_terms": ["backend engineer", "integration engineer", "python developer", "api engineer"],
        "clusters": ["software_and_backend_engineering", "technical_and_api_troubleshooting"],
        "core_skills": ["python", "rest api", "sql", "git", "microservices"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "QA Automation / SDET Engineer",
        "search_terms": ["qa engineer", "sdet", "test automation", "quality engineer"],
        "clusters": ["qa_and_reliability_testing", "technical_and_api_troubleshooting"],
        "core_skills": ["python", "rest api", "postman", "ci/cd", "troubleshooting"],
        "min_years": 0.5,
        "typical_seniority": "junior",
    },
    {
        "title": "SQL / Production Data Analyst",
        "search_terms": ["data analyst", "operations analyst", "product analyst", "reporting analyst"],
        "clusters": ["data_and_sql_analytics", "technical_and_api_troubleshooting"],
        "core_skills": ["sql", "python", "pandas", "grafana"],
        "min_years": 0.5,
        "typical_seniority": "junior",
    },
    {
        "title": "UI/UX & Product Designer",
        "search_terms": ["product designer", "ui/ux", "ux designer", "ui designer"],
        "clusters": ["product_and_ux_design"],
        "core_skills": ["figma", "ui/ux design", "wireframing", "prototyping", "user research"],
        "min_years": 0.0,
        "typical_seniority": "junior",
    },
    {
        "title": "UX Researcher & Usability Specialist",
        "search_terms": ["ux researcher", "design researcher", "usability specialist"],
        "clusters": ["product_and_ux_design"],
        "core_skills": ["user research", "usability testing", "wireframing", "figma"],
        "min_years": 0.5,
        "typical_seniority": "junior",
    },
    {
        "title": "Visual & Design Systems Designer",
        "search_terms": ["visual designer", "design systems", "interaction designer"],
        "clusters": ["product_and_ux_design"],
        "core_skills": ["figma", "visual design", "design systems", "prototyping"],
        "min_years": 0.5,
        "typical_seniority": "junior",
    },
    {
        "title": "Sales Development Representative (SDR / BDR)",
        "search_terms": ["sales development representative", "business development representative", "sdr", "bdr"],
        "clusters": ["gtm_and_business_ops"],
        "core_skills": ["sales development", "outbound sales", "b2b sales", "salesforce"],
        "min_years": 0.5,
        "typical_seniority": "junior",
    },
    {
        "title": "Account Executive / Revenue Operations",
        "search_terms": ["account executive", "sales executive", "revenue operations", "customer success manager"],
        "clusters": ["gtm_and_business_ops"],
        "core_skills": ["b2b sales", "account management", "salesforce", "hubspot"],
        "min_years": 1.5,
        "typical_seniority": "mid",
    },
]

_FUNDAMENTAL_CUES = re.compile(
    r"\b(fundamental|basic|basics|beginner|learning|coursework|academic|bootcamp|fresher|intro|familiar with|self[- ]taught)\b",
    re.I,
)
_EXPERIENCE_SEC_CUES = re.compile(
    r"\b(experience|employment|work history|career|engineer at|analyst at|developer at|intern at|months?|years?)\b",
    re.I,
)
_PROJECT_SEC_CUES = re.compile(
    r"\b(projects?|academic|personal project|github|built a|certification|course|fundamentals)\b",
    re.I,
)


def extract_candidate_capabilities(resume_text, profile=None):
    """
    Parse candidate resume into verified skills, tools, responsibilities,
    professional vs. foundational depth, and active capability clusters.
    """
    base = ats_engine.parse_resume_comprehensive(resume_text)
    text = (resume_text or "").strip()
    low = text.lower()
    lines = [l.strip() for l in re.split(r"[\r\n]+|(?<=[.!?])\s+", text) if l.strip()]

    # Track whether resume demonstrates professional employment vs project/fundamental study
    work_lines = []
    foundational_lines = []
    in_project_section = False
    for line in lines:
        ll = line.lower()
        if re.match(r"^(projects?|academic|education|certifications?|coursework)\b", ll):
            in_project_section = True
        elif re.match(r"^(experience|work experience|employment|professional experience)\b", ll):
            in_project_section = False

        if _FUNDAMENTAL_CUES.search(ll) or in_project_section or _PROJECT_SEC_CUES.search(ll):
            foundational_lines.append(line)
        else:
            work_lines.append(line)

    work_blob = "\n".join(work_lines).lower()
    found_blob = "\n".join(foundational_lines).lower()

    all_terms = list(dict.fromkeys(base["skills"] + base["tools"]))
    professional_skills = []
    foundational_skills = []

    for term in all_terms:
        in_work = ats_engine._word_present(term, work_blob) and (base["years_exp"] or 0) > 0
        # If mentioned on a line with fundamental/basics cue, classify as foundational unless also in work history
        fundamental_hit = False
        for line in lines:
            ll = line.lower()
            if ats_engine._word_present(term, ll) and _FUNDAMENTAL_CUES.search(ll):
                fundamental_hit = True
                break

        if in_work and not fundamental_hit:
            professional_skills.append(term)
        elif ats_engine._word_present(term, found_blob) or fundamental_hit or (base["years_exp"] or 0) == 0:
            foundational_skills.append(term)
        else:
            professional_skills.append(term)

    # Extra domain/terminology normalization (without altering ats_engine canonical lists)
    extra_signals = set()
    signal_patterns = {
        "customer support": r"\bcustomer\s+(?:support|success|issue|issues|ticket)\b",
        "troubleshooting": r"\btroubleshoot(?:ing)?\b",
        "debugging": r"\bdebug(?:ging)?\b",
        "webhooks": r"\bwebhooks?\b",
        "networking": r"\bnetworking|tcp|dns|http|vpc|ssl\b",
        "git": r"\bgit\b|github|gitlab",
        "technical support": r"\btechnical\s+support\b",
        "software support": r"\bsoftware\s+(?:support|product)\b",
        "runbooks": r"\brunbooks?\b",
        "escalation": r"\bescalat(?:e|ion|ions)\b",
        "stakeholder": r"\bcross[- ]functional|stakeholder|collaborat\b",
    }
    for sig, pat in signal_patterns.items():
        if re.search(pat, low):
            extra_signals.add(sig)

    candidate_signal_pool = set(all_terms) | set(base["responsibilities"]) | extra_signals

    # Score each capability cluster dynamically (0..100)
    clusters = {}
    for cid, meta in CAPABILITY_CLUSTERS.items():
        sigs = meta["signals"]
        hits = []
        for s in sigs:
            if s in candidate_signal_pool:
                hits.append(s)
            else:
                # Transferable semantic check
                for eq, _ in ats_engine.SEMANTIC_EQUIVALENTS.get(s, []):
                    if eq in candidate_signal_pool:
                        hits.append(f"{s} (~{eq})")
                        break
        if hits:
            clusters[cid] = {
                "label": meta["label"],
                "strength": min(100, round((len(hits) / max(3, len(sigs) * 0.45)) * 100)),
                "matched_signals": sorted(set(hits))[:6],
            }

    # Extract concise real evidence bullets for "Why this job matches" explanations
    evidence_bullets = [
        re.sub(r"^[\s•\-*▪◦–—\d.)]+", "", l).strip()
        for l in lines
        if 25 <= len(l) <= 220 and re.search(r"\b(resolved|built|developed|supported|managed|automated|designed|troubleshot|partnered|monitored|deployed|created)\b", l, re.I)
    ][:6]

    return {
        **base,
        "professional_skills": professional_skills,
        "foundational_skills": foundational_skills,
        "clusters": clusters,
        "candidate_signals": sorted(candidate_signal_pool),
        "evidence_bullets": evidence_bullets,
        "previous_titles": _extract_previous_titles(text),
    }


def _extract_previous_titles(resume_text):
    titles = []
    for line in (resume_text or "").splitlines()[:25]:
        l = line.strip()
        if 4 <= len(l) <= 80 and re.search(r"\b(engineer|analyst|developer|designer|intern|specialist|administrator|lead|associate|support)\b", l, re.I):
            titles.append(l)
    return titles[:4]


def _classify_score_tier(overall, exp_score, missing_mandatory, seniority_gap=False):
    if seniority_gap and overall >= 75:
        overall = 69
    if overall >= 75 and exp_score >= 55 and len(missing_mandatory) <= 2 and not seniority_gap:
        return "High Match"
    if overall >= 55:
        return "Transferable Match"
    if overall >= 38:
        return "Career Transition"
    return "Low Match"


def _llm_discover_roles(cap_profile, resume_text, profile=None):
    """Ask Gemini (gemini-4-hydrogen) or ChatGPT (gpt-4o-mini) to discover related career roles."""
    gemini_key = question_assistant._get_gemini_key(profile)
    openai_key = question_assistant._get_openai_key(profile)
    if not gemini_key and not openai_key:
        return None, "local_capability_engine"

    sys_prompt = (
        "You are an expert career-path and ATS matching engine. Analyze the candidate's actual technical skills, "
        "tools, responsibilities, years of experience, and whether each skill comes from professional work or only "
        "fundamentals/coursework. Recommend realistic related job titles across adjacent career paths (do NOT limit "
        "to their previous title, and do NOT invent experience or recommend senior roles for beginners). "
        "Return strict JSON matching the requested schema."
    )
    payload = {
        "years_experience": cap_profile.get("years_exp"),
        "professional_skills": cap_profile.get("professional_skills", []),
        "foundational_skills": cap_profile.get("foundational_skills", []),
        "responsibilities": cap_profile.get("responsibilities", []),
        "capabilities": {k: v["label"] for k, v in cap_profile.get("clusters", {}).items()},
        "resume_excerpt": (resume_text or "")[:3000],
        "instructions": "Return 8-14 realistic related roles ranked by fit, including tier ('High Match' | 'Transferable Match' | 'Career Transition'), compatibility_score (0-99), matched_skills, skills_to_learn, search_terms (for job board matching), and why_relevant.",
    }

    pref = ((profile or {}).get("ai_provider") or "auto").lower()
    order = ["chatgpt", "gemini"] if pref in ("chatgpt", "openai") else (["gemini", "chatgpt"] if pref != "local" else [])

    for eng in order:
        if eng == "gemini" and gemini_key:
            try:
                body = {
                    "model": "gemini-4-hydrogen",
                    "system_instruction": sys_prompt,
                    "input": json.dumps(payload),
                    "response_format": {
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": {
                            "type": "object",
                            "properties": {
                                "roles": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "title": {"type": "string"},
                                            "tier": {"type": "string"},
                                            "compatibility_score": {"type": "integer"},
                                            "matched_skills": {"type": "array", "items": {"type": "string"}},
                                            "skills_to_learn": {"type": "array", "items": {"type": "string"}},
                                            "search_terms": {"type": "array", "items": {"type": "string"}},
                                            "why_relevant": {"type": "string"},
                                        },
                                        "required": ["title", "tier", "compatibility_score", "matched_skills", "skills_to_learn", "why_relevant"],
                                    },
                                }
                            },
                            "required": ["roles"],
                        },
                    },
                    "generation_config": {"max_output_tokens": 1800},
                }
                req = urllib.request.Request(
                    "https://generativelanguage.googleapis.com/v1beta/interactions",
                    data=json.dumps(body).encode("utf-8"),
                    headers={"Content-Type": "application/json", "x-goog-api-key": gemini_key, "Api-Revision": "2026-05-20"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=25) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                parsed = json.loads(data.get("output_text") or "{}")
                if isinstance(parsed.get("roles"), list) and parsed["roles"]:
                    return parsed["roles"], "gemini"
            except Exception as e:
                print("Career matcher Gemini fallback:", e)

        if eng == "chatgpt" and openai_key:
            try:
                body = {
                    "model": "gpt-4o-mini",
                    "temperature": 0.25,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": json.dumps(payload)},
                    ],
                }
                req = urllib.request.Request(
                    "https://api.openai.com/v1/chat/completions",
                    data=json.dumps(body).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {openai_key}"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=25) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                parsed = json.loads(data["choices"][0]["message"]["content"])
                if isinstance(parsed.get("roles"), list) and parsed["roles"]:
                    return parsed["roles"], "chatgpt"
            except Exception as e:
                print("Career matcher ChatGPT fallback:", e)

    return None, "local_capability_engine"


def discover_related_roles(resume_text, profile=None, use_ai=True):
    """
    Identify transferable skills & realistic related career roles dynamically.
    Combines LLM career-path discovery (when key configured) with deterministic
    capability-cluster evaluation + strict proficiency calibration.
    """
    cap = extract_candidate_capabilities(resume_text, profile=profile)
    cand_pool = set(cap["skills"]) | set(cap["tools"])
    prof_set = set(cap["professional_skills"])
    found_set = set(cap["foundational_skills"])
    yrs = cap.get("years_exp")
    yrs_val = 0.0 if yrs is None else float(yrs)

    ai_roles = None
    engine = "local_capability_engine"
    if use_ai:
        ai_roles, engine = _llm_discover_roles(cap, resume_text, profile=profile)

    synthesized = []
    for arch in ROLE_ARCHETYPES:
        # Must hit at least one capability cluster OR 2 core skills
        cluster_hits = [cap["clusters"][c]["strength"] for c in arch["clusters"] if c in cap["clusters"]]
        cluster_avg = (sum(cluster_hits) / len(arch["clusters"])) if cluster_hits else 0

        matched_exact = []
        matched_transferable = []
        matched_foundational = []
        missing_skills = []

        skill_pts = 0.0
        for rs in arch["core_skills"]:
            ratio, lbl = ats_engine._best_match_ratio(rs, cand_pool)
            if ratio > 0:
                if rs in prof_set or ratio == 1.0 and rs not in found_set:
                    skill_pts += ratio
                    matched_exact.append(rs)
                elif rs in found_set:
                    # Foundational / coursework-only knowledge receives capped credit for mid/senior roles
                    cap_ratio = ratio if arch["typical_seniority"] == "junior" else round(ratio * 0.65, 2)
                    skill_pts += cap_ratio
                    matched_foundational.append(f"{rs} (foundational)")
                else:
                    skill_pts += ratio
                    matched_transferable.append(lbl or rs)
            else:
                missing_skills.append(rs)

        if not matched_exact and not matched_transferable and not matched_foundational and cluster_avg < 25:
            continue

        req_skill_pct = (skill_pts / max(1, len(arch["core_skills"]))) * 100

        # Experience calibration
        req_min = arch["min_years"]
        seniority_gap = False
        if yrs is None:
            exp_score = 40
        elif yrs_val >= req_min:
            # Even with years, if all matched skills are foundational only on a mid role -> transition gap
            if arch["typical_seniority"] != "junior" and not matched_exact and matched_foundational:
                exp_score = 52
                seniority_gap = True
            else:
                exp_score = 92
        elif req_min > 0:
            exp_score = max(18, round((yrs_val / req_min) * 80))
            if (req_min - yrs_val) >= 1.2:
                seniority_gap = True
        else:
            exp_score = 88

        qual_bonus = 82 if cap.get("qualifications") else 45
        raw_score = (req_skill_pct * 0.45) + (cluster_avg * 0.25) + (exp_score * 0.22) + (qual_bonus * 0.08)

        # Penalize when missing most required skills
        if len(missing_skills) >= len(arch["core_skills"]) - 1 and len(matched_exact) == 0:
            raw_score = min(raw_score, 44)
        score = max(12, min(97, round(raw_score)))

        tier = _classify_score_tier(score, exp_score, missing_skills, seniority_gap=seniority_gap)
        if tier == "Low Match" and score < 32:
            continue

        all_matched = matched_exact + matched_transferable + matched_foundational
        matched_cluster_labels = [cap["clusters"][c]["label"] for c in arch["clusters"] if c in cap["clusters"]]
        why = (
            f"Aligns with {', '.join(matched_cluster_labels[:2]) or 'your core technical background'}"
            + (f" via {', '.join(all_matched[:3])}" if all_matched else "")
            + (f"; builds toward {', '.join(missing_skills[:2])}" if missing_skills else ".")
        )

        synthesized.append({
            "title": arch["title"],
            "tier": tier,
            "compatibility_score": score,
            "matched_skills": all_matched[:6],
            "professional_matched": matched_exact[:4],
            "foundational_matched": matched_foundational[:4],
            "skills_to_learn": missing_skills[:5],
            "search_terms": arch["search_terms"],
            "seniority": arch["typical_seniority"],
            "why_relevant": why,
        })

    # Merge LLM-discovered roles cleanly while validating against realistic score calibration
    merged = {r["title"].lower(): r for r in synthesized}
    if ai_roles:
        for ar in ai_roles:
            t = (ar.get("title") or "").strip()
            if not t:
                continue
            key = t.lower()
            # Keep deterministic score bounds if senior mismatch detected
            is_senior_title = bool(re.search(r"\b(senior|sr\.|staff|lead|principal|architect|director|manager)\b", key))
            score = int(ar.get("compatibility_score") or 65)
            if is_senior_title and yrs_val < 3.5:
                score = min(score, 49)
            tier = ar.get("tier") or _classify_score_tier(score, 65, ar.get("skills_to_learn") or [], seniority_gap=(is_senior_title and yrs_val < 3.5))
            if is_senior_title and yrs_val < 3.5 and tier == "High Match":
                tier = "Career Transition"

            merged[key] = {
                "title": t,
                "tier": tier if tier in ("High Match", "Transferable Match", "Career Transition", "Low Match") else "Transferable Match",
                "compatibility_score": max(15, min(97, score)),
                "matched_skills": ar.get("matched_skills") or [],
                "professional_matched": [],
                "foundational_matched": [],
                "skills_to_learn": ar.get("skills_to_learn") or [],
                "search_terms": ar.get("search_terms") or [key],
                "seniority": "senior" if is_senior_title else "mid",
                "why_relevant": ar.get("why_relevant") or "Recommended via AI career-path analysis.",
            }

    role_list = list(merged.values())
    tier_rank = {"High Match": 0, "Transferable Match": 1, "Career Transition": 2, "Low Match": 3}
    role_list.sort(key=lambda r: (tier_rank.get(r["tier"], 3), -r["compatibility_score"]))

    return {
        "engine": engine,
        "capabilities": cap,
        "recommended_roles": role_list[:16],
    }


def _infer_job_search_alignment(job, recommended_roles, cap_profile):
    """Find best related career-path match for a real ATS job posting."""
    title = job.get("title") or ""
    title_low = title.lower()
    jd_low = (job.get("jd_full") or job.get("jd_snippet") or job.get("pitch") or "").lower()
    blob = f"{title_low} {jd_low[:500]}"

    # Skip non-Latin scripts when candidate's resume is Latin/English
    if re.search(r"[\u3040-\u30ff\u4e00-\u9fff\u0400-\u04ff\u0600-\u06ff\uac00-\ud7af]", title):
        return None, -1.0

    # Reject domain-mismatched keyword traps unless candidate's discovered roles explicitly match them
    domain_trap_rx = (
        r"\b(accountant|accounting|payroll|recruiter|recruitment|talent acquisition|legal counsel|paralegal|"
        r"sales development|business development|sales executive|account executive|marketing|brand manager|"
        r"copywriter|collections|bookkeeper|audit manager|creative producer|hr generalist|people operations|"
        r"représentant|representante|sdr|bdr)\b"
    )
    unrelated_title = bool(re.search(domain_trap_rx, title_low))

    generic_title_words = {
        "engineer", "associate", "junior", "senior", "specialist", "analyst", "manager",
        "operations", "production", "product", "design", "management", "coordinator",
        "researcher", "systems", "software", "enterprise", "graduate", "intern", "trainee",
    }

    best_role = None
    best_overlap = 0.0
    for rec in recommended_roles:
        if rec.get("tier") == "Low Match":
            continue
        title_hit = 0.0
        rec_title_low = rec.get("title", "").lower().strip()
        if rec_title_low and rec_title_low == title_low:
            title_hit = 1.6
        for st in [rec_title_low] + rec.get("search_terms", []):
            st_low = st.lower().strip()
            if not st_low:
                continue
            if st_low in title_low:
                title_hit = max(title_hit, 1.35 if st_low == rec_title_low else 1.15)
            else:
                words = [w for w in re.findall(r"[a-z0-9]{2,}", st_low) if w not in generic_title_words]
                if len(words) >= 2 and all(w in title_low for w in words):
                    title_hit = max(title_hit, 0.9)
                elif len(words) == 1 and re.search(r"(?<![a-z0-9])" + re.escape(words[0]) + r"(?![a-z0-9])", title_low):
                    if words[0] in ("devops", "sre", "rag", "llm", "qa", "sdet", "ux", "ui", "backend", "support", "cloud", "mlops"):
                        title_hit = max(title_hit, 0.65)

        if title_hit > 0:
            comb = title_hit * (rec.get("compatibility_score", 50) / 100.0)
            if comb > best_overlap:
                best_overlap = comb
                best_role = rec

    if unrelated_title and best_overlap < 0.7:
        return None, -1.0

    # Strict check: don't match Product Design / Product Management unless candidate has UX or PM role
    rec_titles_joined = " ".join(r.get("title", "").lower() for r in recommended_roles)
    if ("product design" in title_low or "visual designer" in title_low) and "design" not in rec_titles_joined:
        return None, -1.0
    if "product management" in title_low and "product manager" not in rec_titles_joined:
        return None, -1.0

    # Fallback: require >= 3 candidate technical signals present in JD if title didn't align cleanly
    if not best_role and not unrelated_title:
        cand_sigs = set(cap_profile.get("candidate_signals", []))
        jd_hits = [s for s in cand_sigs if len(s) >= 3 and ats_engine._word_present(s, blob)]
        if len(jd_hits) >= 3:
            best_role = {
                "title": job.get("title", ""),
                "tier": "Transferable Match",
                "compatibility_score": 58,
                "matched_skills": jd_hits[:5],
                "why_relevant": f"Shares overlapping hands-on responsibilities ({', '.join(jd_hits[:3])}) with your background.",
            }
            best_overlap = 0.55

    return best_role, round(best_overlap, 2)


def score_and_explain_jobs(resume_text, jobs, profile=None, discovery=None, limit=24):
    """
    Score real ATS jobs dynamically across ALL discovered transferable roles (not locked to previous title),
    filtering out irrelevant keyword traps and attaching match tier + clear 'Why this matches' reasoning.
    """
    if discovery is None:
        discovery = discover_related_roles(resume_text, profile=profile, use_ai=True)

    cap = discovery["capabilities"]
    recs = discovery["recommended_roles"]
    cand_yrs = cap.get("years_exp")

    enriched_list = []
    for job in jobs:
        best_role, title_align = _infer_job_search_alignment(job, recs, cap)
        if title_align < 0 or best_role is None:
            continue
        ats = ats_engine.evaluate_ats_compatibility(cap, job)

        # Require at least one matched skill or tool so blank/unmatched JDs never score High Match
        skill_strengths = [s for s in ats.get("key_strengths", []) if "yrs" not in s and "experience" not in s]
        if not skill_strengths and ats["overall"] >= 45:
            ats["overall"] = 36

        overall = ats["overall"]

        # Seniority calibration: detect Senior, Staff, Lead, Principal, III, IV, V, L5-L7
        title_low = (job.get("title") or "").lower()
        is_senior_post = bool(
            re.search(r"\b(?:senior|sr(?=\s|\.|$)|staff|lead|principal|architect|director|vp|manager|iii|iv|v|l[5-7])\b", title_low)
        )
        seniority_gap = bool(is_senior_post and (cand_yrs is None or cand_yrs < 3.5))
        if seniority_gap and overall > 64:
            overall = 64

        tier = _classify_score_tier(
            overall,
            ats["experience"]["score"],
            ats.get("missing_mandatory_skills", []),
            seniority_gap=seniority_gap,
        )
        if tier == "Low Match" and (title_align < 0.45 or overall < 35):
            continue

        matched_skills_display = ats.get("key_strengths", [])[:4]
        missing_display = ats.get("missing_mandatory_skills", [])[:5]
        matched_via = best_role["title"] if best_role else "Resume Skill Alignment"

        evidence = cap.get("evidence_bullets", [])[:2]
        if best_role and best_role.get("title", "").lower() not in title_low:
            why_msg = f"Related to {best_role['title']}: {best_role.get('why_relevant', '')}"
        elif matched_skills_display:
            why_msg = f"Matches your demonstrated capabilities in {', '.join(matched_skills_display[:3])}."
        else:
            why_msg = "Overlapping technical and operational workflow fit based on your resume."

        if seniority_gap:
            why_msg += " Note: Posting asks for senior-level experience compared to your current timeline."

        item = dict(job)
        ats_copy = dict(ats)
        ats_copy["overall"] = overall
        item["match_score"] = overall
        item["ats_breakdown"] = ats_copy
        item["match_tier"] = tier
        item["matched_via_role"] = matched_via
        item["why_it_matches"] = why_msg.strip()
        item["resume_evidence"] = evidence
        item["transferable_skills"] = matched_skills_display
        item["missing_mandatory_skills"] = missing_display
        item["_rank_tuple"] = (
            {"High Match": 0, "Transferable Match": 1, "Career Transition": 2, "Low Match": 3}.get(tier, 3),
            -overall,
            item.get("hours_ago", 999),
        )
        enriched_list.append(item)

    enriched_list.sort(key=lambda x: x["_rank_tuple"])
    for x in enriched_list:
        x.pop("_rank_tuple", None)

    return {
        "jobs": enriched_list[:limit],
        "discovery": discovery,
    }
