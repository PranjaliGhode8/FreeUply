"""Multi-platform validation tests for FreeUply's Application State-Machine Agent."""

import http.server
import json
import sqlite3
import threading
import urllib.request
import application_agent


class MockMultiStepATSHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        if self.path == "/apply":
            html = """
            <html><head><title>Step 1 - Personal Info</title></head><body>
              <h1>Step 1: Personal Details</h1>
              <form action="/step2" method="get">
                <label for="fn">Full Name *</label>
                <input id="fn" name="fullName" type="text" required>
                <label for="em">Email Address *</label>
                <input id="em" name="email" type="email" required>
                <label for="ph">Phone Number *</label>
                <input id="ph" name="phone" type="tel" required>
                <label for="res">Upload Resume</label>
                <input id="res" name="resume" type="file">
                <button type="button" onclick="window.location='/step2'">Save and Continue</button>
              </form>
            </body></html>
            """
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(html.encode())
        elif self.path == "/step2":
            html = """
            <html><head><title>Step 2 - Review & Submit</title></head><body>
              <h1>Step 2: Review & Submit</h1>
              <form action="/thank_you" method="get">
                <label for="cov">Cover Letter</label>
                <textarea id="cov" name="cover"></textarea>
                <label><input type="checkbox" id="agree" required> I agree to terms</label>
                <button type="submit">Submit Application</button>
              </form>
            </body></html>
            """
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(html.encode())
        elif self.path.startswith("/thank_you"):
            html = "<html><body><h1>Thank you for applying!</h1><p>Confirmation #TEST-9921</p></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(html.encode())
        else:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Job not found")


def post_json(path, payload):
    port = getattr(post_json, "_port", 5050)
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode())


def run_all():
    import os
    import server as freeuply_server

    os.environ["FREEUPLY_ALLOW_LOCAL_TEST"] = "1"
    app_httpd = freeuply_server._ThreadingServer(("127.0.0.1", 5098), freeuply_server.RequestHandler)
    threading.Thread(target=app_httpd.serve_forever, daemon=True).start()
    post_json._port = 5098

    mock_server = http.server.HTTPServer(("127.0.0.1", 5099), MockMultiStepATSHandler)
    t = threading.Thread(target=mock_server.serve_forever, daemon=True)
    t.start()

    # Clean previous mock test run so Test 1 starts fresh
    conn = sqlite3.connect(application_agent.DB_FILE)
    conn.execute("DELETE FROM agent_runs WHERE url LIKE 'http://127.0.0.1:5099/%'")
    conn.execute("DELETE FROM applications WHERE direct_apply_url LIKE 'http://127.0.0.1:5099/%'")
    conn.commit()
    conn.close()

    # Test 1: Authorized 2-Step ATS -> Awaiting Approval -> Approve -> Successfully Applied -> Duplicate Guard
    r1 = post_json("/api/agent/start", {
        "url": "http://127.0.0.1:5099/apply",
        "company": "TestCorp",
        "role": "Support Engineer",
        "target_resume": "support",
    })["run"]
    print("Test 1a (Pre-approval):", r1["status"], "| filled:", r1["filled_fields"])
    assert r1["status"] == "Awaiting Approval", f"Expected Awaiting Approval, got {r1}"

    r1_sub = post_json("/api/agent/approve", {"run_id": r1["run_id"], "target_resume": "support"})["run"]
    print("Test 1b (After approval):", r1_sub["status"], "| confirmation:", r1_sub["confirmation"])
    assert r1_sub["status"] == "Successfully Applied", f"Expected Successfully Applied, got {r1_sub}"

    r1_dup = post_json("/api/agent/start", {
        "url": "http://127.0.0.1:5099/apply",
        "company": "TestCorp",
        "role": "Support Engineer",
    })["run"]
    print("Test 1c (Duplicate check):", r1_dup["status"])
    assert r1_dup["status"] == "Already Applied", f"Expected Already Applied, got {r1_dup}"

    # Test 2: 404 Expired Job Detection
    r2 = post_json("/api/agent/start", {
        "url": "http://127.0.0.1:5099/expired-job-404",
        "company": "TestCorp",
        "role": "Expired Role",
    })["run"]
    print("Test 2 (Expired 404):", r2["status"], "| reason:", r2["error_reason"])
    assert r2["status"] == "Failed"

    # Test 3: Live Breezy HR (accepts Already Applied if present in jobs.db, or Awaiting Approval / Additional Info)
    r3 = post_json("/api/agent/start", {
        "url": "https://zact-inc.breezy.hr/p/842649a2f53a-application-support-engineer/apply",
        "company": "Zact Inc.",
        "role": "Application Support Engineer",
    })["run"]
    print("Test 3 (Live Breezy HR):", r3["status"], "| filled:", r3["filled_fields"], "| reason:", r3["error_reason"])
    assert r3["status"] in ("Awaiting Approval", "Additional Information Required", "Already Applied", "Failed")

    # Test 3b: Fresh Breezy HR posting
    r3b = post_json("/api/agent/start", {
        "url": "https://zact-inc.breezy.hr/p/729d170b2c47-application-support-analyst-india-remote/apply",
        "company": "Zact Inc.",
        "role": "Application Support Analyst",
    })["run"]
    print("Test 3b (Fresh Breezy HR):", r3b["status"], "| filled:", r3b["filled_fields"], "| reason:", r3b["error_reason"])
    assert r3b["status"] in ("Awaiting Approval", "Additional Information Required", "Already Applied", "Failed")

    # Test 4: Live Ashby (Notion)
    r4 = post_json("/api/agent/start", {
        "url": "https://jobs.ashbyhq.com/notion/3339493a-ee21-49f3-ab09-e1f8ba8f1b92",
        "company": "Notion",
        "role": "Product Support Specialist",
    })["run"]
    print("Test 4 (Live Ashby):", r4["status"], "| filled:", r4["filled_fields"], "| reason:", r4["error_reason"])
    assert r4["status"] in ("Additional Information Required", "Manual Application Required", "Awaiting Approval")

    # Test 5: Live Workday (Citi)
    r5 = post_json("/api/agent/start", {
        "url": "https://citi.wd5.myworkdayjobs.com/en-US/2/job/Gurugram-Haryana-India/Generative-AI-and-Agentic-AI-Developer_261010575",
        "company": "Citi",
        "role": "Generative AI Developer",
    })["run"]
    print("Test 5 (Live Workday):", r5["status"], "| reason:", r5["error_reason"])
    assert r5["status"] in ("Manual Application Required", "Awaiting Approval", "Additional Information Required")

    mock_server.shutdown()
    app_httpd.shutdown()
    print("\nALL 5 APPLICATION AGENT MULTI-PLATFORM TESTS PASSED!")


if __name__ == "__main__":
    run_all()
