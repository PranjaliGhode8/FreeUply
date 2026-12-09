#!/usr/bin/env python3
"""
End-to-end verification suite for:
  1. Trusted career source filtering & untrusted aggregator blocking
  2. Job-title variation expansion ('Production support' & sibling role families)
  3. Mandatory 7 verified job fields & zero date fabrication
  4. Smart Application Autofill, Saved Answer Reuse, Workday multi-step wizard,
     6-status tracking, duplicate prevention, CAPTCHA/Auth stop, and independent user controls.
"""

import http.server
import os
import shutil
import socketserver
import tempfile
import threading
import urllib.parse

os.environ["FREEUPLY_ALLOW_LOCAL_TEST"] = "1"

import application_agent
import ats_fetcher
import career_matcher
import job_verifier


def test_aggregator_and_search_blocking():
    blocked_urls = [
        "https://remotive.com/remote-jobs/software-dev/backend-engineer-12345",
        "https://www.arbeitnow.com/jobs/companies/acme/devops-engineer-999",
        "https://jobicy.com/jobs/10921-technical-support-engineer",
        "https://himalayas.app/companies/acme/jobs/product-support-engineer",
        "https://in.jooble.org/desc/123456789",
        "https://www.talent.com/view?id=abc123",
        "https://www.linkedin.com/jobs/search/?keywords=Production%20Support&location=Pune",
        "https://www.naukri.com/jobs-in-pune?k=support",
        "https://in.indeed.com/jobs?q=production+support&l=Pune",
    ]
    for u in blocked_urls:
        bad, reason = job_verifier.is_search_or_listing_url(u)
        assert bad, f"Expected URL to be blocked: {u}"

    allowed_urls = [
        "https://boards.greenhouse.io/zscaler/jobs/4491827005",
        "https://salesforce.wd12.myworkdayjobs.com/en-US/External_Career_Site/job/India---Hyderabad/Technical-Support-Engineer_JR260123",
        "https://jobs.lever.co/meesho/9e1b3c4d-5a6b-7c8d-9e0f-1a2b3c4d5e6f",
        "https://jobs.ashbyhq.com/linear/8f12c3a4-9b0d-4e1f-8a2b-3c4d5e6f7a8b",
        "https://jobs.smartrecruiters.com/BoschGroup/744000041234567",
        "https://www.linkedin.com/jobs/view/4098765432/",
    ]
    for u in allowed_urls:
        bad, reason = job_verifier.is_search_or_listing_url(u)
        assert not bad, f"Expected official individual job URL to be allowed: {u} (got {reason})"
    print("1. Trusted source allow/block & aggregator exclusion PASSED!")


def test_job_title_variation_expansion():
    exp = career_matcher.expand_job_title_variations("Production support")
    vars_low = {v.lower() for v in exp["variations"]}
    required_support_titles = [
        "Technical Support Engineer",
        "Product Support Engineer",
        "Application Support Engineer",
        "IT Support Engineer",
        "L1 / L2 Support Engineer",
        "Desktop Support Engineer",
        "Service Desk Analyst",
        "Software Support Engineer",
        "Production Support Engineer",
        "System Support Engineer",
        "Associate Technical Support Engineer",
    ]
    for req in required_support_titles:
        assert req.lower() in vars_low, f"Missing '{req}' in Production support variations: {exp['variations']}"

    fe_exp = career_matcher.expand_job_title_variations("UI Developer")
    assert any("frontend" in v.lower() for v in fe_exp["variations"])
    assert any("react" in v.lower() for v in fe_exp["variations"])

    do_exp = career_matcher.expand_job_title_variations("DevOps")
    assert any("site reliability" in v.lower() for v in do_exp["variations"])
    assert any("cloud" in v.lower() for v in do_exp["variations"])
    print(f"2. Job-title variation expansion PASSED ({len(exp['variations'])} support variations verified)!")


def test_mandatory_fields_and_zero_date_fabrication():
    hrs, dt_txt = ats_fetcher._format_age(None)
    assert hrs is None and dt_txt == "", f"Expected no fabricated date on None timestamp, got {(hrs, dt_txt)}"

    w_hrs, w_txt = ats_fetcher._parse_workday_posted_on("")
    assert w_hrs is None and w_txt == "", f"Expected empty Workday date when absent, got {(w_hrs, w_txt)}"

    job = ats_fetcher._finalize_verified_job_fields(
        {"title": "Application Support Engineer", "location": "Pune, India", "date_posted": ""},
        "Zscaler",
        "Greenhouse",
        "https://boards.greenhouse.io/zscaler/jobs/12345",
        "https://boards.greenhouse.io/zscaler/jobs/12345#app",
    )
    for mandatory in ("title", "company", "location", "source", "source_platform", "original_job_url", "application_url"):
        assert job.get(mandatory), f"Missing mandatory field {mandatory}"
    assert job["date_posted"] == "", "Empty date_posted must not be fabricated"
    print("3. Mandatory 7 verified job fields & zero date fabrication PASSED!")


class _MockPortalHandler(http.server.BaseHTTPRequestHandler):
    submitted_payloads = []

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/career/job-1":
            self._html(
                """<!doctype html><html><head><title>Technical Support Engineer - Acme Cloud</title></head>
                <body>
                  <h1>Technical Support Engineer</h1>
                  <p>Location: Pune, India. Troubleshoot Linux, SQL, and REST API incidents in production.</p>
                  <form action="/career/submit-1" method="POST">
                    <label for="full_name">Full Name *</label>
                    <input id="full_name" name="full_name" type="text" required />
                    <label for="email">Email Address *</label>
                    <input id="email" name="email" type="email" required />
                    <label for="phone">Phone Number *</label>
                    <input id="phone" name="phone" type="tel" required />
                    <label for="city">Current City *</label>
                    <input id="city" name="city" type="text" required />
                    <label for="exp">Years of Experience *</label>
                    <input id="exp" name="exp" type="number" required />
                    <label for="skills">Core Technical Skills *</label>
                    <input id="skills" name="skills" type="text" required />
                    <label for="degree">Highest Degree / Qualification *</label>
                    <input id="degree" name="degree" type="text" required />
                    <label for="resume_file">Resume / CV</label>
                    <input id="resume_file" name="resume_file" type="file" />
                    <label for="shift_q">What is your current on-call and rotational shift availability? *</label>
                    <textarea id="shift_q" name="shift_q" required></textarea>
                    <button type="submit">Submit Application</button>
                  </form>
                </body></html>"""
            )
        elif path == "/myworkdayjobs.com/job-2":
            self._html(
                """<!doctype html><html><head><title>Production Support Engineer - Workday Portal</title></head>
                <body>
                  <div id="view-overview">
                    <h1>Production Support Engineer</h1>
                    <p>Pune, Maharashtra • Full-time</p>
                    <button type="button" data-automation-id="adventureButton" onclick="document.getElementById('wd-modal').style.display='block'">Apply</button>
                    <div id="wd-modal" style="display:none">
                      <button type="button" data-automation-id="autofillWithResume" onclick="showStep(1)">Autofill with Resume</button>
                    </div>
                  </div>

                  <form id="wd-wizard" action="/career/submit-2" method="POST" style="display:none">
                    <div id="wd-step-1">
                      <h2 data-automation-id="pageHeaderTitle">My Information</h2>
                      <label for="fn">First Name *</label>
                      <input id="fn" name="first_name" data-automation-id="legalNameSection_firstName" required />
                      <label for="ln">Last Name *</label>
                      <input id="ln" name="last_name" data-automation-id="legalNameSection_lastName" required />
                      <label for="em">Email *</label>
                      <input id="em" name="email" type="email" required />
                      <label for="ph">Phone *</label>
                      <input id="ph" name="phone" type="tel" required />
                      <button type="button" data-automation-id="bottom-navigation-next-button" onclick="if(fn.value && ln.value && em.value){showStep(2)}">Save and Continue</button>
                    </div>

                    <div id="wd-step-2" style="display:none">
                      <h2 data-automation-id="pageHeaderTitle">My Experience & Application Questions</h2>
                      <label for="wd_skills">Technical Skills *</label>
                      <input id="wd_skills" name="wd_skills" required />
                      <label for="wd_shift">What is your current on-call and rotational shift availability? *</label>
                      <textarea id="wd_shift" name="wd_shift" required></textarea>
                      <button type="button" data-automation-id="bottom-navigation-next-button" onclick="if(wd_skills.value && wd_shift.value){showStep(3)}">Save and Continue</button>
                    </div>

                    <div id="wd-step-3" style="display:none">
                      <h2 data-automation-id="pageHeaderTitle">Review & Submit</h2>
                      <p>Review your Workday application details below.</p>
                      <button type="submit" data-automation-id="bottom-navigation-submit-button">Submit</button>
                    </div>
                  </form>

                  <script>
                    function showStep(n) {
                      document.getElementById('view-overview').style.display = 'none';
                      document.getElementById('wd-wizard').style.display = 'block';
                      [1,2,3].forEach(i => {
                        document.getElementById('wd-step-' + i).style.display = (i === n) ? 'block' : 'none';
                      });
                    }
                  </script>
                </body></html>"""
            )
        elif path == "/career/captcha-wall":
            self._html(
                """<!doctype html><html><head><title>Security Check</title></head>
                <body>
                  <h1>Verify you are human</h1>
                  <div class="g-recaptcha" style="width:300px;height:78px;">reCAPTCHA challenge</div>
                </body></html>"""
            )
        elif path == "/career/silent-fail":
            self._html(
                """<!doctype html><html><head><title>System Support Engineer - Silent Portal</title></head>
                <body>
                  <h1>System Support Engineer</h1>
                  <form action="/career/no-confirm" method="POST">
                    <label for="nm">Full Name *</label>
                    <input id="nm" name="nm" required />
                    <button type="submit">Submit Application</button>
                  </form>
                </body></html>"""
            )
        else:
            self.send_error(404, "Not Found")

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length).decode("utf-8", errors="ignore")
        _MockPortalHandler.submitted_payloads.append((self.path, urllib.parse.parse_qs(body)))
        if self.path in ("/career/submit-1", "/career/submit-2"):
            self._html(
                """<!doctype html><html><body>
                  <h1>Thank you for applying!</h1>
                  <p>Your application has been submitted. Confirmation number: CONF-2026-991</p>
                </body></html>"""
            )
        elif self.path == "/career/no-confirm":
            self._html(
                """<!doctype html><html><body>
                  <h1>Something went wrong</h1>
                  <p>Server encountered an unexpected gateway issue.</p>
                </body></html>"""
            )
        else:
            self.send_error(404)

    def _html(self, content):
        raw = content.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def test_autofill_saved_answers_workday_and_6_statuses():
    tmp_dir = tempfile.mkdtemp(prefix="freeuply_agent_test_")
    orig_db = application_agent.DB_FILE
    orig_proofs = application_agent.PROOFS_DIR
    orig_prof_dir = application_agent.PROFILE_DIR
    orig_ver_db = job_verifier.DB_PATH
    try:
        application_agent.DB_FILE = os.path.join(tmp_dir, "test_jobs.db")
        application_agent.PROOFS_DIR = os.path.join(tmp_dir, "proofs")
        application_agent.PROFILE_DIR = os.path.join(tmp_dir, "browser_profile")
        job_verifier.DB_PATH = application_agent.DB_FILE
        os.makedirs(application_agent.PROOFS_DIR, exist_ok=True)
        os.makedirs(application_agent.PROFILE_DIR, exist_ok=True)
        application_agent.ensure_agent_tables()
        job_verifier.ensure_verification_tables()
        conn = application_agent._connect_db()
        conn.execute(
            "CREATE TABLE IF NOT EXISTS applications (id TEXT PRIMARY KEY, direct_apply_url TEXT, status TEXT)"
        )
        conn.commit()
        conn.close()

        resume_pdf = os.path.join(tmp_dir, "Pranjali_Resume.pdf")
        with open(resume_pdf, "wb") as rf:
            rf.write(b"%PDF-1.4\n%Mock resume PDF for Playwright file input attachment\n")

        resume_text = (
            "Pranjali Ghode\nPune, Maharashtra, India\n"
            "Production Support Engineer with 3 years of experience.\n"
            "Skills: Python, SQL, Linux, Incident Management, Root Cause Analysis, REST API.\n"
            "Education: Bachelor of Technology (B.Tech) in Computer Science, 2022.\n"
        )
        profile = {
            "name": "Pranjali Ghode",
            "email": "pranjali@example.com",
            "phone": "9876543210",
            "resumes": {"support": resume_pdf},
            "saved_question_answers": {},
        }

        with socketserver.TCPServer(("127.0.0.1", 0), _MockPortalHandler) as httpd:
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"

            # A1. Independent Autofill Disabled -> Ready to Apply (0 fields filled)
            r_disabled = application_agent.run_application_agent(
                url=f"{base}/career/job-1",
                company="Acme Cloud",
                role="Technical Support Engineer",
                profile=profile,
                resume_text=resume_text,
                autofill_enabled=False,
                auto_submit_enabled=False,
            )
            assert r_disabled["tracking_status"] == "Ready to Apply", r_disabled
            assert r_disabled["filled_fields"] == []

            # A2. Smart Autofill ON, missing custom question -> stops at 'Autofilled', NEVER submits incomplete form!
            r_partial = application_agent.run_application_agent(
                url=f"{base}/career/job-1",
                company="Acme Cloud",
                role="Technical Support Engineer",
                profile=profile,
                resume_text=resume_text,
                autofill_enabled=True,
                auto_submit_enabled=True,
                explicit_submit_consent=True,
            )
            assert r_partial["tracking_status"] == "Autofilled", r_partial
            assert "Full Name" in r_partial["filled_fields"]
            assert "Skills" in r_partial["filled_fields"]
            assert "Degree" in r_partial["filled_fields"]
            assert any("Resume" in f for f in r_partial["filled_fields"]), r_partial["filled_fields"]
            assert len(r_partial["pending_questions"]) == 1

            # A3. Applicant provides answer -> saved in profile['saved_question_answers']; Auto-Submit OFF -> 'Awaiting Approval'
            custom_ans = {"shift_q": "Available for 24x7 rotational shifts and weekend on-call rotations."}
            profile["saved_question_answers"] = application_agent.merge_saved_question_answers(
                profile["saved_question_answers"],
                custom_ans,
                pending_questions=r_partial["pending_questions"],
            )
            r_review = application_agent.run_application_agent(
                url=f"{base}/career/job-1",
                company="Acme Cloud",
                role="Technical Support Engineer",
                profile=profile,
                custom_answers=custom_ans,
                existing_run_id=r_partial["run_id"],
                resume_text=resume_text,
                autofill_enabled=True,
                auto_submit_enabled=False,
            )
            assert r_review["tracking_status"] == "Awaiting Approval", r_review

            # A4. Applicant approves submission -> verified confirmation -> 'Submitted'
            r_sub = application_agent.run_application_agent(
                url=f"{base}/career/job-1",
                company="Acme Cloud",
                role="Technical Support Engineer",
                profile=profile,
                custom_answers=custom_ans,
                approve_submit=True,
                existing_run_id=r_review["run_id"],
                resume_text=resume_text,
                explicit_submit_consent=True,
            )
            assert r_sub["tracking_status"] == "Submitted", r_sub
            assert "thank you for applying" in r_sub["confirmation"].lower()

            # A5. Duplicate submission prevention on same job URL
            r_dup = application_agent.run_application_agent(
                url=f"{base}/career/job-1",
                company="Acme Cloud",
                role="Technical Support Engineer",
                profile=profile,
                resume_text=resume_text,
            )
            assert r_dup["tracking_status"] == "Submitted" and r_dup["duplicate_prevented"] is True, r_dup

            # B. Workday Multi-Step Wizard + Automatic Reuse of Saved Answer + Auto-Submit with Explicit Consent!
            # Notice custom_answers={} — the agent MUST reuse profile['saved_question_answers'] for the shift question on Step 2!
            r_wd = application_agent.run_application_agent(
                url=f"{base}/myworkdayjobs.com/job-2",
                company="Enterprise Workday Co",
                role="Production Support Engineer",
                profile=profile,
                custom_answers={},
                resume_text=resume_text,
                autofill_enabled=True,
                auto_submit_enabled=True,
                explicit_submit_consent=True,
            )
            assert r_wd["platform"] == "Workday", r_wd
            assert r_wd["tracking_status"] == "Submitted", f"Expected Workday multi-step flow to submit via saved answer reuse, got: {r_wd}"
            wd_posts = [p for path, p in _MockPortalHandler.submitted_payloads if path == "/career/submit-2"]
            assert wd_posts and "24x7 rotational" in wd_posts[0].get("wd_shift", [""])[0], wd_posts

            # C1. CAPTCHA / Security Wall -> Never bypassed, transitions cleanly to 'Manual Action Required'
            r_cap = application_agent.run_application_agent(
                url=f"{base}/career/captcha-wall",
                company="Protected Corp",
                role="Support Engineer",
                profile=profile,
                resume_text=resume_text,
            )
            assert r_cap["tracking_status"] == "Manual Action Required", r_cap

            # C2. Portal without confirmation evidence -> 'Submission Failed' (never falsely claims 'Submitted')
            r_fail = application_agent.run_application_agent(
                url=f"{base}/career/silent-fail",
                company="Silent Portal",
                role="System Support Engineer",
                profile=profile,
                resume_text=resume_text,
                autofill_enabled=True,
                auto_submit_enabled=True,
                explicit_submit_consent=True,
            )
            assert r_fail["tracking_status"] == "Submission Failed", r_fail

            httpd.shutdown()
        print("4. Playwright Autofill, Saved Answer Reuse, Workday 3-step Wizard, 6-Status Tracking & User Controls PASSED!")
    finally:
        application_agent.DB_FILE = orig_db
        application_agent.PROOFS_DIR = orig_proofs
        application_agent.PROFILE_DIR = orig_prof_dir
        job_verifier.DB_PATH = orig_ver_db
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    test_aggregator_and_search_blocking()
    test_job_title_variation_expansion()
    test_mandatory_fields_and_zero_date_fabrication()
    test_autofill_saved_answers_workday_and_6_statuses()
    print("\nALL DISCOVERY, VARIATION, AUTOFILL, WORKDAY & 6-STATUS ACCEPTANCE TESTS PASSED 100%!")
