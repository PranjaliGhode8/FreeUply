// FreeUply Content Script: Auto-clicks Apply, fills multi-step ATS forms, attaches resume, advances steps, and submits when ready
(function () {
  if (window.__freeuplyLoaded) return;
  window.__freeuplyLoaded = true;

  let cachedData = null;
  let autoFillEnabled = true;
  let autoStepEnabled = true;
  let autoSubmitEnabled = true;
  let fillTimer = null;
  let lastActionAt = 0;
  let hasSubmitted = false;

  function setNativeValue(el, val) {
    if (!el || val === undefined || val === null || val === "") return false;
    if (el.type === "password" || el.type === "hidden" || el.disabled || el.readOnly) return false;
    if (el.value && el.value.trim() !== "") return false;

    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    if (setter) {
      setter.call(el, val);
    } else {
      el.value = val;
    }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new Event("blur", { bubbles: true }));
    return true;
  }

  function isHoneypot(el) {
    const id = (el.id || "").toLowerCase();
    const name = (el.name || "").toLowerCase();
    if (id.startsWith("hp_") || name.startsWith("hp_")) return true;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 2 || rect.height <= 2) return true;
    return false;
  }

  function getFieldLabel(el) {
    const parts = [
      el.getAttribute("aria-label") || "",
      el.getAttribute("placeholder") || "",
      el.getAttribute("name") || "",
      el.getAttribute("id") || "",
      el.getAttribute("data-automation-id") || ""
    ];
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl) parts.push(lbl.innerText || "");
    }
    const parentLabel = el.closest("label");
    if (parentLabel) parts.push(parentLabel.innerText || "");
    const wrapper = el.closest("[data-automation-id], .field, .form-group, .application-question, li");
    if (wrapper) {
      const lbl = wrapper.querySelector("label, legend, h3, h4, span");
      if (lbl) parts.push(lbl.innerText || "");
    }
    return parts.join(" ").toLowerCase();
  }

  function attachResumeToFileInputs(resumeObj) {
    if (!resumeObj || !resumeObj.base64 || !resumeObj.name) return 0;
    const fileInputs = Array.from(document.querySelectorAll('input[type="file"]'));
    if (fileInputs.length === 0) return 0;

    let attachedCount = 0;
    try {
      const binStr = atob(resumeObj.base64);
      const bytes = new Uint8Array(binStr.length);
      for (let i = 0; i < binStr.length; i++) bytes[i] = binStr.charCodeAt(i);
      const file = new File([bytes], resumeObj.name, { type: resumeObj.type || "application/pdf" });

      fileInputs.forEach((input) => {
        if (input.files && input.files.length > 0) return;
        const label = getFieldLabel(input);
        if (label.includes("cover") && fileInputs.length > 1) return;

        const dt = new DataTransfer();
        dt.items.add(file);
        input.files = dt.files;
        input.dispatchEvent(new Event("change", { bubbles: true }));
        input.dispatchEvent(new Event("input", { bubbles: true }));
        attachedCount++;
      });
    } catch (e) {
      console.warn("FreeUply resume attach skipped:", e);
    }
    return attachedCount;
  }

  function isVisible(el) {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    return style.display !== "none" && style.visibility !== "hidden" && el.offsetParent !== null;
  }

  function hasBlockingGate() {
    const captcha = document.querySelector(
      'iframe[src*="captcha"], iframe[src*="recaptcha"], iframe[src*="turnstile"], iframe[src*="hcaptcha"], .g-recaptcha, .cf-turnstile'
    );
    const password = document.querySelector('input[type="password"]');
    if (captcha && isVisible(captcha)) return "Paused: Solve CAPTCHA to continue";
    if (password && isVisible(password)) return "Paused: Sign in / Create Account required";
    return null;
  }

  function findSubmitButton() {
    const selectors = [
      '[data-automation-id="submit"]',
      '#submit_app',
      'button.postings-btn-submit',
      'button[type="submit"]',
      'input[type="submit"]'
    ];
    for (const sel of selectors) {
      const candidates = Array.from(document.querySelectorAll(sel));
      for (const btn of candidates) {
        if (!isVisible(btn) || btn.disabled) continue;
        const txt = (btn.innerText || btn.value || btn.getAttribute("aria-label") || "").toLowerCase();
        if (txt.includes("submit") || txt.includes("apply") || sel === "#submit_app" || sel === '[data-automation-id="submit"]') {
          return btn;
        }
      }
    }
    return null;
  }

  function hasUnfilledRequiredFields() {
    const reqs = Array.from(document.querySelectorAll("[required], [aria-required='true']"));
    for (const el of reqs) {
      if (!isVisible(el) || isHoneypot(el)) continue;
      if (el.type === "checkbox" && !el.checked) return true;
      if ((el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT") && (!el.value || !el.value.trim())) {
        return true;
      }
    }
    return false;
  }

  function tryAutoClickApplyOrNext(filledCount, attachedCount) {
    const now = Date.now();
    if (now - lastActionAt < 1800) return null;

    // 1. Workday / Ashby / Greenhouse / Lever Job Description page -> click "Apply"
    const applySelectors = [
      '[data-automation-id="adventureButton"]',
      'a[data-automation-id="applyButton"]',
      'button[data-automation-id="applyButton"]',
      '#apply_button',
      'a.postings-btn[href*="/apply"]',
      'a[href*="/application"]',
      'a[href*="/apply"]'
    ];
    for (const sel of applySelectors) {
      const btn = document.querySelector(sel);
      if (btn && isVisible(btn) && /\bapply\b/i.test(btn.innerText || btn.getAttribute("aria-label") || "apply")) {
        lastActionAt = now;
        btn.click();
        return "Clicked Apply";
      }
    }
    const genericApplyBtn = Array.from(document.querySelectorAll("a, button")).find(el => {
      if (!isVisible(el)) return false;
      const t = (el.innerText || "").trim().toLowerCase();
      return t === "apply" || t === "apply now" || t === "apply for this job";
    });
    if (genericApplyBtn) {
      lastActionAt = now;
      genericApplyBtn.click();
      return "Clicked Apply";
    }

    // 2. Workday Apply Modal -> click "Autofill with Resume"
    const autofillBtn = document.querySelector('[data-automation-id="autofillWithResume"], a[href*="/apply/autofillWithResume"]');
    if (autofillBtn && isVisible(autofillBtn)) {
      lastActionAt = now;
      autofillBtn.click();
      return "Selected Autofill with Resume";
    }

    // 3. Stop if CAPTCHA or Login/Password gate is present
    const gate = hasBlockingGate();
    if (gate) return gate;

    // 4. Advance multi-step wizard ("Save and Continue" / "Next") if we filled or attached on this step
    if (autoStepEnabled && (filledCount > 0 || attachedCount > 0)) {
      const nextBtn = document.querySelector(
        '[data-automation-id="bottom-navigation-next-button"], button[data-automation-id="pageFooterNextButton"]'
      );
      if (nextBtn && isVisible(nextBtn) && !nextBtn.disabled) {
        const txt = (nextBtn.innerText || "").toLowerCase();
        if (!txt.includes("submit")) {
          lastActionAt = now;
          setTimeout(() => nextBtn.click(), 600);
          return "Advancing to next step...";
        }
      }
    }

    // 5. Auto-Submit when all required fields are filled and resume is attached (no CAPTCHA/login)
    if (autoSubmitEnabled && !hasSubmitted && (filledCount > 0 || attachedCount > 0)) {
      if (hasUnfilledRequiredFields()) {
        return "Paused: Fill remaining required field(s) to submit";
      }
      const submitBtn = findSubmitButton();
      if (submitBtn) {
        hasSubmitted = true;
        lastActionAt = now;
        setTimeout(() => submitBtn.click(), 900);
        return "Submitting application...";
      }
    }
    return null;
  }

  function runAutoFill(profile, resumeObj, allowStepAdvance = false) {
    if (!profile) return { filled: 0, attached: 0, action: "No synced profile" };

    const fullName = (profile.name || "").trim();
    const nameParts = fullName.split(/\s+/);
    const firstName = nameParts[0] || "";
    const lastName = nameParts.length > 1 ? nameParts.slice(1).join(" ") : "";
    const cleanPhone = (profile.phone || "").replace(/[^0-9+]/g, "");
    const shortPhone = cleanPhone.replace(/^\+91/, "").slice(-10);

    const inputs = Array.from(document.querySelectorAll("input, textarea"));
    let filled = 0;

    inputs.forEach((el) => {
      if (!isVisible(el) || isHoneypot(el)) return;
      const type = (el.type || "").toLowerCase();
      if (["hidden", "submit", "button", "file", "checkbox", "radio", "password"].includes(type)) return;

      const label = getFieldLabel(el);

      if (/\b(first[\s_-]*name|legalname\.firstname)\b/.test(label)) {
        if (setNativeValue(el, firstName)) filled++;
      } else if (/\b(last[\s_-]*name|surname|family[\s_-]*name|legalname\.lastname)\b/.test(label)) {
        if (setNativeValue(el, lastName)) filled++;
      } else if (/\b(full[\s_-]*name|your name|candidate name|cname)\b/.test(label) || (label.includes("name") && !label.includes("company") && !label.includes("first") && !label.includes("last"))) {
        if (setNativeValue(el, fullName)) filled++;
      } else if (type === "email" || label.includes("email")) {
        if (setNativeValue(el, profile.email)) filled++;
      } else if (type === "tel" || label.includes("phone") || label.includes("mobile")) {
        if (setNativeValue(el, shortPhone || cleanPhone)) filled++;
      } else if (label.includes("linkedin")) {
        if (setNativeValue(el, profile.linkedin)) filled++;
      } else if (label.includes("github") || label.includes("portfolio") || label.includes("website")) {
        if (setNativeValue(el, profile.github)) filled++;
      } else if (label.includes("city") || label.includes("location") || label.includes("address")) {
        if (setNativeValue(el, profile.location || "")) filled++;
      } else if (label.includes("notice")) {
        if (setNativeValue(el, profile.noticePeriod || "15 Days")) filled++;
      } else if (label.includes("current") && (label.includes("ctc") || label.includes("salary") || label.includes("compensation"))) {
        if (setNativeValue(el, profile.currentCtc || "")) filled++;
      } else if ((label.includes("expected") || label.includes("desired") || label.includes("csalary")) && (label.includes("ctc") || label.includes("salary") || label.includes("compensation"))) {
        const rawSal = String(profile.expectedCtc || "");
        const nums = rawSal.match(/\d+(?:\.\d+)?/g);
        const cleanSal = (label.includes("csalary") && nums && nums.length > 0) ? nums[nums.length - 1] : rawSal;
        if (setNativeValue(el, cleanSal)) filled++;
      } else if (label.includes("experience") && (label.includes("year") || label.includes("total"))) {
        if (setNativeValue(el, profile.experience || "")) filled++;
      } else if (el.tagName === "TEXTAREA" && (label.includes("cover") || label.includes("ccoverletter"))) {
        if (setNativeValue(el, profile.coverNote || "")) filled++;
      } else if (el.tagName === "TEXTAREA" && (label.includes("summary") || label.includes("csummary"))) {
        if (setNativeValue(el, profile.coverNote || "")) filled++;
      }
    });

    // Tick standard consent / agreement checkboxes if present & unchecked
    document.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
      if (!isVisible(cb) || cb.checked) return;
      const lbl = getFieldLabel(cb);
      if (lbl.includes("agree") || lbl.includes("consent") || lbl.includes("terms") || lbl.includes("acknowledge")) {
        cb.click();
        filled++;
      }
    });

    const attached = attachResumeToFileInputs(resumeObj);
    const action = allowStepAdvance ? tryAutoClickApplyOrNext(filled, attached) : null;
    return { filled, attached, action };
  }

  function showFloatingBadge(statusText) {
    let badge = document.getElementById("freeuply-ext-pill");
    if (!badge) {
      badge = document.createElement("div");
      badge.id = "freeuply-ext-pill";
      badge.style.cssText = [
        "position:fixed",
        "bottom:18px",
        "right:18px",
        "z-index:2147483647",
        "background:#0f172a",
        "color:#fff",
        "font-family:-apple-system,BlinkMacSystemFont,sans-serif",
        "font-size:12px",
        "font-weight:600",
        "padding:10px 14px",
        "border-radius:12px",
        "box-shadow:0 10px 25px rgba(0,0,0,0.25)",
        "display:flex",
        "align-items:center",
        "gap:10px",
        "border:1px solid rgba(255,255,255,0.14)"
      ].join(";");
      document.body.appendChild(badge);
    }

    badge.innerHTML = `
      <span id="freeuply-ext-status">${statusText}</span>
      <button id="freeuply-ext-btn" style="background:#fff;color:#0f172a;border:none;border-radius:8px;padding:4px 10px;font-size:11px;font-weight:700;cursor:pointer;">
        Auto-Fill Step
      </button>
    `;
    badge.querySelector("#freeuply-ext-btn").onclick = () => {
      if (!cachedData) return;
      const res = runAutoFill(cachedData.freeuplyProfile, cachedData.freeuplyResume, true);
      const parts = [`FreeUply: Filled ${res.filled}`];
      if (res.attached) parts.push(`Attached ${cachedData.freeuplyResume?.name || "resume"}`);
      if (res.action) parts.push(res.action);
      badge.querySelector("#freeuply-ext-status").innerText = parts.join(" · ");
    };
  }

  function scheduleFill() {
    if (!autoFillEnabled || !cachedData || !cachedData.freeuplyProfile) return;
    clearTimeout(fillTimer);
    fillTimer = setTimeout(() => {
      const res = runAutoFill(cachedData.freeuplyProfile, cachedData.freeuplyResume, true);
      const parts = [];
      if (res.filled > 0) parts.push(`Filled ${res.filled}`);
      if (res.attached > 0) parts.push("Attached resume");
      if (res.action) parts.push(res.action);
      showFloatingBadge(parts.length > 0 ? `FreeUply: ${parts.join(" · ")}` : "FreeUply Ready");
    }, 900);
  }

  chrome.storage.local.get(
    ["freeuplyProfile", "freeuplyResume", "freeuplyAutoEnabled", "freeuplyAutoSubmit"],
    (data) => {
      cachedData = data;
      autoFillEnabled = data.freeuplyAutoEnabled !== false;
      autoSubmitEnabled = data.freeuplyAutoSubmit !== false;
      if (data.freeuplyProfile) {
        scheduleFill();
      } else {
        showFloatingBadge("FreeUply: Open FreeUply to sync profile");
      }
    }
  );

  const observer = new MutationObserver(() => {
    scheduleFill();
  });
  observer.observe(document.documentElement, { childList: true, subtree: true });

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg && msg.type === "FREEUPLY_MANUAL_FILL") {
      chrome.storage.local.get(["freeuplyProfile", "freeuplyResume", "freeuplyAutoSubmit"], (data) => {
        cachedData = data;
        autoSubmitEnabled = data.freeuplyAutoSubmit !== false;
        const res = runAutoFill(data.freeuplyProfile, data.freeuplyResume, true);
        const parts = [`Filled ${res.filled}`];
        if (res.attached) parts.push("Attached resume");
        if (res.action) parts.push(res.action);
        showFloatingBadge(`FreeUply: ${parts.join(" · ")}`);
        sendResponse(res);
      });
      return true;
    }
  });
})();
