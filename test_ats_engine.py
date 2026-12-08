"""Validation suite for ats_engine.py across 7 real-world recruitment scenarios."""

import ats_engine

SUPPORT_JOB = {
    "title": "Production Support Engineer",
    "recommended_exp": "2-4 years",
    "jd_full": (
        "We are looking for a Production Support Engineer with 2-4 years of experience. "
        "Required: SQL, Linux, Incident Management, Root Cause Analysis, Kubernetes, Grafana, Opsgenie. "
        "Responsibilities: Handle P0/P1 incident response, SLA management, log analysis, and Python automation scripting. "
        "Qualification: B.Tech or Bachelor degree in Computer Science or Engineering. "
        "Preferred: AWS Certified, Terraform."
    ),
    "skills": ["Production Support", "SQL", "Linux", "Kubernetes", "Grafana", "Opsgenie"],
}


def run_tests():
    # 1. Strong candidate match
    strong_resume = (
        "Pranjali Ghode. B.Tech in Computer Science. 3 years of experience as Production Support Engineer. "
        "Skills: SQL, Linux, Incident Management, Root Cause Analysis, SLA, Kubernetes, Grafana, Opsgenie, Python automation scripting, log analysis. "
        "AWS Certified Solutions Architect."
    )
    res_strong = ats_engine.evaluate_ats_compatibility(
        ats_engine.parse_resume_comprehensive(strong_resume), SUPPORT_JOB
    )
    print("1. Strong match:", res_strong["overall"], "| missing:", res_strong["missing_mandatory_skills"])
    assert res_strong["overall"] >= 80, f"Expected >=80, got {res_strong}"

    # 2. Partial candidate match
    partial_resume = (
        "Candidate. B.E. Engineering. 2 years experience in Application Support. "
        "Skills: SQL, Linux, troubleshooting, monitoring."
    )
    res_partial = ats_engine.evaluate_ats_compatibility(
        ats_engine.parse_resume_comprehensive(partial_resume), SUPPORT_JOB
    )
    print("2. Partial match:", res_partial["overall"], "| missing:", res_partial["missing_mandatory_skills"])
    assert 45 <= res_partial["overall"] < res_strong["overall"], f"Expected partial < strong, got {res_partial}"

    # 3. Poor candidate match
    poor_resume = (
        "Graphic Designer with 1 year experience in Photoshop, Illustrator, and social media branding. "
        "B.A. in Fine Arts."
    )
    res_poor = ats_engine.evaluate_ats_compatibility(
        ats_engine.parse_resume_comprehensive(poor_resume), SUPPORT_JOB
    )
    print("3. Poor match:", res_poor["overall"], "| missing:", res_poor["missing_mandatory_skills"])
    assert res_poor["overall"] <= 35, f"Expected <=35, got {res_poor}"

    # 4. Matching skills but insufficient experience
    junior_resume = (
        "Fresher with 0 years experience. B.Tech Computer Science. "
        "Built projects using SQL, Linux, Kubernetes, Grafana, Opsgenie, Python, incident management, root cause analysis."
    )
    res_junior = ats_engine.evaluate_ats_compatibility(
        ats_engine.parse_resume_comprehensive(junior_resume), SUPPORT_JOB
    )
    print("4. Matching skills + low exp:", res_junior["overall"], "| exp:", res_junior["experience"])
    assert res_junior["experience"]["score"] < 50
    assert res_junior["overall"] < res_strong["overall"]

    # 5. Matching experience but missing critical technical skills
    wrong_stack_resume = (
        "5 years of experience in Technical Support and SLA management. B.Tech Computer Science. "
        "Worked on Windows Server, Active Directory, Zendesk ticketing."
    )
    res_wrong_stack = ats_engine.evaluate_ats_compatibility(
        ats_engine.parse_resume_comprehensive(wrong_stack_resume), SUPPORT_JOB
    )
    print("5. Matching exp + missing tech skills:", res_wrong_stack["overall"], "| missing:", res_wrong_stack["missing_mandatory_skills"])
    assert res_wrong_stack["experience"]["score"] >= 80
    assert len(res_wrong_stack["missing_mandatory_skills"]) >= 3
    assert res_wrong_stack["overall"] < 65

    # 6. Transferable skills with different terminology (PostgreSQL vs SQL, PagerDuty vs Opsgenie, Datadog vs Grafana, Rancher vs Kubernetes)
    transferable_resume = (
        "B.Tech Computer Science. 3 years experience in Application Support. "
        "Tools: PostgreSQL, Linux, Rancher, Datadog, PagerDuty, Python scripting, troubleshooting, log analysis."
    )
    res_transfer = ats_engine.evaluate_ats_compatibility(
        ats_engine.parse_resume_comprehensive(transferable_resume), SUPPORT_JOB
    )
    print("6. Transferable skills:", res_transfer["overall"], "| strengths:", res_transfer["key_strengths"])
    assert res_transfer["overall"] > res_wrong_stack["overall"]
    assert res_transfer["overall"] < res_strong["overall"], "Transferable skills should score lower than exact matches"

    # 7. Insufficient data warning on sparse resume / incomplete JD
    sparse_res = ats_engine.evaluate_ats_compatibility(
        ats_engine.parse_resume_comprehensive("Python"),
        {"title": "Engineer", "jd_full": "Join our team."}
    )
    print("7. Insufficient data:", sparse_res["overall"], "| warning:", sparse_res["insufficient_data_warning"])
    assert sparse_res["insufficient_data_warning"] != ""

    print("\nALL 7 ATS VALIDATION SCENARIOS PASSED!")


if __name__ == "__main__":
    run_tests()
