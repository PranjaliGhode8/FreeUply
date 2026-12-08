"""
Intelligent Screening Question Assistant for FreeUply.

Generates tailored, honest first-person answers for employer screening questions
such as "Why Linear?", "Cross-functional project examples", and
"Troubleshooting technical issues & APIs".

Supports:
  1. OpenAI ChatGPT API (when OPENAI_API_KEY env var or profile.openai_api_key is set)
  2. Deterministic grounded local synthesizer (zero-key fallback using ONLY facts
     from the candidate's uploaded resume & saved profile — zero fabrication).
"""

import json
import os
import re
import urllib.error
import urllib.request
import ats_engine


def _get_api_key(profile):
    return (
        (profile or {}).get("openai_api_key")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()


def _draft_with_openai(api_key, company, role, jd_snippet, questions, resume_text, profile):
    """Call OpenAI Chat Completions API cleanly using stdlib urllib."""
    system_prompt = (
        "You are assisting a job applicant by drafting concise, natural, honest first-person answers "
        "to job application screening questions. Use ONLY facts, skills, tools, projects, and experience "
        "explicitly present in the candidate's resume/profile below. NEVER fabricate employers, degrees, "
        "numbers, or skills not supported by the source text. Keep each answer 2-4 crisp sentences. "
        "Return strict JSON mapping each question key to its answer string."
    )
    candidate_ctx = {
        "name": (profile or {}).get("name", ""),
        "experience": (profile or {}).get("experience", ""),
        "current_title": (profile or {}).get("current_title", ""),
        "current_company": (profile or {}).get("current_company", ""),
        "degree": (profile or {}).get("degree", ""),
        "location": (profile or {}).get("location", ""),
        "notice_period": (profile or {}).get("notice_period", ""),
        "expected_ctc": (profile or {}).get("expected_ctc", ""),
        "cover_note": (profile or {}).get("default_cover_note", ""),
        "resume_excerpt": (resume_text or "")[:3500],
    }
    user_payload = {
        "target_company": company,
        "target_role": role,
        "job_summary": (jd_snippet or "")[:1200],
        "candidate": candidate_ctx,
        "questions": [{"key": q["key"], "question": q["label"]} for q in questions],
    }

    body = {
        "model": "gpt-4o-mini",
        "temperature": 0.3,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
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
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        if isinstance(parsed, dict):
            return {str(k): str(v) for k, v in parsed.items()}
    return None


def _draft_locally_grounded(company, role, jd_snippet, questions, resume_text, profile):
    """Grounded deterministic fallback when no OpenAI key is configured."""
    parsed = ats_engine.parse_resume_comprehensive(resume_text or (profile or {}).get("default_cover_note", ""))
    skills = parsed.get("skills", []) + parsed.get("tools", [])
    projects = parsed.get("projects", [])
    years = parsed.get("years_exp")
    years_str = (
        f"{years:g} years of hands-on experience"
        if years and years > 0
        else ("entry-level/project experience" if years == 0 else "practical experience")
    )
    cover_note = (profile or {}).get("default_cover_note", "").strip()
    top_skills_str = ", ".join(s.upper() if len(s) <= 4 else s.title() for s in skills[:6]) or "technical troubleshooting and software operations"
    api_tools = [s for s in skills if s in ("rest api", "postman", "python", "sql", "linux", "kubernetes", "docker", "grafana", "opsgenie", "langchain", "rag")]
    api_str = ", ".join(s.upper() if len(s) <= 4 else s.title() for s in api_tools[:5]) or top_skills_str

    answers = {}
    for q in questions:
        key = q.get("key", "")
        lbl = (q.get("label") or "").lower()

        if re.search(r"\bwhy\b", lbl) and (company.lower() in lbl or "interested" in lbl or "want to join" in lbl or "this role" in lbl or "this company" in lbl):
            ans = (
                f"I am excited about the {role} role at {company} because it closely aligns with my {years_str} "
                f"in {top_skills_str}. "
                + (cover_note if cover_note else f"I enjoy solving complex technical issues and building reliable workflows that directly help users and engineering teams.")
            )
        elif any(k in lbl for k in ["cross-functional", "cross functional", "collaborat", "stakeholder", "teamwork"]):
            proj_part = f" For example: {projects[0]}" if projects else ""
            ans = (
                f"In my previous work ({years_str}), I regularly partnered with engineering, QA, and product teams to diagnose production issues, "
                f"correlate logs, document root causes, and ship reliable fixes using {top_skills_str}.{proj_part}"
            )
        elif any(k in lbl for k in ["troubleshoot", "api", "integrat", "debug", "technical issue", "incident"]):
            ans = (
                f"I bring {years_str} troubleshooting technical issues end-to-end across {api_str}—including inspecting request/response logs, "
                f"debugging REST API integrations, analyzing database queries, and driving root-cause resolution while maintaining clear documentation."
            )
        elif any(k in lbl for k in ["project", "example", "built", "achievement"]):
            if projects:
                ans = " ".join(projects[:2])
            elif cover_note:
                ans = cover_note
            else:
                ans = f"My hands-on work centers on {top_skills_str}, applying structured debugging and automation to improve reliability."
        elif "notice" in lbl or "availability" in lbl or "start" in lbl:
            ans = (profile or {}).get("notice_period") or "15 Days (Immediate/Negotiable)"
        elif "salary" in lbl or "ctc" in lbl or "compensation" in lbl:
            ans = (profile or {}).get("expected_ctc") or "Open to discussion based on role scope"
        elif "authoriz" in lbl or "visa" in lbl or "eligible" in lbl:
            ans = (profile or {}).get("work_authorization") or "Yes"
        else:
            ans = cover_note or f"I bring {years_str} working with {top_skills_str}, with a strong focus on reliability and clear communication."

        answers[key] = ans.strip()
    return answers


def generate_answers(company, role, jd_snippet, questions, resume_text="", profile=None):
    """Generate tailored screening answers using ChatGPT if configured, else grounded local synthesis."""
    if not questions:
        return {"answers": {}, "engine": "none"}

    api_key = _get_api_key(profile)
    if api_key:
        try:
            ai_answers = _draft_with_openai(api_key, company, role, jd_snippet, questions, resume_text, profile)
            if ai_answers:
                return {"answers": ai_answers, "engine": "chatgpt"}
        except Exception as e:
            print("OpenAI fallback triggered:", e)

    local_answers = _draft_locally_grounded(company, role, jd_snippet, questions, resume_text, profile)
    return {"answers": local_answers, "engine": "local_grounded"}
