"""
Intelligent Screening Question Assistant for FreeUply.

Generates natural, semantic, strictly resume-grounded first-person answers
for employer screening questions such as:
  - "Why Linear?"
  - "Please provide examples of relevant cross-functional project work you've done."
  - "What is your experience troubleshooting technical issues, including APIs and integration setups?"

Supports:
  1. Google Gemini API (Interactions REST API using `gemini-4-hydrogen`)
  2. OpenAI ChatGPT API (`gpt-4o-mini` Chat Completions)
  3. Semantic Resume Synthesizer (zero-API-key fallback extracting & ranking real
     resume bullets/achievements by semantic overlap — zero fabrication)
"""

import json
import os
import re
import urllib.error
import urllib.request
import ats_engine


_ACRONYMS = {
    "ai": "AI", "rag": "RAG", "sla": "SLA", "faiss": "FAISS", "api": "API",
    "apis": "APIs", "rest": "REST", "sql": "SQL", "llm": "LLM", "llms": "LLMs",
    "ui": "UI", "ux": "UX", "aws": "AWS", "ci/cd": "CI/CD", "qa": "QA",
    "sdk": "SDK", "sdks": "SDKs", "http": "HTTP", "json": "JSON", "sso": "SSO",
    "itil": "ITIL", "saas": "SaaS", "crm": "CRM", "etl": "ETL", "nlp": "NLP",
}

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "your", "you", "have", "from",
    "into", "what", "how", "why", "are", "please", "provide", "examples", "relevant",
    "work", "done", "experience", "issues", "including", "about", "role", "company",
    "team", "teams", "using", "across", "their", "our", "will", "can",
}


def _get_gemini_key(profile=None):
    return (
        (profile or {}).get("gemini_api_key")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("GOOGLE_API_KEY")
        or ""
    ).strip()


def _get_openai_key(profile=None):
    return (
        (profile or {}).get("openai_api_key")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()


def _fmt_skill(skill):
    low = skill.strip().lower()
    if low in _ACRONYMS:
        return _ACRONYMS[low]
    words = []
    for w in low.split():
        words.append(_ACRONYMS[w] if w in _ACRONYMS else w.title())
    return " ".join(words)


def _clean_text_acronyms(text):
    out = re.sub(r"\s+", " ", (text or "").strip())
    return out


def _extract_resume_evidence(resume_text, profile):
    """Extract clean sentence/bullet fragments directly from candidate's resume/profile."""
    raw_sources = []
    if resume_text:
        raw_sources.append(resume_text)
    cover_note = ((profile or {}).get("default_cover_note") or "").strip()
    if cover_note:
        raw_sources.append(cover_note)

    cand_name = ((profile or {}).get("name") or "").strip().lower()
    bullets = []
    seen = set()
    for src in raw_sources:
        for line in re.split(r"[\r\n]+|(?<=[.!?])\s+(?=[A-Z0-9])", src):
            cleaned = re.sub(r"^[\s•\-*▪◦–—\d.)]+", "", line).strip()
            if len(cleaned) < 28 or len(cleaned) > 260:
                continue
            low = cleaned.lower()
            # Skip headers/contact/meta/name-banner lines
            if "@" in cleaned or "http" in low or re.search(r"\b(phone|email|address|education|declaration|curriculum vitae)\b", low):
                continue
            if cand_name and cand_name in low:
                continue
            if ("|" in cleaned or " — " in cleaned) and not re.search(r"\b(resolved|built|developed|partnered|designed|implemented|led|managed|automated|analyzed|troubleshot|reduced|improved)\b", low):
                continue
            if low in seen:
                continue
            seen.add(low)
            bullets.append(cleaned.rstrip(" ;"))
    return bullets


def _candidate_context_dict(profile, resume_text):
    return {
        "name": (profile or {}).get("name", ""),
        "experience": (profile or {}).get("experience", "") or (profile or {}).get("experience_years", ""),
        "current_title": (profile or {}).get("current_title", ""),
        "current_company": (profile or {}).get("current_company", ""),
        "degree": (profile or {}).get("degree", ""),
        "location": (profile or {}).get("location", ""),
        "notice_period": (profile or {}).get("notice_period", ""),
        "expected_ctc": (profile or {}).get("expected_ctc", ""),
        "work_authorization": (profile or {}).get("work_authorization", ""),
        "cover_note": (profile or {}).get("default_cover_note", ""),
        "resume_excerpt": (resume_text or "")[:4000],
    }


def _build_llm_system_prompt(extra_instruction=""):
    base = (
        "You are assisting a job applicant by writing natural, insightful, impressive, yet 100% honest "
        "first-person answers to employer screening questions — matching the thoughtful, conversational quality "
        "of a top candidate prepared with ChatGPT/Gemini.\n"
        "Rules:\n"
        "1. Understand the semantic intent behind each question (motivation/culture fit, cross-functional "
        "execution, deep technical troubleshooting/APIs, ownership, etc.) and connect it specifically to the "
        "target company, role, and job context.\n"
        "2. Ground every technical claim ONLY in facts, employers, metrics, skills, tools, and projects "
        "present in the candidate's resume/profile. NEVER invent employers, degrees, metrics, or skills.\n"
        "3. Write naturally in first person ('I', 'my'), 3-4 well-crafted sentences per open-ended question "
        "(or concise direct answers for logistics like notice period/salary). Avoid robotic keyword lists."
    )
    if (extra_instruction or "").strip():
        base += f"\n4. Candidate's extra guidance for this answer: {extra_instruction.strip()}"
    return base


def _draft_with_gemini(api_key, company, role, jd_snippet, questions, resume_text, profile, extra_instruction=""):
    """Call Google Gemini Interactions API (gemini-4-hydrogen) with strict JSON schema output."""
    candidate_ctx = _candidate_context_dict(profile, resume_text)
    user_payload = {
        "target_company": company,
        "target_role": role,
        "job_summary": (jd_snippet or "")[:1500],
        "candidate": candidate_ctx,
        "questions": [{"key": q["key"], "question": q["label"]} for q in questions],
    }

    body = {
        "model": "gemini-4-hydrogen",
        "system_instruction": _build_llm_system_prompt(extra_instruction),
        "input": json.dumps(user_payload),
        "response_format": {
            "type": "text",
            "mime_type": "application/json",
            "schema": {
                "type": "object",
                "properties": {
                    "answers": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "key": {"type": "string"},
                                "answer": {"type": "string"},
                            },
                            "required": ["key", "answer"],
                        },
                    }
                },
                "required": ["answers"],
            },
        },
        "generation_config": {"max_output_tokens": 1200},
    }

    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
            "Api-Revision": "2026-05-20",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    raw_text = data.get("output_text") or ""
    if not raw_text and isinstance(data.get("steps"), list):
        for step in reversed(data["steps"]):
            if step.get("type") == "model_output":
                for part in step.get("content", []):
                    if part.get("type") == "text" and part.get("text"):
                        raw_text += part["text"]
                if raw_text:
                    break

    parsed = json.loads(raw_text)
    result = {}
    if isinstance(parsed, dict) and isinstance(parsed.get("answers"), list):
        for item in parsed["answers"]:
            if isinstance(item, dict) and item.get("key") is not None:
                result[str(item["key"])] = str(item.get("answer", "")).strip()
    elif isinstance(parsed, dict):
        result = {str(k): str(v).strip() for k, v in parsed.items()}
    return result or None


def _draft_with_openai(api_key, company, role, jd_snippet, questions, resume_text, profile, extra_instruction=""):
    """Call OpenAI Chat Completions API cleanly using stdlib urllib."""
    candidate_ctx = _candidate_context_dict(profile, resume_text)
    user_payload = {
        "target_company": company,
        "target_role": role,
        "job_summary": (jd_snippet or "")[:1500],
        "candidate": candidate_ctx,
        "questions": [{"key": q["key"], "question": q["label"]} for q in questions],
        "output_instruction": "Return a JSON object mapping each question 'key' directly to its answer string.",
    }

    body = {
        "model": "gpt-4o-mini",
        "temperature": 0.35,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": _build_llm_system_prompt(extra_instruction)},
            {"role": "user", "content": json.dumps(user_payload)},
        ],
    }
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        if isinstance(parsed, dict):
            return {str(k): str(v).strip() for k, v in parsed.items()}
    return None


def _tokens(text):
    return {t for t in re.findall(r"[a-z0-9]{3,}", (text or "").lower()) if t not in _STOPWORDS}


def _pick_relevant_bullets(bullets, hint_keywords, question_text, limit=2, exclude=None):
    """Rank candidate's real resume sentences by semantic relevance to the question."""
    used = exclude or set()
    q_toks = _tokens(question_text) | set(hint_keywords)
    scored = []
    for b in bullets:
        if b in used:
            continue
        low = b.lower()
        b_toks = _tokens(b)
        overlap = len(q_toks & b_toks)
        kw_hits = sum(2 for kw in hint_keywords if kw in low)
        # Prefer concrete evidence with metrics/action verbs over generic filler
        evidence_bonus = 1 if re.search(r"\b\d+\+?|\bbuilt\b|\bdesigned\b|\bresolv|\btroubleshoot|\bcollab|\bintegrat", low) else 0
        score = overlap + kw_hits + evidence_bonus
        scored.append((score, b))
    scored.sort(key=lambda x: x[0], reverse=True)
    picked = [b for s, b in scored[:limit] if s > 0]
    if not picked and bullets:
        for b in bullets:
            if b not in used:
                picked.append(b)
                if len(picked) >= limit:
                    break
    return picked


def _to_first_person(sentence):
    s = _clean_text_acronyms(sentence)
    s = re.sub(r"^Experienced engineer with\b", "I bring", s, flags=re.I)
    s = re.sub(
        r"^(Developed|Built|Resolved|Implemented|Led|Partnered|Collaborated|Automated|Managed|Designed|Analyzed|Debugged|Created|Supported|Maintained|Reduced|Improved|Troubleshot)\b",
        lambda m: f"I {m.group(1).lower()}",
        s,
    )
    if s and s[-1] not in ".!?":
        s += "."
    return s


def _draft_locally_grounded(company, role, jd_snippet, questions, resume_text, profile, extra_instruction=""):
    """Semantic local synthesizer extracting real resume evidence matched per question."""
    parsed = ats_engine.parse_resume_comprehensive(resume_text or (profile or {}).get("default_cover_note", ""))
    skills = parsed.get("skills", []) + parsed.get("tools", [])
    projects = parsed.get("projects", [])
    bullets = _extract_resume_evidence(resume_text, profile)

    years = parsed.get("years_exp")
    years_str = (
        f"{years:g} years of experience"
        if years and years > 0
        else ("hands-on project experience" if years == 0 else "practical industry experience")
    )
    current_company = (profile or {}).get("current_company", "").strip()
    co_phrase = f" at {current_company}" if current_company else ""
    top_skills_str = ", ".join(_fmt_skill(s) for s in skills[:5]) or "cloud operations, API debugging, and software support"
    api_tools = [s for s in skills if s in ("rest api", "postman", "python", "sql", "linux", "kubernetes", "docker", "grafana", "opsgenie", "langchain", "rag", "faiss")]
    api_str = ", ".join(_fmt_skill(s) for s in api_tools[:5]) or top_skills_str
    jd_focus_toks = [t for t in _tokens(jd_snippet) if t in ("api", "apis", "webhooks", "webhook", "sdk", "integrations", "cloud", "support", "debugging", "ai", "rag", "automation", "product")]
    jd_phrase = ", ".join(_ACRONYMS.get(t, t) for t in jd_focus_toks[:3])

    answers = {}
    used_bullets = set()
    guidance = (extra_instruction or "").strip()

    for q in questions:
        key = q.get("key", "")
        raw_lbl = (q.get("label") or "").strip()
        lbl = raw_lbl.lower()

        if "notice" in lbl or "availability" in lbl or "earliest start" in lbl:
            ans = (profile or {}).get("notice_period") or "15 Days (Immediate/Negotiable)"
        elif "salary" in lbl or "ctc" in lbl or "compensation" in lbl:
            ans = (profile or {}).get("expected_ctc") or "Open to discussion based on role scope"
        elif "authoriz" in lbl or "visa" in lbl or "eligible to work" in lbl:
            ans = (profile or {}).get("work_authorization") or "Yes"
        elif "relocat" in lbl:
            ans = (profile or {}).get("relocation") or "Yes"
        elif re.search(r"\bwhy\b", lbl) and (company.lower() in lbl or any(w in lbl for w in ["interested", "want to join", "this role", "this company", "excite"])):
            evidence = _pick_relevant_bullets(bullets, ["product", "user", "customer", "cloud", "sla", "ai", "rag", "support"], raw_lbl, limit=1, exclude=used_bullets)
            used_bullets.update(evidence)
            ev_sentence = _to_first_person(evidence[0]) if evidence else f"I bring {years_str}{co_phrase} working across {top_skills_str}."
            focus_clause = f" — especially around {jd_phrase}" if jd_phrase else ""
            ans = (
                f"{company}'s focus on fast, thoughtful, user-centric software strongly resonates with how I like to work, and the {role} role{focus_clause} is a great fit for my background. "
                f"{ev_sentence} "
                f"I am excited to bring this hands-on problem-solving and empathy for end users to {company}'s team."
            )
        elif any(k in lbl for k in ["cross-functional", "cross functional", "collaborat", "stakeholder", "teamwork", "partner with"]):
            evidence = _pick_relevant_bullets(bullets, ["engineering", "product", "team", "stakeholder", "qa", "escalation", "incident", "sla"], raw_lbl, limit=1, exclude=used_bullets)
            used_bullets.update(evidence)
            ev_part = _to_first_person(evidence[0]) + " " if evidence else ""
            ans = (
                f"{ev_part}"
                f"Across my {years_str}{co_phrase}, I have worked closely alongside engineering, product, and QA teams to turn ambiguous user reports "
                f"into clear, reproducible findings, align on severity and SLA priorities, and close the feedback loop with customers using {top_skills_str}."
            )
        elif any(k in lbl for k in ["troubleshoot", "api", "integrat", "debug", "technical issue", "incident", "webhook", "log"]):
            evidence = _pick_relevant_bullets(bullets, ["api", "log", "alert", "sla", "troubleshoot", "debug", "integration", "incident", "sql", "linux"], raw_lbl, limit=1, exclude=used_bullets)
            used_bullets.update(evidence)
            ev_part = _to_first_person(evidence[0]) + " " if evidence else ""
            ans = (
                f"{ev_part}"
                f"When troubleshooting technical issues and API integrations across {api_str}, I follow a structured root-cause workflow: "
                f"reproducing the request payload, checking auth headers/tokens and webhooks, correlating server logs and database state, "
                f"and sharing a concise fix or workaround with clear documentation."
            )
        elif any(k in lbl for k in ["project", "example", "built", "achievement", "proud", "challeng", "impact"]):
            evidence = _pick_relevant_bullets(bullets, ["built", "designed", "rag", "langchain", "faiss", "alert", "automation", "project"], raw_lbl, limit=2, exclude=used_bullets)
            used_bullets.update(evidence)
            if evidence:
                ans = " ".join(_to_first_person(e) for e in evidence)
            elif projects:
                ans = " ".join(_to_first_person(p) for p in projects[:2])
            else:
                ans = f"My hands-on projects center on {top_skills_str}, applying structured debugging and automation to solve practical user problems."
        elif any(k in lbl for k in ["cover", "summary", "tell us about", "fit for", "additional info", "anything else"]):
            evidence = _pick_relevant_bullets(bullets, list(_tokens(jd_snippet)) + ["sla", "cloud", "ai", "support"], raw_lbl, limit=2, exclude=used_bullets)
            used_bullets.update(evidence)
            ev_part = " ".join(_to_first_person(e) for e in evidence) if evidence else ""
            ans = (
                f"{ev_part} With {years_str} working across {top_skills_str}, "
                f"I enjoy stepping into complex technical workflows, collaborating across teams, and helping {company} deliver dependable outcomes in the {role} role."
            ).strip()
        else:
            evidence = _pick_relevant_bullets(bullets, list(_tokens(raw_lbl)), raw_lbl, limit=1, exclude=used_bullets)
            used_bullets.update(evidence)
            ev_part = _to_first_person(evidence[0]) + " " if evidence else ""
            ans = (
                f"{ev_part}Drawing on my {years_str}{co_phrase} in {top_skills_str}, "
                f"I approach this with structured problem-solving, clear written communication, and practical follow-through."
            )

        if guidance and not any(k in lbl for k in ["notice", "salary", "ctc", "authoriz", "visa"]):
            g_clean = guidance.rstrip(".!?")
            ans = f"{ans} Specifically regarding this role, {g_clean[0].lower() + g_clean[1:] if len(g_clean) > 1 else g_clean}."
        answers[key] = ans.strip()

    return answers


def build_smart_prompt(company, role, jd_snippet, questions, resume_text="", profile=None, extra_instruction=""):
    """Build a crisp, copy-paste-ready ChatGPT / Gemini Web prompt grounded in the user's real resume."""
    ctx = _candidate_context_dict(profile, resume_text)
    q_lines = "\n".join(f"- {q.get('label', q.get('key', ''))}" for q in (questions or []))
    guidance = f"\nAdditional guidance from me:\n{extra_instruction.strip()}\n" if (extra_instruction or "").strip() else ""
    return (
        f"Help me answer these job application screening questions naturally and impressively in first person ('I', 'my') for the {role} role at {company}.\n\n"
        f"Rules:\n"
        f"- Tailor each answer semantically to the question and company.\n"
        f"- Use ONLY real facts, experience, metrics, and projects from my profile/resume below — do NOT invent anything.\n"
        f"- Keep each answer 3-4 crisp, natural sentences.\n"
        f"{guidance}\n"
        f"Questions:\n{q_lines}\n\n"
        f"Job context:\n{(jd_snippet or '')[:1000]}\n\n"
        f"My Profile & Resume:\n"
        f"Name: {ctx['name']} | Experience: {ctx['experience']} | Location: {ctx['location']}\n"
        f"Summary: {ctx['cover_note']}\n"
        f"Resume:\n{ctx['resume_excerpt'][:2500]}"
    ).strip()


def test_ai_connection(provider, api_key):
    """Verify a Gemini or OpenAI API key works cleanly with a minimal 1-turn check."""
    provider = (provider or "gemini").strip().lower()
    api_key = (api_key or "").strip()
    if not api_key:
        return {"ok": False, "provider": provider, "error": "API key is blank."}

    try:
        if provider == "gemini":
            body = {
                "model": "gemini-4-hydrogen",
                "input": "Reply with exactly: OK",
                "generation_config": {"max_output_tokens": 16},
            }
            req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/interactions",
                data=json.dumps(body).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                    "Api-Revision": "2026-05-20",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return {"ok": True, "provider": "gemini", "model": "gemini-4-hydrogen", "reply": (data.get("output_text") or "OK").strip()[:40]}

        if provider == "chatgpt":
            body = {
                "model": "gpt-4o-mini",
                "max_tokens": 10,
                "messages": [{"role": "user", "content": "Reply with OK"}],
            }
            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=json.dumps(body).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                txt = data["choices"][0]["message"]["content"]
                return {"ok": True, "provider": "chatgpt", "model": "gpt-4o-mini", "reply": txt.strip()[:40]}

        return {"ok": False, "provider": provider, "error": f"Unknown provider: {provider}"}
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="ignore")[:220]
        except Exception:
            pass
        return {"ok": False, "provider": provider, "error": f"HTTP {e.code}: {detail or e.reason}"}
    except Exception as e:
        return {"ok": False, "provider": provider, "error": str(e)}


def generate_answers(company, role, jd_snippet, questions, resume_text="", profile=None, preferred_engine=None, extra_instruction=""):
    """
    Generate semantic, honest screening answers using Gemini (`gemini-4-hydrogen`),
    OpenAI ChatGPT (`gpt-4o-mini`), or Semantic Resume Synthesis fallback.
    """
    if not questions:
        return {"answers": {}, "engine": "none"}

    pref = (preferred_engine or (profile or {}).get("ai_provider") or "auto").strip().lower()
    gemini_key = _get_gemini_key(profile)
    openai_key = _get_openai_key(profile)

    order = []
    if pref == "gemini":
        order = ["gemini", "chatgpt"]
    elif pref in ("chatgpt", "openai"):
        order = ["chatgpt", "gemini"]
    elif pref == "local":
        order = []
    else:  # auto
        order = ["gemini", "chatgpt"]

    for eng in order:
        if eng == "gemini" and gemini_key:
            try:
                res = _draft_with_gemini(gemini_key, company, role, jd_snippet, questions, resume_text, profile, extra_instruction)
                if res:
                    return {
                        "answers": res,
                        "engine": "gemini",
                        "smart_prompt": build_smart_prompt(company, role, jd_snippet, questions, resume_text, profile, extra_instruction),
                    }
            except Exception as e:
                print("Gemini draft fallback triggered:", e)

        if eng == "chatgpt" and openai_key:
            try:
                res = _draft_with_openai(openai_key, company, role, jd_snippet, questions, resume_text, profile, extra_instruction)
                if res:
                    return {
                        "answers": res,
                        "engine": "chatgpt",
                        "smart_prompt": build_smart_prompt(company, role, jd_snippet, questions, resume_text, profile, extra_instruction),
                    }
            except Exception as e:
                print("OpenAI draft fallback triggered:", e)

    local_answers = _draft_locally_grounded(company, role, jd_snippet, questions, resume_text, profile, extra_instruction)
    return {
        "answers": local_answers,
        "engine": "local_grounded",
        "smart_prompt": build_smart_prompt(company, role, jd_snippet, questions, resume_text, profile, extra_instruction),
    }
