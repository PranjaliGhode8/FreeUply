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
    "frontend_and_ui_engineering": {
        "label": "Frontend, Web UI & Component Engineering",
        "signals": {
            "html", "css", "sass", "scss", "tailwind css", "bootstrap",
            "javascript", "typescript", "react", "next.js", "vue.js", "angular",
            "svelte", "redux", "zustand", "responsive design", "web accessibility",
            "wcag", "webpack", "vite", "storybook", "ui development",
            "frontend development", "frontend_ui_development",
        },
    },
    "fullstack_web_engineering": {
        "label": "Full-Stack Web & Application Engineering",
        "signals": {
            "javascript", "typescript", "react", "next.js", "node.js",
            "express.js", "nestjs", "graphql", "rest api", "postgresql",
            "mongodb", "frontend_ui_development", "backend_api_development",
        },
    },
    "software_and_backend_engineering": {
        "label": "Software & API Engineering",
        "signals": {
            "python", "java", "golang", "rust", "c#", "node.js", "spring boot",
            "django", "fastapi", "flask", "express.js", "nestjs", "rest api",
            "microservices", "sql", "postgresql", "mongodb", "redis", "kafka",
            "backend_api_development",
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
        "title": "UI Developer",
        "domain": "frontend_ui",
        "search_terms": ["ui developer", "user interface developer", "web ui developer", "frontend ui"],
        "clusters": ["frontend_and_ui_engineering", "product_and_ux_design"],
        "core_skills": ["html", "css", "javascript", "responsive design", "ui development", "tailwind css"],
        "min_years": 0.0,
        "typical_seniority": "junior",
    },
    {
        "title": "Frontend Developer",
        "domain": "frontend_ui",
        "search_terms": ["frontend developer", "front-end developer", "frontend engineer", "front-end engineer"],
        "clusters": ["frontend_and_ui_engineering"],
        "core_skills": ["javascript", "typescript", "react", "html", "css", "responsive design"],
        "min_years": 0.5,
        "typical_seniority": "mid",
    },
    {
        "title": "React / Next.js Developer",
        "domain": "frontend_ui",
        "search_terms": ["react developer", "reactjs developer", "react engineer", "next.js developer", "frontend react"],
        "clusters": ["frontend_and_ui_engineering", "fullstack_web_engineering"],
        "core_skills": ["react", "javascript", "typescript", "next.js", "redux", "css"],
        "min_years": 0.5,
        "typical_seniority": "mid",
    },
    {
        "title": "UI Engineer",
        "domain": "frontend_ui",
        "search_terms": ["ui engineer", "design systems engineer", "ux engineer", "frontend platform"],
        "clusters": ["frontend_and_ui_engineering", "product_and_ux_design"],
        "core_skills": ["javascript", "typescript", "css", "react", "design systems", "web accessibility"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "Angular / Vue Frontend Engineer",
        "domain": "frontend_ui",
        "search_terms": ["angular developer", "vue developer", "frontend software engineer", "web developer"],
        "clusters": ["frontend_and_ui_engineering"],
        "core_skills": ["javascript", "typescript", "angular", "vue.js", "html", "css"],
        "min_years": 0.5,
        "typical_seniority": "mid",
    },
    {
        "title": "Full-Stack Software Engineer",
        "domain": "fullstack",
        "search_terms": ["full stack developer", "full-stack engineer", "fullstack engineer", "software engineer"],
        "clusters": ["fullstack_web_engineering", "frontend_and_ui_engineering", "software_and_backend_engineering"],
        "core_skills": ["javascript", "typescript", "react", "node.js", "rest api", "sql"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "Java / Spring Backend Developer",
        "domain": "backend_software",
        "search_terms": ["java developer", "spring boot", "backend developer", "software development engineer"],
        "clusters": ["software_and_backend_engineering"],
        "core_skills": ["java", "spring boot", "rest api", "sql", "microservices"],
        "min_years": 1.0,
        "typical_seniority": "mid",
    },
    {
        "title": "Product Support Engineer",
        "domain": "support_ops",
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
        "title": "L1 / L2 Support Engineer",
        "domain": "support_ops",
        "search_terms": ["l1 support", "l2 support", "l1/l2 support", "tier 1 support", "tier 2 support", "escalation engineer"],
        "clusters": ["incident_and_production_ops", "technical_and_api_troubleshooting"],
        "core_skills": ["troubleshooting", "root cause analysis", "sql", "rest api", "monitoring"],
        "min_years": 0.5,
        "typical_seniority": "junior",
    },
    {
        "title": "IT Support & System Support Engineer",
        "domain": "support_ops",
        "search_terms": [
            "it support engineer", "system support engineer", "systems support engineer",
            "desktop support engineer", "service desk analyst", "help desk analyst",
            "associate technical support engineer",
        ],
        "clusters": ["technical_and_api_troubleshooting", "customer_facing_enablement", "cloud_and_infrastructure"],
        "core_skills": ["troubleshooting", "linux", "networking", "incident management"],
        "min_years": 0.0,
        "typical_seniority": "junior",
    },
    {
        "title": "SaaS & Software Support Engineer",
        "domain": "support_ops",
        "search_terms": ["saas support", "software support engineer", "cloud support", "product support specialist"],
        "clusters": ["customer_facing_enablement", "technical_and_api_troubleshooting", "cloud_and_infrastructure"],
        "core_skills": ["troubleshooting", "rest api", "sql", "sla management", "aws"],
        "min_years": 0.5,
        "typical_seniority": "junior",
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

# Comprehensive job-title variation families for multi-variation search & role expansion.
# Maps any role family trigger to equivalent & adjacent job titles + domain keywords.
ROLE_VARIATION_FAMILIES = [
    {
        "family": "Production, Technical & Application Support",
        "triggers": [
            "production support", "technical support", "product support", "application support",
            "it support", "l1 support", "l2 support", "l1 / l2 support", "l1/l2 support",
            "desktop support", "service desk", "help desk", "software support",
            "system support", "systems support", "support engineer", "customer support engineer",
            "associate technical support", "tech support", "escalation engineer",
        ],
        "variations": [
            "Production Support Engineer",
            "Technical Support Engineer",
            "Product Support Engineer",
            "Application Support Engineer",
            "IT Support Engineer",
            "L1 / L2 Support Engineer",
            "Desktop Support Engineer",
            "Service Desk Analyst",
            "Software Support Engineer",
            "System Support Engineer",
            "Associate Technical Support Engineer",
            "Customer Support Engineer",
            "Cloud Support Engineer",
            "Technical Operations Engineer",
        ],
        "title_phrases": [
            "production support", "technical support", "product support", "application support",
            "it support", "l1 support", "l2 support", "tier 1 support", "tier 2 support",
            "desktop support", "service desk", "help desk", "software support",
            "system support", "systems support", "associate technical support",
            "support engineer", "support analyst", "support specialist", "customer support engineer",
            "cloud support", "technical operations", "application operations", "escalation engineer",
            "solutions support", "implementation support",
        ],
        "keywords": [
            "incident management", "troubleshooting", "root cause analysis", "sla",
            "servicenow", "jira", "log analysis", "monitoring", "linux", "sql",
        ],
    },
    {
        "family": "Frontend & UI Engineering",
        "triggers": [
            "ui developer", "ui engineer", "frontend", "front-end", "front end",
            "react developer", "reactjs", "next.js", "angular developer", "vue developer",
            "web developer", "javascript developer", "design systems engineer",
        ],
        "variations": [
            "UI Developer",
            "Frontend Developer",
            "Frontend Software Engineer",
            "React Developer",
            "Next.js Developer",
            "UI Engineer",
            "Web Developer",
            "JavaScript / TypeScript Developer",
            "Angular Developer",
            "Vue.js Developer",
            "Design Systems Engineer",
            "Associate Frontend Engineer",
        ],
        "title_phrases": [
            "ui developer", "ui engineer", "frontend developer", "front-end developer",
            "frontend engineer", "front-end engineer", "react developer", "react engineer",
            "next.js", "angular developer", "vue developer", "web developer",
            "design systems engineer", "ux engineer", "javascript engineer", "client engineer",
        ],
        "keywords": ["react", "javascript", "typescript", "html", "css", "tailwind", "next.js", "redux"],
    },
    {
        "family": "Backend & Software Engineering",
        "triggers": [
            "backend", "back-end", "software engineer", "software developer", "sde",
            "python developer", "java developer", "golang", "node.js developer",
            "api engineer", "microservices", "spring boot",
        ],
        "variations": [
            "Backend Developer",
            "Backend Software Engineer",
            "Software Engineer",
            "Software Development Engineer (SDE)",
            "API & Integration Engineer",
            "Python Backend Engineer",
            "Java / Spring Boot Developer",
            "Node.js Backend Developer",
            "Golang Software Engineer",
            "Associate Software Engineer",
        ],
        "title_phrases": [
            "backend engineer", "backend developer", "back-end engineer", "software engineer",
            "software developer", "software development engineer", "sde", "api engineer",
            "integration engineer", "python developer", "python engineer", "java developer",
            "java engineer", "node.js developer", "golang engineer", "distributed systems",
        ],
        "keywords": ["rest api", "microservices", "python", "java", "golang", "node.js", "postgresql", "sql"],
    },
    {
        "family": "Full-Stack Engineering",
        "triggers": ["full stack", "full-stack", "fullstack", "mern", "product engineer"],
        "variations": [
            "Full-Stack Developer",
            "Full-Stack Software Engineer",
            "Product Engineer",
            "Web Application Engineer",
            "Software Engineer (Full Stack)",
            "React / Node.js Engineer",
        ],
        "title_phrases": [
            "full stack", "full-stack", "fullstack", "product engineer",
            "web application developer", "software engineer",
        ],
        "keywords": ["react", "node.js", "typescript", "javascript", "rest api", "graphql", "postgresql"],
    },
    {
        "family": "DevOps, Cloud & Site Reliability (SRE)",
        "triggers": [
            "devops", "sre", "site reliability", "cloud engineer", "platform engineer",
            "infrastructure engineer", "build and release", "release engineer", "cloud operations",
        ],
        "variations": [
            "DevOps Engineer",
            "Junior DevOps Engineer",
            "Site Reliability Engineer (SRE)",
            "Cloud Engineer",
            "Cloud Support Engineer",
            "Platform Engineer",
            "Infrastructure Engineer",
            "Build and Release Engineer",
            "Systems Engineer",
            "Cloud Operations Engineer",
        ],
        "title_phrases": [
            "devops", "site reliability", "sre", "cloud engineer", "cloud support",
            "platform engineer", "infrastructure engineer", "build and release",
            "release engineer", "systems engineer", "cloud operations", "ci/cd",
        ],
        "keywords": ["kubernetes", "docker", "terraform", "aws", "ci/cd", "linux", "prometheus", "grafana"],
    },
    {
        "family": "QA, Test Automation & SDET",
        "triggers": ["qa", "sdet", "quality assurance", "test automation", "quality engineer", "software tester"],
        "variations": [
            "QA Engineer",
            "QA Automation Engineer",
            "SDET (Software Development Engineer in Test)",
            "Quality Engineer",
            "Test Automation Engineer",
            "Quality Assurance Analyst",
            "API Test Engineer",
        ],
        "title_phrases": [
            "qa engineer", "qa automation", "sdet", "quality engineer", "test engineer",
            "test automation", "quality assurance", "automation test",
        ],
        "keywords": ["playwright", "cypress", "selenium", "test automation", "postman", "ci/cd"],
    },
    {
        "family": "Data Analytics & Business Intelligence",
        "triggers": ["data analyst", "business analyst", "bi analyst", "analytics engineer", "product analyst", "reporting analyst"],
        "variations": [
            "Data Analyst",
            "Business Intelligence (BI) Analyst",
            "Analytics Engineer",
            "Product Data Analyst",
            "Operations Data Analyst",
            "SQL / Reporting Analyst",
            "Business Analyst",
        ],
        "title_phrases": [
            "data analyst", "business intelligence", "bi analyst", "analytics engineer",
            "product analyst", "operations analyst", "reporting analyst", "business analyst",
        ],
        "keywords": ["sql", "python", "pandas", "tableau", "power bi", "analytics"],
    },
    {
        "family": "Generative AI, LLM & Machine Learning",
        "triggers": ["generative ai", "genai", "llm", "ai engineer", "machine learning", "ml engineer", "data scientist", "mlops", "nlp"],
        "variations": [
            "Generative AI Engineer",
            "AI / LLM Engineer",
            "Machine Learning Engineer",
            "Applied AI Engineer",
            "AI Solutions / Forward Deployed Engineer",
            "NLP Engineer",
            "MLOps Engineer",
            "Data Scientist",
        ],
        "title_phrases": [
            "generative ai", "ai engineer", "llm", "machine learning", "ml engineer",
            "applied ai", "forward deployed", "nlp engineer", "mlops", "data scientist",
        ],
        "keywords": ["generative ai", "llm", "rag", "langchain", "machine learning", "python", "pytorch"],
    },
    {
        "family": "UI/UX & Product Design",
        "triggers": ["ui/ux", "ux designer", "ui designer", "product designer", "ux researcher", "interaction designer", "visual designer"],
        "variations": [
            "UI/UX Designer",
            "Product Designer",
            "UX Designer",
            "UI Designer",
            "Interaction Designer",
            "UX Researcher",
            "Visual & Design Systems Designer",
        ],
        "title_phrases": [
            "ui/ux", "product designer", "ux designer", "ui designer",
            "interaction designer", "ux researcher", "visual designer", "design systems",
        ],
        "keywords": ["figma", "prototyping", "wireframing", "user research", "design systems"],
    },
]


def expand_job_title_variations(query):
    """
    Given any job title or search query (e.g. 'Production support', 'UI Developer', 'DevOps'),
    return a structured dictionary of variation titles, matching title phrases, and domain keywords.
    """
    q_clean = re.sub(r"\s+", " ", (query or "").strip())
    q_low = q_clean.lower()
    if not q_low:
        return {"query": "", "family": "", "variations": [], "title_phrases": [], "keywords": []}

    generic_nouns = {
        "engineer", "developer", "specialist", "analyst", "associate", "manager",
        "senior", "junior", "lead", "staff", "intern", "executive", "consultant",
    }
    q_tokens = [t for t in re.findall(r"[a-z0-9/+#.-]{2,}", q_low)]
    domain_tokens = [t for t in q_tokens if t not in generic_nouns and len(t) >= 2]

    variations = []
    title_phrases = set()
    keywords = set()
    matched_families = []

    for fam in ROLE_VARIATION_FAMILIES:
        hit = False
        for trig in fam["triggers"]:
            if trig in q_low or q_low in trig:
                hit = True
                break
        if not hit and domain_tokens:
            joined_trigs = " ".join(fam["triggers"])
            if len(domain_tokens) >= 1 and all(
                re.search(r"(?<![a-z0-9])" + re.escape(dt) + r"(?![a-z0-9])", joined_trigs)
                for dt in domain_tokens
            ):
                hit = True
        if hit:
            matched_families.append(fam["family"])
            for v in fam["variations"]:
                if v not in variations:
                    variations.append(v)
            title_phrases.update(fam["title_phrases"])
            keywords.update(fam["keywords"])

    # Also cross-check ROLE_ARCHETYPES for any specialized niche query not in ROLE_VARIATION_FAMILIES
    for arch in ROLE_ARCHETYPES:
        arch_terms = [arch["title"].lower()] + [s.lower() for s in arch.get("search_terms", [])]
        if any(q_low in t or t in q_low for t in arch_terms):
            if arch["title"] not in variations:
                variations.append(arch["title"])
            title_phrases.update(arch_terms)
            keywords.update(s.lower() for s in arch.get("core_skills", []))

    if q_clean and all(v.lower() != q_low for v in variations):
        variations.insert(0, q_clean.title())
    title_phrases.add(q_low)

    return {
        "query": q_clean,
        "family": " / ".join(matched_families[:2]) if matched_families else "Custom Role Search",
        "variations": variations[:16],
        "title_phrases": sorted(title_phrases, key=len, reverse=True),
        "keywords": sorted(keywords),
    }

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
        "previous_titles": base.get("previous_titles") or _extract_previous_titles(text),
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


def _infer_archetype_domain(arch):
    if arch.get("domain"):
        return arch["domain"]
    t = (arch.get("title") or "").lower()
    if any(k in t for k in ("ui developer", "frontend", "react", "angular", "vue", "ui engineer")):
        return "frontend_ui"
    if "full-stack" in t or "fullstack" in t:
        return "fullstack"
    if any(k in t for k in ("support", "customer success", "implementation", "technical operations")):
        return "support_ops"
    if any(k in t for k in ("devops", "site reliability", "sre", "infrastructure", "cloud")):
        return "devops_cloud"
    if any(k in t for k in ("generative ai", "ai ", "llm", "ml")):
        return "ai_ml"
    if any(k in t for k in ("backend", "java", "python developer", "api integration")):
        return "backend_software"
    if any(k in t for k in ("qa ", "sdet")):
        return "qa_testing"
    if "data analyst" in t:
        return "data_analytics"
    if any(k in t for k in ("designer", "ux researcher")):
        return "ui_ux_design"
    return "general"


def apply_confirmed_profile_overrides(cap, confirmed_profile):
    """Merge user-edited and pinned profile overrides into extracted resume capabilities."""
    if not confirmed_profile or not isinstance(confirmed_profile, dict):
        return cap
    updated = dict(cap)
    if confirmed_profile.get("primary_title") is not None:
        pt = str(confirmed_profile.get("primary_title") or "").strip()
        if pt:
            updated["primary_title"] = pt
    if isinstance(confirmed_profile.get("previous_titles"), list):
        updated["previous_titles"] = [str(x).strip() for x in confirmed_profile["previous_titles"] if str(x).strip()]
    if confirmed_profile.get("years_exp") not in (None, ""):
        try:
            updated["years_exp"] = float(confirmed_profile["years_exp"])
        except Exception:
            pass
    if confirmed_profile.get("seniority_level"):
        updated["seniority_level"] = str(confirmed_profile["seniority_level"]).strip()

    def _clean_lower_list(key):
        val = confirmed_profile.get(key)
        if not isinstance(val, list):
            return None
        return list(dict.fromkeys(str(x).strip().lower() for x in val if str(x).strip()))

    core_ov = _clean_lower_list("core_skills")
    sec_ov = _clean_lower_list("secondary_skills")
    pin_skills = _clean_lower_list("pinned_skills")
    trans_ov = _clean_lower_list("transferable_skills")

    if core_ov is not None:
        updated["core_skills"] = core_ov
    if sec_ov is not None:
        updated["secondary_skills"] = sec_ov
    if pin_skills is not None:
        updated["pinned_skills"] = pin_skills
    if trans_ov is not None:
        updated["transferable_skills_custom"] = trans_ov

    if core_ov is not None or sec_ov is not None or pin_skills is not None:
        combined = list(dict.fromkeys(
            (updated.get("pinned_skills") or [])
            + (updated.get("core_skills") or [])
            + (updated.get("secondary_skills") or [])
            + (trans_ov or [])
        ))
        updated["skills"] = [s for s in combined if s not in ats_engine.CANONICAL_TOOLS]
        updated["tools"] = [t for t in combined if t in ats_engine.CANONICAL_TOOLS]
        updated["professional_skills"] = list(dict.fromkeys((updated.get("pinned_skills") or []) + (updated.get("core_skills") or [])))
        updated["candidate_signals"] = sorted(set(combined) | set(updated.get("responsibilities") or []))

    updated["primary_domain"] = ats_engine.infer_primary_domain(
        updated.get("primary_title", ""),
        updated.get("previous_titles", []),
        updated.get("skills", []),
        updated.get("tools", []),
        updated.get("responsibilities", []),
    )

    if isinstance(confirmed_profile.get("location"), dict):
        loc = dict(updated.get("location") or {})
        loc.update({k: v for k, v in confirmed_profile["location"].items() if v is not None})
        updated["location"] = loc
    elif isinstance(confirmed_profile.get("preferred_locations"), list):
        loc = dict(updated.get("location") or {})
        prefs = [str(x).strip() for x in confirmed_profile["preferred_locations"] if str(x).strip()]
        loc["preferred_locations"] = prefs
        updated["location"] = loc

    if isinstance(confirmed_profile.get("target_roles"), list):
        updated["confirmed_target_roles"] = [str(x).strip() for x in confirmed_profile["target_roles"] if str(x).strip()]
    if isinstance(confirmed_profile.get("pinned_roles"), list):
        updated["pinned_roles"] = [str(x).strip() for x in confirmed_profile["pinned_roles"] if str(x).strip()]
    if confirmed_profile.get("career_transition"):
        updated["career_transition"] = str(confirmed_profile["career_transition"]).strip()
    if confirmed_profile.get("work_mode_pref"):
        updated["work_mode_pref"] = str(confirmed_profile["work_mode_pref"]).strip()
    if confirmed_profile.get("employment_type_pref"):
        updated["employment_type_pref"] = str(confirmed_profile["employment_type_pref"]).strip()

    return updated


def discover_related_roles(resume_text, profile=None, use_ai=True, confirmed_profile=None):
    """
    Identify transferable skills & realistic related career roles dynamically.
    Weights Primary Job Title & Core Technical Stack well above secondary supporting tools.
    """
    cap = extract_candidate_capabilities(resume_text, profile=profile)
    cap = apply_confirmed_profile_overrides(cap, confirmed_profile)

    cand_pool = set(cap["skills"]) | set(cap["tools"])
    core_set = set(cap.get("core_skills") or [])
    pinned_skill_set = set(cap.get("pinned_skills") or [])
    sec_set = set(cap.get("secondary_skills") or [])
    prof_set = set(cap["professional_skills"]) | core_set | pinned_skill_set
    found_set = set(cap["foundational_skills"]) - pinned_skill_set
    primary_domain = cap.get("primary_domain") or "general"
    primary_title_low = (cap.get("primary_title") or "").lower()
    prev_titles_low = [t.lower() for t in (cap.get("previous_titles") or [])]
    pinned_roles_low = {t.lower() for t in (cap.get("pinned_roles") or [])}
    confirmed_targets = cap.get("confirmed_target_roles")
    confirmed_targets_low = {t.lower() for t in confirmed_targets} if isinstance(confirmed_targets, list) and confirmed_targets else None
    transition_low = (cap.get("career_transition") or "").lower()

    yrs = cap.get("years_exp")
    yrs_val = 0.0 if yrs is None else float(yrs)

    ai_roles = None
    engine = "local_capability_engine"
    if use_ai:
        ai_roles, engine = _llm_discover_roles(cap, resume_text, profile=profile)

    support_domain_signals = {"production support", "application support", "technical support", "cloud support", "incident management", "sla management", "root cause analysis", "servicenow", "zendesk", "opsgenie", "pagerduty", "log analysis"}
    devops_domain_signals = {"devops", "sre", "kubernetes", "docker", "terraform", "ansible", "jenkins", "github actions", "gitlab ci", "aws", "azure", "gcp", "prometheus", "grafana", "rancher"}
    frontend_domain_signals = {"html", "css", "sass", "scss", "tailwind css", "bootstrap", "react", "next.js", "vue.js", "angular", "svelte", "redux", "zustand", "webpack", "vite", "storybook", "responsive design", "web accessibility", "ui development", "frontend development"}
    backend_domain_signals = {"java", "spring boot", "golang", "rust", "c#", ".net", "django", "fastapi", "flask", "express.js", "nestjs", "microservices", "kafka", "redis", "mongodb"}
    ai_domain_signals = {"generative ai", "rag", "langchain", "llamaindex", "faiss", "vector search", "prompt engineering", "machine learning", "openai", "scikit-learn"}
    design_domain_signals = {"ui/ux design", "wireframing", "prototyping", "user research", "usability testing", "design systems", "visual design", "figma", "sketch", "adobe xd"}

    active_domains = {primary_domain} if primary_domain != "general" else set()
    if len(cand_pool & frontend_domain_signals) >= 2:
        active_domains.add("frontend_ui")
    if len(cand_pool & backend_domain_signals) >= 2:
        active_domains.add("backend_software")
    if len(cand_pool & support_domain_signals) >= 2:
        active_domains.add("support_ops")
    if len(cand_pool & devops_domain_signals) >= 2:
        active_domains.add("devops_cloud")
    if len(cand_pool & ai_domain_signals) >= 2:
        active_domains.add("ai_ml")
    if len(cand_pool & design_domain_signals) >= 2:
        active_domains.add("ui_ux_design")

    synthesized = []
    for arch in ROLE_ARCHETYPES:
        arch_title_low = arch["title"].lower()
        arch_domain = _infer_archetype_domain(arch)
        is_user_pinned_role = arch_title_low in pinned_roles_low or any(p in arch_title_low or arch_title_low in p for p in pinned_roles_low)
        is_user_target_role = (confirmed_targets_low is not None and (arch_title_low in confirmed_targets_low or any(t in arch_title_low or arch_title_low in t for t in confirmed_targets_low)))
        is_transition_interest = bool(transition_low and any(tok in arch_title_low for tok in re.findall(r"[a-z]{3,}", transition_low)))

        # If applicant explicitly confirmed a target-role list and removed unrelated roles, respect their selection
        if confirmed_targets_low is not None and not is_user_target_role and not is_user_pinned_role and not is_transition_interest:
            if arch_domain not in active_domains and arch_domain != primary_domain:
                continue

        cluster_hits = [cap["clusters"][c]["strength"] for c in arch["clusters"] if c in cap["clusters"]]
        cluster_avg = (sum(cluster_hits) / len(arch["clusters"])) if cluster_hits else 0

        matched_exact = []
        matched_transferable = []
        matched_foundational = []
        domain_specific_matches = []
        missing_skills = []

        skill_pts = 0.0
        total_skill_weight = 0.0
        same_domain = (
            (primary_domain == "general" and not active_domains)
            or (arch_domain in active_domains)
            or (primary_domain == "frontend_ui" and arch_domain in ("fullstack", "ui_ux_design"))
            or (primary_domain == "fullstack" and arch_domain in ("frontend_ui", "backend_software"))
        )

        for rs in arch["core_skills"]:
            is_universal = rs in ats_engine.UNIVERSAL_SUPPORTING_ITEMS
            w_item = 1.25 if rs in pinned_skill_set else (0.35 if (is_universal and not same_domain and rs in sec_set) else 1.0)
            total_skill_weight += w_item
            ratio, lbl = ats_engine._best_match_ratio(rs, cand_pool)
            if ratio > 0:
                if not is_universal:
                    domain_specific_matches.append(rs)
                if rs in prof_set or (ratio == 1.0 and rs not in found_set):
                    skill_pts += ratio * w_item
                    matched_exact.append(rs)
                elif rs in found_set:
                    cap_ratio = ratio if arch["typical_seniority"] == "junior" else round(ratio * 0.65, 2)
                    skill_pts += cap_ratio * w_item
                    matched_foundational.append(f"{rs} (foundational)")
                else:
                    skill_pts += ratio * w_item
                    matched_transferable.append(lbl or rs)
            else:
                missing_skills.append(rs)

        # Anti-hijacking guard: never recommend an unrelated domain role based solely on secondary tools (SQL, Jira, REST API, Git)
        if not same_domain and not domain_specific_matches and not is_user_pinned_role and not is_user_target_role and not is_transition_interest:
            continue

        if not matched_exact and not matched_transferable and not matched_foundational and cluster_avg < 25 and not is_user_pinned_role:
            continue

        req_skill_pct = (skill_pts / max(0.5, total_skill_weight)) * 100

        # Experience calibration
        req_min = arch["min_years"]
        seniority_gap = False
        if yrs is None:
            exp_score = 40
        elif yrs_val >= req_min:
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
        raw_score = (req_skill_pct * 0.48) + (cluster_avg * 0.22) + (exp_score * 0.22) + (qual_bonus * 0.08)

        # Primary title & domain alignment adjustment
        if primary_title_low and primary_title_low == arch_title_low:
            raw_score += 18
        elif primary_title_low and (primary_title_low in arch_title_low or arch_title_low in primary_title_low):
            raw_score += 12
        elif any(pt in arch_title_low or arch_title_low in pt for pt in prev_titles_low):
            raw_score += 7
        elif arch_domain == primary_domain and primary_domain != "general":
            raw_score += 5
        elif not same_domain and not is_user_pinned_role and not is_transition_interest:
            raw_score -= 12

        # Framework-specific guard: don't rate Angular/Vue role High Match if neither Angular nor Vue is in candidate pool
        if "angular / vue" in arch_title_low and "angular" not in cand_pool and "vue.js" not in cand_pool and not is_user_pinned_role:
            raw_score = min(raw_score, 68)

        if is_user_pinned_role:
            raw_score += 10
        elif is_transition_interest:
            raw_score += 6

        if len(missing_skills) >= len(arch["core_skills"]) - 1 and len(matched_exact) == 0 and not is_user_pinned_role:
            raw_score = min(raw_score, 44)
        score = max(12, min(97, round(raw_score)))

        tier = _classify_score_tier(score, exp_score, missing_skills, seniority_gap=seniority_gap)
        if tier == "Low Match" and score < 32 and not is_user_pinned_role:
            continue

        all_matched = matched_exact + matched_transferable + matched_foundational
        matched_cluster_labels = [cap["clusters"][c]["label"] for c in arch["clusters"] if c in cap["clusters"]]
        why = (
            f"Aligns with {', '.join(matched_cluster_labels[:2]) or 'your core technical stack'}"
            + (f" via {', '.join(all_matched[:3])}" if all_matched else "")
            + (f"; builds toward {', '.join(missing_skills[:2])}" if missing_skills else ".")
        )

        synthesized.append({
            "title": arch["title"],
            "domain": arch_domain,
            "pinned": is_user_pinned_role,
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

    # Add any custom user-added/pinned target roles not already covered by ROLE_ARCHETYPES
    merged = {r["title"].lower(): r for r in synthesized}
    for custom_list, is_pin in [((cap.get("pinned_roles") or []), True), ((confirmed_targets or []), False)]:
        for ct in custom_list:
            ct_clean = ct.strip()
            key = ct_clean.lower()
            if not ct_clean or key in merged:
                if key in merged and is_pin:
                    merged[key]["pinned"] = True
                continue
            merged[key] = {
                "title": ct_clean,
                "domain": primary_domain,
                "pinned": is_pin,
                "tier": "High Match" if is_pin else "Transferable Match",
                "compatibility_score": 88 if is_pin else 74,
                "matched_skills": list(core_set)[:5],
                "professional_matched": list(core_set)[:4],
                "foundational_matched": [],
                "skills_to_learn": [],
                "search_terms": [key],
                "seniority": "mid",
                "why_relevant": "Selected directly in your confirmed applicant profile.",
            }

    if ai_roles:
        for ar in ai_roles:
            t = (ar.get("title") or "").strip()
            if not t:
                continue
            key = t.lower()
            is_senior_title = bool(re.search(r"\b(senior|sr\.|staff|lead|principal|architect|director|manager)\b", key))
            score = int(ar.get("compatibility_score") or 65)
            if is_senior_title and yrs_val < 3.5:
                score = min(score, 49)
            tier = ar.get("tier") or _classify_score_tier(score, 65, ar.get("skills_to_learn") or [], seniority_gap=(is_senior_title and yrs_val < 3.5))
            if is_senior_title and yrs_val < 3.5 and tier == "High Match":
                tier = "Career Transition"

            merged[key] = {
                "title": t,
                "domain": primary_domain,
                "pinned": key in pinned_roles_low,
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
    role_list.sort(key=lambda r: (0 if r.get("pinned") else 1, tier_rank.get(r["tier"], 3), -r["compatibility_score"]))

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
        "engineer", "developer", "associate", "junior", "senior", "specialist", "analyst", "manager",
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
                    if words[0] in ("devops", "sre", "rag", "llm", "qa", "sdet", "ux", "ui", "frontend", "react", "angular", "vue", "fullstack", "backend", "java", "python", "support", "cloud", "mlops"):
                        title_hit = max(title_hit, 0.7)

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

    # Fallback: require >= 2 core domain technical signals (not just secondary Jira/Git/SQL) present in JD
    if not best_role and not unrelated_title:
        sec_only = set(cap_profile.get("secondary_skills") or [])
        cand_sigs = set(cap_profile.get("candidate_signals", []))
        jd_hits = [s for s in cand_sigs if len(s) >= 3 and ats_engine._word_present(s, blob)]
        core_jd_hits = [s for s in jd_hits if s not in sec_only and s not in ats_engine.UNIVERSAL_SUPPORTING_ITEMS]
        if len(jd_hits) >= 3 and (len(core_jd_hits) >= 2 or not sec_only):
            best_role = {
                "title": job.get("title", ""),
                "tier": "Transferable Match",
                "compatibility_score": 58,
                "matched_skills": jd_hits[:5],
                "why_relevant": f"Shares overlapping hands-on responsibilities ({', '.join((core_jd_hits or jd_hits)[:3])}) with your background.",
            }
            best_overlap = 0.55

    return best_role, round(best_overlap, 2)


def _build_individual_job_explanation(job, ats, best_role, seniority_gap=False):
    """Generate a job-specific explanation tied to THIS job's requirements, skills, and gaps."""
    title = (job.get("title") or "this role").strip()
    company = (job.get("company") or "the employer").strip()
    source = (job.get("source") or job.get("portal_type") or "portal").strip()

    if ats.get("insufficient_jd"):
        via = best_role["title"] if best_role else "your target role profile"
        return (
            f"{company} ({source}) provides a brief listing summary for {title} without a full technical breakdown; "
            f"surfaced via alignment with {via}. Open the posting to verify detailed stack requirements."
        )

    strengths = [s for s in (ats.get("key_strengths") or []) if "yrs" not in s and "experience" not in s]
    missing = ats.get("missing_mandatory_skills") or []
    resps = [r.replace("_", " ") for r in (ats.get("matched_responsibilities") or [])]
    exp_note = (ats.get("experience") or {}).get("note") or ""
    req_total = len(ats.get("required_skills_detected") or []) + len(ats.get("required_tools_detected") or [])

    parts = []
    if strengths:
        ratio_txt = f" ({len(strengths)}/{req_total} detected stack requirements)" if req_total > 0 else ""
        parts.append(f"For {title} at {company}, your profile matches {', '.join(strengths[:4])}{ratio_txt}")
    elif best_role:
        parts.append(f"For {title} at {company}, role responsibilities align with {best_role['title']}")

    if resps:
        parts.append(f"covers {', '.join(resps[:2])} duties")
    if exp_note and "unspecified" not in exp_note:
        parts.append(f"experience check: {exp_note}")

    sentence = "; ".join(parts) + "." if parts else f"Evaluated against {title} at {company}."

    if best_role and best_role.get("title", "").lower() not in title.lower():
        sentence += f" Matched via target path: {best_role['title']}."
    if missing:
        sentence += f" Missing from posting requirements: {', '.join(missing[:3])}."
    if seniority_gap:
        sentence += " Note: Posting asks for senior-level experience compared to your current timeline."
    return sentence.strip()


def _source_priority(job):
    """Prioritize verified Naukri and LinkedIn postings at the top (0), followed by official career pages (1)."""
    src = f"{job.get('source', '')} {job.get('portal_type', '')} {job.get('application_url', '')} {job.get('direct_apply_url', '')}".lower()
    if "naukri" in src or "linkedin" in src:
        return 0
    return 1


def score_and_explain_jobs(resume_text, jobs, profile=None, discovery=None, limit=120, confirmed_profile=None, location_filter=None):
    """
    Score real ATS jobs individually against the candidate's (optionally user-confirmed) profile,
    applying geo-eligibility prioritization and per-job explanations.
    """
    if discovery is None:
        discovery = discover_related_roles(resume_text, profile=profile, use_ai=True, confirmed_profile=confirmed_profile)
    elif confirmed_profile:
        discovery = discover_related_roles(resume_text, profile=profile, use_ai=False, confirmed_profile=confirmed_profile)

    cap = discovery["capabilities"]
    recs = discovery["recommended_roles"]
    cand_yrs = cap.get("years_exp")
    loc_info = cap.get("location") or {}
    applicant_country = loc_info.get("country") or ""

    # Determine smart default location filter when applicant location is known (e.g. Pune, India -> pune_smart)
    eff_loc_filter = location_filter
    if eff_loc_filter is None:
        detected_val = (loc_info.get("filter_value") or "all").strip()
        if applicant_country.lower() == "india" and detected_val.lower() not in ("all", ""):
            eff_loc_filter = f"{detected_val.lower()}_smart" if detected_val.lower() != "india" else "india"
        else:
            eff_loc_filter = "all"

    pinned_roles_low = {r.lower() for r in (cap.get("pinned_roles") or [])}

    enriched_list = []
    for job in jobs:
        geo_ok, geo_prio = ats_engine.is_job_geo_eligible(job, eff_loc_filter, applicant_country=applicant_country)
        if not geo_ok:
            continue

        best_role, title_align = _infer_job_search_alignment(job, recs, cap)
        if title_align < 0 or best_role is None:
            continue
        ats = ats_engine.evaluate_ats_compatibility(cap, job)

        skill_strengths = [s for s in ats.get("key_strengths", []) if "yrs" not in s and "experience" not in s]
        if not skill_strengths and ats["overall"] >= 45:
            ats["overall"] = 34

        overall = ats["overall"]

        title_low = (job.get("title") or "").lower()
        is_senior_post = bool(
            re.search(r"\b(?:senior|sr(?=\s|\.|$)|staff|lead|principal|architect|director|vp|manager|iii|iv|v|l[5-7])\b", title_low)
        )
        seniority_gap = bool(is_senior_post and (cand_yrs is None or cand_yrs < 3.5))
        if seniority_gap and overall > 64:
            overall = 64

        if ats.get("insufficient_jd"):
            tier = "Transferable Match" if title_align >= 1.1 else "Career Transition"
        else:
            tier = _classify_score_tier(
                overall,
                ats["experience"]["score"],
                ats.get("missing_mandatory_skills", []),
                seniority_gap=seniority_gap,
            )
            if tier == "Low Match" and (title_align < 0.45 or overall < 35):
                continue

        matched_skills_display = skill_strengths[:5]
        missing_display = ats.get("missing_mandatory_skills", [])[:5]
        matched_via = best_role["title"] if best_role else "Resume Skill Alignment"
        is_pinned_match = bool(best_role and (best_role.get("pinned") or matched_via.lower() in pinned_roles_low))

        evidence = cap.get("evidence_bullets", [])[:2]
        why_msg = _build_individual_job_explanation(job, ats, best_role, seniority_gap=seniority_gap)

        item = dict(job)
        item["insufficient_jd"] = bool(ats.get("insufficient_jd"))
        item["match_tier"] = tier
        item["matched_via_role"] = matched_via
        item["pinned_role_match"] = is_pinned_match
        item["geo_priority"] = geo_prio
        item["why_it_matches"] = why_msg
        item["resume_evidence"] = evidence
        item["transferable_skills"] = matched_skills_display
        item["missing_mandatory_skills"] = missing_display
        item.pop("match_score", None)
        item.pop("ats_breakdown", None)
        item.pop("assessment_status", None)
        item["match_rank"] = overall if not item["insufficient_jd"] else 0
        item["_rank_tuple"] = (
            _source_priority(item),
            {"High Match": 0, "Transferable Match": 1, "Career Transition": 2, "Low Match": 3}.get(tier, 3),
            1 if item["insufficient_jd"] else 0,
            -(overall if not item["insufficient_jd"] else 0),
            0 if is_pinned_match else 1,
            geo_prio,
            item.get("hours_ago") if item.get("hours_ago") is not None else 999999,
        )
        enriched_list.append(item)

    enriched_list.sort(key=lambda x: x["_rank_tuple"])
    for x in enriched_list:
        x.pop("_rank_tuple", None)

    return {
        "jobs": enriched_list[:limit],
        "discovery": discovery,
        "applied_location_filter": eff_loc_filter,
    }
