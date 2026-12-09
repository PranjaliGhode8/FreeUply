# Publishing FreeUply AutoFill Assistant to Chrome Web Store

1. **Package Ready:** `dist/freeuply-extension-v1.2.0.zip` contains all required Manifest V3 files, icons (`16x16`, `48x48`, `128x128`), and `PRIVACY.md`.
2. **Register Developer Account:** Visit the [Chrome Web Store Developer Dashboard](https://chrome.google.com/webstore/devconsole) and sign in (one-time \$5 Google registration fee).
3. **Upload Package:** Click **New Item** → upload `dist/freeuply-extension-v1.2.0.zip`.
4. **Store Listing Details:**
   - **Title:** FreeUply AutoFill Assistant
   - **Category:** Productivity
   - **Privacy Policy URL:** Link to `https://freeuply.in/freeuply-extension/PRIVACY.md` (or host `PRIVACY.md` on `freeuply.in`).
   - **Permission Justifications:**
     - `storage`: Stores the applicant's profile and resume locally for autofilling forms.
     - `activeTab`: Reads form inputs on the currently active job application tab when triggered by the user.
5. **Submit for Review:** Click **Submit for Review**. Once approved, share the Chrome Web Store install link on `freeuply.in`.
