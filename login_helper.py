#!/usr/bin/env python3
"""
Login Helper for Job Portals
Opens a persistent Chromium desktop window so the user can log into
LinkedIn, Naukri, Indeed, or any job portal once.
Cookies and session are saved to .browser_profile permanently.
"""

import os
import sys
import time
from playwright.sync_api import sync_playwright

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.join(BASE_DIR, ".browser_profile")
os.makedirs(PROFILE_DIR, exist_ok=True)

URLS = {
    "linkedin": "https://www.linkedin.com/login",
    "naukri": "https://www.naukri.com/nlogin/login",
    "indeed": "https://secure.indeed.com/account/login",
    "wellfound": "https://wellfound.com/login",
    "instahyre": "https://www.instahyre.com/candidate/login/"
}

def open_login(portal="linkedin"):
    target_url = URLS.get(portal.lower(), "https://www.linkedin.com/login")
    print(f"[*] Launching persistent browser for {portal}: {target_url}")
    
    with sync_playwright() as p:
        # Launch visible browser with persistent session
        context = p.chromium.launch_persistent_context(
            PROFILE_DIR,
            headless=False,
            viewport={"width": 1280, "height": 800},
            args=["--disable-blink-features=AutomationControlled"]
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(target_url)
        print("[*] Browser window is open. Please log in.")
        print("[*] Close the browser window when finished logging in.")
        
        # Keep alive while browser window is open
        try:
            while len(context.pages) > 0:
                time.sleep(1)
        except Exception:
            pass
            
        print("[*] Saved session cookies to .browser_profile successfully.")
        try:
            context.close()
        except:
            pass

if __name__ == "__main__":
    portal_arg = sys.argv[1] if len(sys.argv) > 1 else "linkedin"
    open_login(portal_arg)
