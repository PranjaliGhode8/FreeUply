"""Validation suite for FreeUply's Transferable Skills & Dynamic Career Role Matching Engine."""

import json
from unittest.mock import MagicMock, patch
import career_matcher


def run_tests():
    # 1. Profile A: Product & Technical Support
    profile_a = (
        "Candidate A. B.Tech Computer Science. 2.5 years of experience as Product Support Engineer. "
        "Responsibilities: Troubleshooting production issues, understanding application behaviour, "
        "customer and product support, REST API debugging, SQL log analysis, SLA management, cross-functional escalations."
    )
    res_a = career_matcher.discover_related_roles(profile_a, use_ai=False)
    titles_a = [r["title"] for r in res_a["recommended_roles"]]
    print("1. Profile A top roles:", titles_a[:8])
    assert any("Product Support" in t for t in titles_a)
    assert any("Technical Support" in t for t in titles_a)
    assert any("Application Support" in t for t in titles_a)
    assert any("Production Support" in t for t in titles_a)
    assert any("L2 Support" in t for t in titles_a)
    assert any("Customer Success" in t or "Implementation" in t or "Technical Operations" in t for t in titles_a)
    top_tier_a = {r["title"]: r["tier"] for r in res_a["recommended_roles"]}
    assert top_tier_a.get("Product Support Engineer") in ("High Match", "Transferable Match")

    # 2. Profile B: Infrastructure & DevOps Fundamentals (distinguish foundational vs professional depth)
    profile_b = (
        "Candidate B. B.E. Information Technology. Fresher with 0 years experience. "
        "Technical Skills (Fundamentals & Academic Projects): Linux fundamentals, Git and GitHub, Docker basics, "
        "CI/CD pipeline project, AWS fundamentals, networking, monitoring and logging, troubleshooting."
    )
    res_b = career_matcher.discover_related_roles(profile_b, use_ai=False)
    cap_b = res_b["capabilities"]
    by_title_b = {r["title"]: r for r in res_b["recommended_roles"]}
    print("2. Profile B foundational skills:", cap_b["foundational_skills"])
    print("2. Profile B DevOps vs Junior DevOps:", {k: (v["tier"], v["compatibility_score"]) for k, v in by_title_b.items() if "DevOps" in k or "SRE" in k or "Cloud" in k})
    assert len(cap_b["foundational_skills"]) >= 3
    assert "Junior DevOps Engineer" in by_title_b or "Cloud Support Engineer" in by_title_b
    # Knowing fundamentals must NOT rate mid/senior DevOps or SRE as High Match
    if "DevOps Engineer" in by_title_b:
        assert by_title_b["DevOps Engineer"]["tier"] != "High Match", f"Inflated mid DevOps score: {by_title_b['DevOps Engineer']}"
    if "Site Reliability Engineer (SRE)" in by_title_b:
        assert by_title_b["Site Reliability Engineer (SRE)"]["tier"] != "High Match"

    # 3. Multi-path candidate (Cloud Support + Python + Generative AI RAG projects) against diverse ATS jobs
    multi_resume = (
        "Candidate C. B.Tech Computer Science. 3 years experience in Cloud & Production Support. "
        "Resolved production incidents, maintained SLA, debugged REST APIs with SQL and Linux, Kubernetes, Grafana. "
        "Built Generative AI RAG document QA project with Python, LangChain, FAISS."
    )
    sample_jobs = [
        {
            "id": "j1", "title": "Technical Operations Engineer", "company": "CloudOps Co",
            "location": "Remote", "direct_apply_url": "https://boards.greenhouse.io/example/jobs/1",
            "skills": ["linux", "monitoring", "sql", "incident management", "python"],
            "jd_full": "Manage production operations, troubleshoot incidents, monitor telemetry with Grafana, write Python scripts.",
            "recommended_exp": "2-4 years", "hours_ago": 3,
        },
        {
            "id": "j2", "title": "Solutions Engineer", "company": "APICorp",
            "location": "Remote", "direct_apply_url": "https://jobs.ashbyhq.com/example/12345678-1234-1234-1234-1234567890ab",
            "skills": ["rest api", "sql", "python", "troubleshooting"],
            "jd_full": "Work cross-functionally with customers, troubleshoot APIs, SQL databases, and technical escalations.",
            "recommended_exp": "1-3 years", "hours_ago": 5,
        },
        {
            "id": "j3", "title": "Senior Staff DevOps Architect", "company": "BigScale",
            "location": "Remote", "direct_apply_url": "https://jobs.lever.co/example/11111111-1111-1111-1111-111111111111",
            "skills": ["kubernetes", "terraform", "aws"],
            "jd_full": "Lead 10+ years global infrastructure architecture.",
            "recommended_exp": "8-12 years", "hours_ago": 2,
        },
        {
            "id": "j4", "title": "Senior Accounting Manager", "company": "FinanceCo",
            "location": "Remote", "direct_apply_url": "https://jobs.lever.co/example/22222222-2222-2222-2222-222222222222",
            "skills": ["sql", "excel"],
            "jd_full": "Manage CPA audits, tax filings, payroll ledger, and SQL financial reporting.",
            "recommended_exp": "5+ years", "hours_ago": 1,
        },
    ]
    matched = career_matcher.score_and_explain_jobs(multi_resume, sample_jobs, limit=10)
    matched_titles = [j["title"] for j in matched["jobs"]]
    print("3. Matched jobs:", [(j["title"], j["match_tier"], j["why_it_matches"]) for j in matched["jobs"]])
    for j in matched["jobs"]:
        assert "match_score" not in j and "ats_breakdown" not in j, "ATS scoring fields must be removed"
    assert "Technical Operations Engineer" in matched_titles
    assert "Solutions Engineer" in matched_titles
    assert "Senior Accounting Manager" not in matched_titles, "Irrelevant keyword-trap role should be filtered out"
    for j in matched["jobs"]:
        assert j["why_it_matches"] and j["match_tier"] and j["matched_via_role"]
        if j["title"] == "Senior Staff DevOps Architect":
            assert j["match_tier"] != "High Match"

    # 4. LLM Career Discovery Contract + Seniority Safeguard
    mock_gem = MagicMock()
    mock_gem.__enter__.return_value.read.return_value = json.dumps({
        "output_text": json.dumps({
            "roles": [
                {
                    "title": "Forward Deployed Support Engineer",
                    "tier": "High Match",
                    "compatibility_score": 84,
                    "matched_skills": ["REST API", "SQL", "Python"],
                    "skills_to_learn": ["Terraform"],
                    "search_terms": ["forward deployed", "support engineer"],
                    "why_relevant": "Combines customer API troubleshooting with Python scripting.",
                },
                {
                    "title": "Senior Principal Architect",
                    "tier": "High Match",
                    "compatibility_score": 95,
                    "matched_skills": ["Python"],
                    "skills_to_learn": ["System Architecture"],
                    "why_relevant": "Inflated test title",
                },
            ]
        })
    }).encode()
    with patch("urllib.request.urlopen", return_value=mock_gem):
        res_ai = career_matcher.discover_related_roles(profile_b, profile={"gemini_api_key": "AIza-fake", "ai_provider": "gemini"}, use_ai=True)
        ai_map = {r["title"]: r for r in res_ai["recommended_roles"]}
        assert res_ai["engine"] == "gemini"
        assert "Forward Deployed Support Engineer" in ai_map
        assert ai_map["Senior Principal Architect"]["tier"] == "Career Transition"
        assert ai_map["Senior Principal Architect"]["compatibility_score"] <= 49
        print("4. LLM discovery + anti-inflation seniority cap PASSED!")

    print("\nALL 4 TRANSFERABLE SKILLS & CAREER MATCHING TESTS PASSED!")


if __name__ == "__main__":
    run_tests()
