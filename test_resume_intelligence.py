"""
End-to-end Acceptance Test Suite for FreeUply Resume Intelligence, Primary Role Classification,
Individual Per-Job ATS Scoring, Geo-Location Prioritization, and Confirmed Profile Overrides.

Covers 5 distinct professional backgrounds + 4 edge cases across BOTH Python & Client-Side JS:
  1. UI Developer (Pune, India — with secondary SQL, Jira, REST API keywords)
  2. Frontend Developer (Bengaluru, India — React, TypeScript, Next.js)
  3. Product Support Engineer (Pune, India — Incident Management, SQL, REST API, SLA)
  4. Backend Developer (Hyderabad, India — Java, Spring Boot, PostgreSQL, Microservices)
  5. DevOps Engineer (Mumbai, India — Kubernetes, Terraform, AWS, CI/CD, Docker)
  Edge Cases:
  - Incomplete resume & insufficient JD ("Limited Assessment", no fake 53%)
  - Multiple previous roles (QA Engineer -> Frontend Developer)
  - Career transition & pinned target roles / pinned skills override
  - Missing location information (no fabricated city, defaults to 'all')
"""

import ats_engine
import career_matcher


UI_DEV_RESUME = """Aarav Kulkarni
UI Developer | Pune, Maharashtra, India | +91 9823012345 | aarav.ui@example.com

Professional Summary
UI Developer with 3 years of experience building responsive web interfaces, reusable UI component libraries,
and pixel-perfect design-to-code web applications with WCAG web accessibility.

Work Experience
UI Developer — PixelCraft Digital, Pune (Jan 2023 – Present)
• Built responsive UI components using HTML5, CSS3, SASS, Tailwind CSS, JavaScript, and React.js.
• Consumed REST API endpoints, queried basic SQL reports for dashboard widgets, and tracked sprints in Jira and Git.

Web UI Developer — WebStudio Labs, Pune (Jan 2022 – Dec 2022)
• Developed cross-browser single page applications with Bootstrap, JavaScript, and Figma handoffs.

Projects
Design System Component Kit — Reusable accessible UI components in React, TypeScript, and Storybook.

Education
B.E. in Computer Science, Savitribai Phule Pune University, 2021
"""

FRONTEND_RESUME = """Sneha Nair
Senior Frontend Developer
Location: Bengaluru, Karnataka, India

4.5 years of experience architecting high-performance React and Next.js web applications.

Experience
Frontend Developer — FinStack India (2021 – Present)
• Engineered state management with TypeScript, React, Next.js, Redux, Tailwind CSS, Vite, and GraphQL.
• Wrote end-to-end tests using Cypress and Jest; collaborated via GitHub and Jira.

Education
B.Tech Information Technology, 2020
"""

SUPPORT_RESUME = """Rohan Deshmukh
Product Support Engineer | Pune, India

2.5 years of experience in SaaS Product Support and Production Incident Management.

Work Experience
Product Support Engineer — CloudDesk SaaS (2022 – Present)
• Resolved L2/L3 production incidents, maintained 99.9% SLA compliance, and performed Root Cause Analysis (RCA).
• Debugged customer REST API integrations, ran SQL log analysis on PostgreSQL, and managed escalations in Jira and ServiceNow.

Education
B.E. Computer Engineering, 2021
"""

BACKEND_RESUME = """Vikram Reddy
Backend Developer | Hyderabad, India

3.5 years of experience designing distributed backend services and RESTful APIs.

Work Experience
Backend Software Engineer — ScalePay Systems (2021 – Present)
• Built high-throughput microservices using Java, Spring Boot, PostgreSQL, Redis, Kafka, and Docker.
• Designed schema migrations, authentication endpoints, and REST APIs.

Education
B.Tech in Computer Science, 2021
"""

DEVOPS_RESUME = """Meera Joshi
DevOps Engineer | Mumbai, India

4 years of experience in Cloud Infrastructure, Kubernetes orchestration, and CI/CD automation.

Experience
DevOps Engineer — InfraCloud Ops (2021 – Present)
• Automated AWS infrastructure using Terraform, Ansible, Docker, and Kubernetes.
• Built CI/CD pipelines with GitHub Actions and Jenkins; configured Prometheus and Grafana observability on Linux.

Education
B.E. Information Technology, 2020
"""

DIVERSE_JOBS = [
    {
        "id": "job_ui_pune",
        "title": "UI Developer (React & Tailwind)",
        "company": "PuneTech SaaS",
        "location": "Pune, Maharashtra, India",
        "source": "Greenhouse",
        "recommended_exp": "2-4 years",
        "jd_full": (
            "Looking for a UI Developer in Pune to build responsive UI components and pixel-perfect user interfaces. "
            "Required skills: HTML5, CSS3, SASS, Tailwind CSS, JavaScript, React, responsive design, web accessibility (WCAG), Git. "
            "Qualification: Bachelor or B.E. in Computer Science."
        ),
    },
    {
        "id": "job_fe_india_remote",
        "title": "Frontend Engineer",
        "company": "Groww",
        "location": "Bengaluru, India (Hybrid)",
        "source": "Greenhouse",
        "recommended_exp": "2-5 years",
        "jd_full": (
            "Build high-performance web applications and frontend architecture. "
            "Required: JavaScript, TypeScript, React, Next.js, Redux, CSS3, Webpack, Cypress. "
            "Qualification: B.Tech / B.E. in Computer Science."
        ),
    },
    {
        "id": "job_fe_us_only",
        "title": "Frontend Developer",
        "company": "USCorp",
        "location": "Remote, United States",
        "source": "Ashby",
        "recommended_exp": "2-4 years",
        "jd_full": (
            "Must reside in the U.S. Build React, TypeScript, HTML5, CSS3 user interfaces and responsive design systems."
        ),
    },
    {
        "id": "job_fe_australia",
        "title": "Frontend UI Engineer",
        "company": "AusCloud",
        "location": "Sydney, Australia",
        "source": "Greenhouse",
        "recommended_exp": "2-4 years",
        "jd_full": (
            "On-site in Sydney. Required: HTML, CSS, JavaScript, React, responsive design, UI component development."
        ),
    },
    {
        "id": "job_support_pune",
        "title": "Product Support Engineer",
        "company": "BrowserStack",
        "location": "Pune, India",
        "source": "Greenhouse",
        "recommended_exp": "2-4 years",
        "jd_full": (
            "Troubleshoot production SaaS issues, handle P1 incident response, SLA management, root cause analysis, "
            "REST API debugging, SQL queries, Linux log analysis, Jira, and ServiceNow escalations. B.E. / B.Tech."
        ),
    },
    {
        "id": "job_backend_hyd",
        "title": "Backend Engineer (Java / Spring Boot)",
        "company": "Razorpay",
        "location": "Hyderabad, India",
        "source": "Greenhouse",
        "recommended_exp": "3-5 years",
        "jd_full": (
            "Design backend services and microservice architecture using Java, Spring Boot, PostgreSQL, Redis, Kafka, "
            "RESTful API endpoints, and Docker. B.Tech Computer Science."
        ),
    },
    {
        "id": "job_devops_mum",
        "title": "DevOps & Kubernetes Engineer",
        "company": "Paytm",
        "location": "Mumbai, India",
        "source": "Lever",
        "recommended_exp": "3-5 years",
        "jd_full": (
            "Manage AWS cloud infrastructure, Kubernetes clusters, Docker containers, Terraform IaC, CI/CD pipelines "
            "with GitHub Actions and Jenkins, Linux administration, Prometheus, and Grafana monitoring."
        ),
    },
    {
        "id": "job_sparse_jd",
        "title": "UI Developer",
        "company": "BriefBoard Co",
        "location": "India (Remote)",
        "source": "SmartRecruiters",
        "recommended_exp": "See job posting",
        "jd_full": "UI Developer opening at BriefBoard Co.",
    },
]


def run_all_tests():
    # 1. UI Developer Classification & Secondary Keyword Immunity
    ui_parsed = ats_engine.parse_resume_comprehensive(UI_DEV_RESUME)
    assert ui_parsed["primary_title"] == "UI Developer", f"Got {ui_parsed['primary_title']}"
    assert ui_parsed["primary_domain"] == "frontend_ui", f"Got {ui_parsed['primary_domain']}"
    assert "html" in ui_parsed["core_skills"] and "css" in ui_parsed["core_skills"] and "react" in ui_parsed["core_skills"]
    # SQL, Jira, REST API must be classified as secondary for a UI Developer!
    for sec in ("sql", "jira", "rest api"):
        assert sec in ui_parsed["secondary_skills"], f"Expected {sec} in secondary_skills, got core={ui_parsed['core_skills']}"
        assert sec not in ui_parsed["core_skills"]

    ui_disc = career_matcher.discover_related_roles(UI_DEV_RESUME, use_ai=False)
    ui_rec_titles = [r["title"] for r in ui_disc["recommended_roles"]]
    print("1. UI Developer discovered roles:", ui_rec_titles)
    assert ui_rec_titles[0] == "UI Developer", f"Expected UI Developer #1, got {ui_rec_titles}"
    assert not any("Support" in t for t in ui_rec_titles), f"UI Developer misclassified into Support: {ui_rec_titles}"

    # 2. Location Detection & Default Geo-Filtering for Pune Applicant
    assert ui_parsed["location"]["city"] == "Pune"
    assert ui_parsed["location"]["country"] == "India"
    ui_matched = career_matcher.score_and_explain_jobs(UI_DEV_RESUME, DIVERSE_JOBS, discovery=ui_disc)
    ui_jobs = ui_matched["jobs"]
    ui_job_ids = [j["id"] for j in ui_jobs]
    print("2. UI Developer matched job IDs (Pune default):", [(j["id"], j["location"], j["match_score"], j["assessment_status"]) for j in ui_jobs])
    assert "job_ui_pune" in ui_job_ids
    assert "job_fe_india_remote" in ui_job_ids
    assert "job_support_pune" not in ui_job_ids, "Product Support job leaked into UI Developer matches via secondary tools!"
    # US-only remote and Sydney Australia must NOT appear by default for Pune applicant!
    assert "job_fe_us_only" not in ui_job_ids, "US-restricted remote job leaked into Pune default results!"
    assert "job_fe_australia" not in ui_job_ids, "Australia job leaked into Pune default results!"
    # Pune job must rank ahead of Bengaluru job
    assert ui_job_ids.index("job_ui_pune") < ui_job_ids.index("job_fe_india_remote")

    # 3. Individual Per-Job ATS Scores & Unique Explanations + Limited JD Handling
    by_id = {j["id"]: j for j in ui_jobs}
    score_pune_ui = by_id["job_ui_pune"]["match_score"]
    score_blr_fe = by_id["job_fe_india_remote"]["match_score"]
    assert score_pune_ui != score_blr_fe, f"Expected distinct scores, got {score_pune_ui} vs {score_blr_fe}"
    assert score_pune_ui >= 80 and 45 <= score_blr_fe < score_pune_ui
    assert by_id["job_ui_pune"]["why_it_matches"] != by_id["job_fe_india_remote"]["why_it_matches"]
    assert "PuneTech SaaS" in by_id["job_ui_pune"]["why_it_matches"]
    assert "Groww" in by_id["job_fe_india_remote"]["why_it_matches"]

    # Sparse JD must NOT get a fake 53% score!
    assert "job_sparse_jd" in by_id
    assert by_id["job_sparse_jd"]["insufficient_jd"] is True
    assert by_id["job_sparse_jd"]["match_score"] is None
    assert by_id["job_sparse_jd"]["assessment_status"] == "Limited Assessment"
    print("3. Individual scores verified:", score_pune_ui, "vs", score_blr_fe, "| Sparse JD:", by_id["job_sparse_jd"]["match_score"])

    # 4. Verify the other 4 professions (Frontend, Product Support, Backend, DevOps)
    fe_disc = career_matcher.discover_related_roles(FRONTEND_RESUME, use_ai=False)
    assert fe_disc["capabilities"]["primary_domain"] == "frontend_ui"
    assert fe_disc["capabilities"]["location"]["city"] == "Bengaluru"
    assert any("Frontend" in r["title"] or "React" in r["title"] for r in fe_disc["recommended_roles"][:2])

    sup_disc = career_matcher.discover_related_roles(SUPPORT_RESUME, use_ai=False)
    assert sup_disc["capabilities"]["primary_domain"] == "support_ops"
    assert sup_disc["recommended_roles"][0]["title"] == "Product Support Engineer"
    sup_jobs = career_matcher.score_and_explain_jobs(SUPPORT_RESUME, DIVERSE_JOBS, discovery=sup_disc)["jobs"]
    assert sup_jobs[0]["id"] == "job_support_pune" and sup_jobs[0]["match_score"] >= 80

    be_disc = career_matcher.discover_related_roles(BACKEND_RESUME, use_ai=False)
    assert be_disc["capabilities"]["primary_domain"] == "backend_software"
    assert be_disc["capabilities"]["location"]["city"] == "Hyderabad"
    be_jobs = career_matcher.score_and_explain_jobs(BACKEND_RESUME, DIVERSE_JOBS, discovery=be_disc)["jobs"]
    assert be_jobs[0]["id"] == "job_backend_hyd" and be_jobs[0]["match_score"] >= 80

    do_disc = career_matcher.discover_related_roles(DEVOPS_RESUME, use_ai=False)
    assert do_disc["capabilities"]["primary_domain"] == "devops_cloud"
    assert do_disc["capabilities"]["location"]["city"] == "Mumbai"
    do_jobs = career_matcher.score_and_explain_jobs(DEVOPS_RESUME, DIVERSE_JOBS, discovery=do_disc)["jobs"]
    assert do_jobs[0]["id"] == "job_devops_mum" and do_jobs[0]["match_score"] >= 80
    print("4. All 5 professional archetypes (UI, Frontend, Support, Backend, DevOps) verified!")

    # 5. Edge Cases: Multiple Previous Roles, Confirmed Profile Pinning/Transition, Missing Location, Incomplete Resume
    multi_role_resume = """Priya Sharma
Frontend Developer
Experience
Frontend Developer — WebCo (2023 – Present)
Built React, TypeScript, HTML5, CSS3 user interfaces.
QA Automation Engineer — TestLab (2021 – 2023)
Wrote Selenium and Postman API tests.
"""
    mr_parsed = ats_engine.parse_resume_comprehensive(multi_role_resume)
    assert mr_parsed["primary_title"] == "Frontend Developer"
    assert "QA Automation Engineer" in mr_parsed["previous_titles"]
    # Missing location must NOT fabricate a city or country
    assert mr_parsed["location"]["city"] == "" and mr_parsed["location"]["country"] == ""
    assert mr_parsed["location"]["filter_value"] == "all"

    # Confirmed Editable Profile override: UI Developer pins "Full-Stack Software Engineer" + adds Node.js + changes location to Global
    confirmed_override = {
        "primary_title": "Full-Stack Software Engineer",
        "target_roles": ["Full-Stack Software Engineer", "React / Next.js Developer"],
        "pinned_roles": ["Full-Stack Software Engineer"],
        "core_skills": ["react", "typescript", "node.js", "html", "css", "postgresql"],
        "pinned_skills": ["react", "node.js"],
        "secondary_skills": ["jira", "git"],
        "years_exp": 3.5,
        "career_transition": "Full-Stack Software Engineer",
    }
    ov_disc = career_matcher.discover_related_roles(UI_DEV_RESUME, use_ai=False, confirmed_profile=confirmed_override)
    assert ov_disc["recommended_roles"][0]["title"] == "Full-Stack Software Engineer"
    assert ov_disc["recommended_roles"][0]["pinned"] is True
    # Allowing applicant to switch location filter to 'all' unlocks US/Australia jobs
    ov_global_jobs = career_matcher.score_and_explain_jobs(
        UI_DEV_RESUME, DIVERSE_JOBS, confirmed_profile=confirmed_override, location_filter="all"
    )["jobs"]
    ov_global_ids = [j["id"] for j in ov_global_jobs]
    assert "job_fe_us_only" in ov_global_ids and "job_fe_australia" in ov_global_ids

    # Incomplete resume
    inc_parsed = ats_engine.parse_resume_comprehensive("Rahul\nHTML CSS")
    assert inc_parsed["years_exp"] is None
    assert inc_parsed["qualifications"] == []
    print("5. All edge cases (multi-role, missing location, confirmed profile pinning/transition, global unlock, incomplete resume) PASSED!")
    print("\nALL ACCEPTANCE TESTS PASSED 100%!")


if __name__ == "__main__":
    run_all_tests()
