// FreeUply Content Script: Auto-fills ATS & job portal forms and attaches saved resume
(function () {
  if (window.__freeuplyLoaded) return;
  window.__freeuplyLoaded = true;

  let cachedData = null;
  let autoFillEnabled = true;
  let fillTimer = null;

  function setNativeValue(el, val) {
    if (!el || val === undefined || val === null || val === "") return false;
    if (el.type === "password" || el.type === "hidden" || el.disabled || el.readOnly) return false;
    if (el.value && el.value.trim() !== "") return false; // Do not overwrite user-typed values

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
    const wrapper = el.closest("[data-automation-id], .field, .form-group, .application-question");
    if (wrapper) {
      const lbl = wrapper.querySelector("label, legend, span");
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
        // Skip cover-letter-only inputs if a resume input exists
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

  function runAutoFill(profile, resumeObj) {
    if (!profile) return { filled: 0, attached: 0 };

    const fullName = (profile.name || "").trim();
    const nameParts = fullName.split(/\s+/);
    const firstName = nameParts[0] || "";
    const lastName = nameParts.length > 1 ? nameParts.slice(1).join(" ") : "";
    const cleanPhone = (profile.phone || "").replace(/[^0-9+]/g, "");
    const shortPhone = cleanPhone.replace(/^\+91/, "").slice(-10);

    const inputs = Array.from(document.querySelectorAll("input, textarea"));
    let filled = 0;

    inputs.forEach((el) => {
      const type = (el.type || "").toLowerCase();
      if (["hidden", "submit", "button", "file", "checkbox", "radio", "password"].includes(type)) return;

      const label = getFieldLabel(el);

      if (/\b(first[\s_-]*name|legalname\.firstname)\b/.test(label)) {
        if (setNativeValue(el, firstName)) filled++;
      } else if (/\b(last[\s_-]*name|surname|family[\s_-]*name|legalname\.lastname)\b/.test(label)) {
        if (setNativeValue(el, lastName)) filled++;
      } else if (/\b(full[\s_-]*name|your name|candidate name)\b/.test(label) || (label.includes("name") && !label.includes("company") && !label.includes("first") && !label.includes("last"))) {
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
      } else if (label.includes("expected") && (label.includes("ctc") || label.includes("salary") || label.includes("compensation"))) {
        if (setNativeValue(el, profile.expectedCtc || "")) filled++;
      } else if (label.includes("experience") && (label.includes("year") || label.includes("total"))) {
        if (setNativeValue(el, profile.experience || "")) filled++;
      }
    });

    const attached = attachResumeToFileInputs(resumeObj);
    return { filled, attached };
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
        Fill Step
      </button>
    `;
    badge.querySelector("#freeuply-ext-btn").onclick = () => {
      if (!cachedData) return;
      const res = runAutoFill(cachedData.freeuplyProfile, cachedData.freeuplyResume);
      badge.querySelector("#freeuply-ext-status").innerText =
        `FreeUply: Filled ${res.filled} field(s)` + (res.attached ? ` · Attached ${cachedData.freeuplyResume.name}` : "");
    };
  }

  function scheduleFill() {
    if (!autoFillEnabled || !cachedData || !cachedData.freeuplyProfile) return;
    clearTimeout(fillTimer);
    fillTimer = setTimeout(() => {
      const res = runAutoFill(cachedData.freeuplyProfile, cachedData.freeuplyResume);
      if (res.filled > 0 || res.attached > 0) {
        showFloatingBadge(
          `FreeUply: Filled ${res.filled} field(s)` + (res.attached ? ` · Attached resume` : "")
        );
      } else {
        showFloatingBadge("FreeUply Ready");
      }
    }, 900);
  }

  chrome.storage.local.get(["freeuplyProfile", "freeuplyResume", "freeuplyAutoEnabled"], (data) => {
    cachedData = data;
    autoFillEnabled = data.freeuplyAutoEnabled !== false;
    if (data.freeuplyProfile) {
      scheduleFill();
    }
  });

  // Re-run when multi-step ATS forms (like Workday) render new steps dynamically
  const observer = new MutationObserver(() => {
    scheduleFill();
  });
  observer.observe(document.documentElement, { childList: true, subtree: true });

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg && msg.type === "FREEUPLY_MANUAL_FILL") {
      chrome.storage.local.get(["freeuplyProfile", "freeuplyResume"], (data) => {
        cachedData = data;
        const res = runAutoFill(data.freeuplyProfile, data.freeuplyResume);
        showFloatingBadge(`FreeUply: Filled ${res.filled} field(s)` + (res.attached ? ` · Attached resume` : ""));
        sendResponse(res);
      });
      return true;
    }
  });
})();
