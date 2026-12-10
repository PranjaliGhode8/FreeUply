// FreeUply Content Script: Loop-free multi-step ATS filler, Workday listbox handler, resume attacher, and auto-submitter
(function () {
  if (window.__freeuplyLoaded) return;
  window.__freeuplyLoaded = true;

  let cachedData = null;
  let autoFillEnabled = true;
  let autoStepEnabled = true;
  let autoSubmitEnabled = false; // Approval-first by default: user reviews & approves Submit
  let fillTimer = null;
  let isRunning = false;
  let lastActionAt = 0;
  let lastStatusText = "";
  const clickedActions = new Set();
  const filledListboxes = new WeakSet();
  const draftedQuestions = new WeakSet();
  let lastDraftMeta = { engine: "local_grounded", smartPrompt: "", questions: [] };

  function isVisible(el) {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function isHoneypot(el) {
    const id = (el.id || "").toLowerCase();
    const name = (el.name || "").toLowerCase();
    if (id.startsWith("hp_") || name.startsWith("hp_")) return true;
    const rect = el.getBoundingClientRect();
    return rect.width <= 2 || rect.height <= 2;
  }

  function setNativeValue(el, val, overwrite = false) {
    if (!el || val === undefined || val === null || val === "") return false;
    if (el.type === "password" || el.type === "hidden" || el.disabled || el.readOnly) return false;
    if (!overwrite && el.value && el.value.trim() !== "") return false;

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
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl) parts.push(lbl.innerText || "");
      } catch (_) {}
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

  function getQuestionPrompt(el) {
    if (el.id) {
      try {
        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl && lbl.innerText.trim()) return lbl.innerText.trim().slice(0, 320);
      } catch (_) {}
    }
    const parentLabel = el.closest("label");
    if (parentLabel && parentLabel.innerText.trim()) return parentLabel.innerText.trim().slice(0, 320);
    const wrapper = el.closest("[data-automation-id], .field, .form-group, .application-question, li, div");
    if (wrapper) {
      const lbl = wrapper.querySelector("label, legend, h3, h4, p, span");
      if (lbl && lbl.innerText.trim().length > 4) return lbl.innerText.trim().slice(0, 320);
    }
    return (el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.getAttribute("name") || "").trim().slice(0, 320);
  }

  function buildOfflineGroundedAnswer(prompt, profile) {
    const q = String(prompt || "").toLowerCase();
    const normQ = q.replace(/[^a-z0-9]+/g, " ").trim();
    const savedMap = (profile && profile.saved_question_answers) || {};
    if (normQ && savedMap[normQ]) return savedMap[normQ];
    for (const [sk, sv] of Object.entries(savedMap)) {
      if (sk.length >= 6 && normQ.includes(sk) && sv) return sv;
    }

    const role = (profile && (profile.currentRole || profile.current_title)) ? ` as a ${profile.currentRole || profile.current_title}` : "";
    const co = (profile && (profile.currentCompany || profile.current_company)) ? ` at ${profile.currentCompany || profile.current_company}` : "";
    const exp = (profile && profile.experience) ? `${profile.experience} of verified experience` : "my documented background";
    const skills = (profile && profile.skills) ? profile.skills : "the verified skills and projects on my attached resume";
    const companyName = (document.querySelector('meta[property="og:site_name"]')?.content || document.title.split(/[|\-–]/)[0] || "your team").trim();

    if (q.includes("why ") || q.includes("interest") || q.includes("motivat")) {
      return `I am interested in joining ${companyName} because this opening aligns directly with ${exp}${role}${co} and my hands-on work with ${skills}.`;
    }
    if (q.includes("cross-functional") || q.includes("collaborat") || q.includes("stakeholder")) {
      return `Drawing on ${exp}${role}${co}, I collaborate across engineering and stakeholder teams with clear documentation and structured problem-solving (${skills}).`;
    }
    return `Based on ${exp}${role}${co}, my verified background in ${skills} aligns with the requirements of this position.`;
  }

  function collectVisibleQuestions(includeFilled = false) {
    const textareas = Array.from(document.querySelectorAll("textarea"));
    const list = [];
    textareas.forEach((el, idx) => {
      if (!isVisible(el) || isHoneypot(el) || el.closest("#freeuply-ext-pill")) return;
      if (el.disabled || el.readOnly) return;
      if (!includeFilled && el.value && el.value.trim() !== "") return;
      if (!includeFilled && draftedQuestions.has(el)) return;
      const lowerLbl = getFieldLabel(el);
      if (lowerLbl.includes("search") || lowerLbl.includes("filter") || lowerLbl.includes("captcha")) return;
      const prompt = getQuestionPrompt(el);
      if (!prompt || prompt.length < 4) return;
      list.push({
        el,
        key: el.name || el.id || `ext_q_${idx}`,
        label: prompt
      });
    });
    return list;
  }

  async function draftOpenEndedTextareas(profile, options = {}) {
    const force = Boolean(options && options.force);
    const extraInstruction = (options && options.extraInstruction) || "";
    const pending = collectVisibleQuestions(force);
    if (pending.length === 0) return 0;

    pending.forEach((p) => draftedQuestions.add(p.el));

    const companyName = (document.querySelector('meta[property="og:site_name"]')?.content || document.title.split(/[|\-–]/)[0] || location.hostname).trim();
    const roleTitle = (document.querySelector("h1, h2")?.innerText || document.title || "Target Role").trim().slice(0, 140);
    const jdSnippet = (document.body.innerText || "").replace(/\s+/g, " ").trim().slice(0, 1200);

    let serverAnswers = {};
    let usedEngine = "local_grounded";
    let smartPrompt = "";
    try {
      const resp = await new Promise((resolve) => {
        chrome.runtime.sendMessage(
          {
            type: "FREEUPLY_DRAFT_ANSWERS",
            payload: {
              company: companyName,
              role: roleTitle,
              jd_snippet: jdSnippet,
              preferred_engine: (profile && profile.aiProvider) || "auto",
              extra_instruction: extraInstruction,
              questions: pending.slice(0, 8).map((p) => ({ key: p.key, label: p.label }))
            }
          },
          (res) => resolve(chrome.runtime.lastError ? null : res)
        );
      });
      if (resp && resp.ok && resp.answers) {
        serverAnswers = resp.answers;
        usedEngine = resp.engine || "local_grounded";
        smartPrompt = resp.smart_prompt || "";
      }
    } catch (_) {}

    if (!smartPrompt) {
      const qLines = pending.slice(0, 8).map((p) => `- ${p.label}`).join("\n");
      smartPrompt = `Help me answer these application questions naturally in first person for ${roleTitle} at ${companyName}:\n${qLines}\n\nMy summary: ${(profile && profile.coverNote) || ""}` + (extraInstruction ? `\nExtra guidance: ${extraInstruction}` : "");
    }
    lastDraftMeta = { engine: usedEngine, smartPrompt, questions: pending.slice(0, 8) };

    let drafted = 0;
    pending.slice(0, 8).forEach((p) => {
      const ans = (serverAnswers[p.key] && String(serverAnswers[p.key]).trim())
        || buildOfflineGroundedAnswer(p.label, profile);
      if (setNativeValue(p.el, ans, force)) drafted++;
    });
    return drafted;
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

  function fillSelectElements(profile) {
    let changed = 0;
    document.querySelectorAll("select").forEach((sel) => {
      if (!isVisible(sel) || sel.disabled) return;
      if (sel.selectedIndex > 0 && sel.value) return;
      const lbl = getFieldLabel(sel);
      const opts = Array.from(sel.options);
      let target = null;

      if (lbl.includes("country")) {
        target = opts.find((o) => o.text.toLowerCase().includes((profile.country || "india").toLowerCase()));
      } else if (lbl.includes("state") && profile.state) {
        target = opts.find((o) => o.text.toLowerCase().includes(profile.state.toLowerCase()));
      } else if (lbl.includes("hear") || lbl.includes("source")) {
        target = opts.find((o) => /linkedin|job board|website|online/i.test(o.text));
      } else if (lbl.includes("degree") || lbl.includes("education")) {
        target = opts.find((o) => /bachelor|b\.?tech|b\.?e|engineering/i.test(o.text));
      } else if (lbl.includes("previous") || lbl.includes("former")) {
        target = opts.find((o) => /^no$/i.test(o.text.trim()));
      } else if (lbl.includes("authoriz") || lbl.includes("eligible") || lbl.includes("relocat") || lbl.includes("shift")) {
        target = opts.find((o) => /^yes$/i.test(o.text.trim()));
      }

      if (target) {
        sel.value = target.value;
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        changed++;
      }
    });
    return changed;
  }

  async function fillWorkdayListboxes(profile) {
    const listboxes = Array.from(document.querySelectorAll('button[aria-haspopup="listbox"]'));
    let changed = 0;

    for (const btn of listboxes) {
      if (!isVisible(btn) || btn.disabled || filledListboxes.has(btn)) continue;
      const currentText = (btn.innerText || "").trim().toLowerCase();
      if (currentText && currentText !== "select one" && !currentText.includes("choose")) continue;

      const lbl = getFieldLabel(btn);
      let matcher = null;
      if (lbl.includes("country")) {
        const c = (profile.country || "india").toLowerCase();
        matcher = (t) => t.includes(c);
      } else if (lbl.includes("state") && profile.state) {
        const st = profile.state.toLowerCase();
        matcher = (t) => t.includes(st);
      } else if (lbl.includes("phone") && lbl.includes("type")) {
        matcher = (t) => t.includes("mobile") || t.includes("cell");
      } else if (lbl.includes("hear") || lbl.includes("source")) {
        matcher = (t) => /linkedin|job board|careers|website|online/.test(t);
      } else if (lbl.includes("previous") || lbl.includes("former")) {
        matcher = (t) => t === "no";
      } else if (lbl.includes("authoriz") || lbl.includes("eligible") || lbl.includes("relocat") || lbl.includes("shift")) {
        matcher = (t) => t === "yes";
      }

      if (!matcher) continue;
      filledListboxes.add(btn);
      btn.click();
      await new Promise((r) => setTimeout(r, 250));
      const options = Array.from(document.querySelectorAll('[role="option"], [data-automation-id="promptOption"]'));
      const pick = options.find((o) => isVisible(o) && matcher((o.innerText || "").trim().toLowerCase()));
      if (pick) {
        pick.click();
        changed++;
        await new Promise((r) => setTimeout(r, 150));
      } else {
        document.body.click();
      }
    }
    return changed;
  }

  function fillRadioGroups() {
    let changed = 0;
    const seenGroups = new Set();
    document.querySelectorAll('input[type="radio"]').forEach((r) => {
      if (!r.name || seenGroups.has(r.name)) return;
      seenGroups.add(r.name);
      const group = Array.from(document.querySelectorAll(`input[type="radio"][name="${CSS.escape(r.name)}"]`));
      if (group.some((item) => item.checked)) return;

      const wrapperText = (r.closest("fieldset, [data-automation-id], .field, li")?.innerText || "").toLowerCase();
      let want = null;
      if (wrapperText.includes("previous") || wrapperText.includes("worked for") || wrapperText.includes("former employee") || wrapperText.includes("sponsor")) {
        want = group.find((item) => /^no$/i.test((item.closest("label")?.innerText || item.value || "").trim()));
      } else if (wrapperText.includes("authoriz") || wrapperText.includes("eligible") || wrapperText.includes("relocat") || wrapperText.includes("shift")) {
        want = group.find((item) => /^yes$/i.test((item.closest("label")?.innerText || item.value || "").trim()));
      }
      if (want && isVisible(want)) {
        want.click();
        changed++;
      }
    });
    return changed;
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

  function hasValidationError() {
    const err = document.querySelector(
      '[data-automation-id="errorBanner"], [data-automation-id="errorMessage"], [role="alert"].error'
    );
    return Boolean(err && isVisible(err) && (err.innerText || "").trim().length > 0);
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
        if (txt.includes("submit") || sel === "#submit_app" || sel === '[data-automation-id="submit"]') {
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

  function clickOnceForStep(actionKey, fn) {
    const stepKey = `${location.href}::${actionKey}`;
    if (clickedActions.has(stepKey)) return false;
    clickedActions.add(stepKey);
    lastActionAt = Date.now();
    fn();
    return true;
  }

  function tryAutoClickApplyOrNext(filledCount, attachedCount) {
    const now = Date.now();
    if (now - lastActionAt < 2000) return null;

    if (hasValidationError()) {
      return "Paused: Fix required field / dropdown";
    }

    // 1. Workday Apply Modal -> click "Autofill with Resume" FIRST
    const autofillBtn = document.querySelector('[data-automation-id="autofillWithResume"], a[href*="/apply/autofillWithResume"]') ||
      Array.from(document.querySelectorAll("a, button")).find((el) => isVisible(el) && /^autofill with resume$/i.test((el.innerText || "").trim()));
    if (autofillBtn && isVisible(autofillBtn)) {
      if (clickOnceForStep("wd_autofill", () => autofillBtn.click())) return "Selected Autofill with Resume";
    }

    // 2. Job Description page -> click "Apply"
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
        if (clickOnceForStep("apply_btn", () => btn.click())) return "Clicked Apply";
        break;
      }
    }
    const genericApplyBtn = Array.from(document.querySelectorAll("a, button")).find((el) => {
      if (!isVisible(el) || el.closest("#freeuply-ext-pill")) return false;
      const t = (el.innerText || "").trim().toLowerCase();
      return t === "apply" || t === "apply now" || t === "apply for this job";
    });
    if (genericApplyBtn) {
      if (clickOnceForStep("apply_generic", () => genericApplyBtn.click())) return "Clicked Apply";
    }

    // 3. Stop if CAPTCHA or Login/Password gate is present
    const gate = hasBlockingGate();
    if (gate) return gate;

    // 4. Advance multi-step wizard ("Save and Continue" / "Next") once per step
    if (autoStepEnabled && (filledCount > 0 || attachedCount > 0)) {
      const nextBtn = document.querySelector(
        '[data-automation-id="bottom-navigation-next-button"], button[data-automation-id="pageFooterNextButton"]'
      );
      if (nextBtn && isVisible(nextBtn) && !nextBtn.disabled) {
        const txt = (nextBtn.innerText || "").toLowerCase();
        if (!txt.includes("submit")) {
          const stepTitle = document.querySelector("h2, h1")?.innerText?.trim() || "step";
          if (clickOnceForStep(`next_${stepTitle}`, () => setTimeout(() => nextBtn.click(), 600))) {
            return "Advancing to next step...";
          }
          return null;
        }
      }
    }

    // 5. Approval-first before final Submit
    if (filledCount > 0 || attachedCount > 0) {
      if (hasUnfilledRequiredFields()) {
        return "Additional Info Required";
      }
      const submitBtn = findSubmitButton();
      if (submitBtn) {
        if (!autoSubmitEnabled) {
          return "Awaiting Approval (Review & Submit)";
        }
        if (clickOnceForStep("submit_app", () => setTimeout(() => submitBtn.click(), 900))) {
          return "Submitting application...";
        }
      }
    }
    return null;
  }

  async function runAutoFill(profile, resumeObj, allowStepAdvance = false) {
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
      if (!isVisible(el) || isHoneypot(el) || el.closest("#freeuply-ext-pill")) return;
      const type = (el.type || "").toLowerCase();
      if (["hidden", "submit", "button", "file", "checkbox", "radio", "password"].includes(type)) return;

      const label = getFieldLabel(el);

      if (/\b(first[\s_-]*name|legalname\.firstname)\b/.test(label)) {
        if (setNativeValue(el, firstName)) filled++;
      } else if (/\b(last[\s_-]*name|surname|family[\s_-]*name|legalname\.lastname)\b/.test(label)) {
        if (setNativeValue(el, lastName)) filled++;
      } else if (/\b(full[\s_-]*name|your name|candidate name|cname)\b/.test(label) || (label.includes("name") && !label.includes("company") && !label.includes("first") && !label.includes("last") && !label.includes("school") && !label.includes("university"))) {
        if (setNativeValue(el, fullName)) filled++;
      } else if (type === "email" || label.includes("email")) {
        if (setNativeValue(el, profile.email)) filled++;
      } else if (type === "tel" || label.includes("phone") || label.includes("mobile")) {
        if (setNativeValue(el, shortPhone || cleanPhone)) filled++;
      } else if (label.includes("postal") || label.includes("zip") || label.includes("pin code") || label.includes("pincode")) {
        if (setNativeValue(el, profile.postalCode || "")) filled++;
      } else if (label.includes("country")) {
        if (setNativeValue(el, profile.country || "India")) filled++;
      } else if (label.includes("state") || label.includes("province")) {
        if (setNativeValue(el, profile.state || "")) filled++;
      } else if (label.includes("city") || label.includes("location") || label.includes("address")) {
        if (setNativeValue(el, profile.location || "")) filled++;
      } else if (label.includes("job title") || label.includes("current title") || label.includes("role title")) {
        if (setNativeValue(el, profile.currentTitle || "")) filled++;
      } else if (label.includes("company") || label.includes("employer")) {
        if (setNativeValue(el, profile.currentCompany || "")) filled++;
      } else if (label.includes("school") || label.includes("university") || label.includes("college") || label.includes("institution")) {
        if (setNativeValue(el, profile.university || "")) filled++;
      } else if (label.includes("degree") || label.includes("qualification")) {
        if (setNativeValue(el, profile.degree || "")) filled++;
      } else if (label.includes("field of study") || label.includes("major") || label.includes("specialization")) {
        if (setNativeValue(el, profile.fieldOfStudy || "")) filled++;
      } else if (label.includes("graduation") && label.includes("year")) {
        if (setNativeValue(el, profile.gradYear || "")) filled++;
      } else if (label.includes("linkedin")) {
        if (setNativeValue(el, profile.linkedin)) filled++;
      } else if (label.includes("github") || label.includes("portfolio") || label.includes("website")) {
        if (setNativeValue(el, profile.github)) filled++;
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
      } else if (el.tagName === "TEXTAREA" && (label.includes("cover") || label.includes("ccoverletter") || label.includes("summary") || label.includes("csummary"))) {
        if (setNativeValue(el, profile.coverNote || "")) filled++;
      }
    });

    filled += fillSelectElements(profile);
    filled += fillRadioGroups();
    filled += await fillWorkdayListboxes(profile);
    filled += await draftOpenEndedTextareas(profile);

    document.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
      if (!isVisible(cb) || cb.checked || cb.closest("#freeuply-ext-pill")) return;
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
    if (statusText === lastStatusText && document.getElementById("freeuply-ext-pill")) return;
    lastStatusText = statusText;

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
        "flex-direction:column",
        "gap:8px",
        "max-width:340px",
        "border:1px solid rgba(255,255,255,0.14)"
      ].join(";");
      badge.innerHTML = `
        <div style="display:flex;align-items:center;gap:8px;justify-content:space-between;">
          <span id="freeuply-ext-status"></span>
          <div style="display:flex;align-items:center;gap:6px;">
            <button id="freeuply-smart-toggle" type="button" style="background:#312e81;color:#e0e7ff;border:1px solid #6366f1;border-radius:8px;padding:4px 8px;font-size:11px;font-weight:700;cursor:pointer;">
              ✨ Smart AI
            </button>
            <button id="freeuply-ext-btn" type="button" style="background:#fff;color:#0f172a;border:none;border-radius:8px;padding:4px 10px;font-size:11px;font-weight:700;cursor:pointer;">
              Auto-Fill
            </button>
          </div>
        </div>
        <div id="freeuply-smart-panel" style="display:none;flex-direction:column;gap:6px;padding-top:6px;border-top:1px solid rgba(255,255,255,0.12);font-weight:400;">
          <div id="freeuply-smart-engine" style="font-size:10px;color:#a5b4fc;">Engine: Auto (Gemini / ChatGPT / Resume)</div>
          <input id="freeuply-smart-hint" type="text" placeholder="Smart hint (e.g. highlight API & SLA metrics)..." style="width:100%;box-sizing:border-box;background:#1e293b;color:#fff;border:1px solid #475569;border-radius:7px;padding:5px 8px;font-size:11px;">
          <div style="display:flex;gap:6px;">
            <button id="freeuply-smart-redraft" type="button" style="flex:1;background:#4f46e5;color:#fff;border:none;border-radius:7px;padding:5px 8px;font-size:11px;font-weight:700;cursor:pointer;">
              Re-Draft Questions
            </button>
            <button id="freeuply-web-gemini" type="button" style="background:#1e293b;color:#cbd5e1;border:1px solid #475569;border-radius:7px;padding:5px 7px;font-size:10px;cursor:pointer;" title="Copy grounded prompt and open Gemini Web">
              Gemini ↗
            </button>
            <button id="freeuply-web-chatgpt" type="button" style="background:#1e293b;color:#cbd5e1;border:1px solid #475569;border-radius:7px;padding:5px 7px;font-size:10px;cursor:pointer;" title="Copy grounded prompt and open ChatGPT Web">
              GPT ↗
            </button>
          </div>
        </div>
      `;
      document.body.appendChild(badge);
      badge.querySelector("#freeuply-smart-toggle").onclick = () => {
        const panel = badge.querySelector("#freeuply-smart-panel");
        const eng = badge.querySelector("#freeuply-smart-engine");
        const isOpen = panel.style.display === "flex";
        panel.style.display = isOpen ? "none" : "flex";
        if (eng) {
          const engName = lastDraftMeta.engine === "gemini" ? "Google Gemini" : (lastDraftMeta.engine === "chatgpt" ? "OpenAI ChatGPT" : "Semantic Resume");
          const qCount = collectVisibleQuestions(true).length;
          eng.innerText = `Engine: ${engName} · ${qCount} question(s) detected`;
        }
      };
      badge.querySelector("#freeuply-smart-redraft").onclick = async () => {
        if (!cachedData || !cachedData.freeuplyProfile) {
          showFloatingBadge("FreeUply: Sync profile in extension first");
          return;
        }
        const hint = badge.querySelector("#freeuply-smart-hint")?.value?.trim() || "";
        const updated = await draftOpenEndedTextareas(cachedData.freeuplyProfile, { force: true, extraInstruction: hint });
        const engEl = badge.querySelector("#freeuply-smart-engine");
        const engName = lastDraftMeta.engine === "gemini" ? "Google Gemini" : (lastDraftMeta.engine === "chatgpt" ? "OpenAI ChatGPT" : "Semantic Resume");
        if (engEl) engEl.innerText = `Updated ${updated} answer(s) via ${engName}`;
        showFloatingBadge(`FreeUply: Re-drafted ${updated} (${engName})`);
      };
      const openWebHelper = async (targetUrl, name) => {
        const qs = collectVisibleQuestions(true).map((q) => `- ${q.label}`).join("\n");
        const hint = badge.querySelector("#freeuply-smart-hint")?.value?.trim() || "";
        const companyName = (document.querySelector('meta[property="og:site_name"]')?.content || document.title.split(/[|\-–]/)[0] || location.hostname).trim();
        const roleTitle = (document.querySelector("h1, h2")?.innerText || document.title || "Target Role").trim();
        const prompt = lastDraftMeta.smartPrompt || `Help me answer these application questions naturally in first person for ${roleTitle} at ${companyName}:\n${qs}\n\nSummary: ${(cachedData?.freeuplyProfile?.coverNote) || ""}` + (hint ? `\nFocus: ${hint}` : "");
        try { await navigator.clipboard.writeText(prompt); } catch (_) {}
        const engEl = badge.querySelector("#freeuply-smart-engine");
        if (engEl) engEl.innerText = `Prompt copied — paste into ${name}, then paste answers in form`;
        window.open(targetUrl, "_blank", "noopener,noreferrer");
      };
      badge.querySelector("#freeuply-web-gemini").onclick = () => openWebHelper("https://gemini.google.com/app", "Gemini");
      badge.querySelector("#freeuply-web-chatgpt").onclick = () => openWebHelper("https://chatgpt.com/", "ChatGPT");
      badge.querySelector("#freeuply-ext-btn").onclick = async () => {
        if (!cachedData || !cachedData.freeuplyProfile) {
          chrome.runtime.sendMessage({ type: "FREEUPLY_PULL_LOCAL_PROFILE" }, async (resp) => {
            if (resp && resp.ok) {
              cachedData = { ...(cachedData || {}), freeuplyProfile: resp.profile };
              const res = await runAutoFill(cachedData.freeuplyProfile, cachedData.freeuplyResume, true);
              showFloatingBadge(`FreeUply: Filled ${res.filled}` + (res.action ? ` · ${res.action}` : ""));
            } else {
              showFloatingBadge("Click FreeUply extension icon to set profile");
            }
          });
          return;
        }
        const res = await runAutoFill(cachedData.freeuplyProfile, cachedData.freeuplyResume, true);
        const parts = [`FreeUply: Filled ${res.filled}`];
        if (res.attached) parts.push(`Attached ${cachedData.freeuplyResume?.name || "resume"}`);
        if (res.action) parts.push(res.action);
        showFloatingBadge(parts.join(" · "));
      };
    }

    const statusEl = badge.querySelector("#freeuply-ext-status");
    if (statusEl && statusEl.innerText !== statusText) {
      statusEl.innerText = statusText;
    }
  }

  function scheduleFill(delay = 900) {
    if (isRunning || !autoFillEnabled || !cachedData || !cachedData.freeuplyProfile) return;
    const sinceAction = Date.now() - lastActionAt;
    const effectiveDelay = sinceAction < 2100 ? Math.max(delay, 2150 - sinceAction) : delay;
    clearTimeout(fillTimer);
    fillTimer = setTimeout(async () => {
      if (isRunning) return;
      isRunning = true;
      let nextDelay = 0;
      try {
        const res = await runAutoFill(cachedData.freeuplyProfile, cachedData.freeuplyResume, true);
        const parts = [];
        if (res.filled > 0) parts.push(`Filled ${res.filled}`);
        if (res.attached > 0) parts.push("Attached resume");
        if (res.action) {
          parts.push(res.action);
          if (res.action === "Clicked Apply" || res.action === "Selected Autofill with Resume" || res.action === "Advancing to next step...") {
            nextDelay = 2200;
          }
        }
        showFloatingBadge(parts.length > 0 ? `FreeUply: ${parts.join(" · ")}` : "FreeUply Ready");
      } finally {
        isRunning = false;
        if (nextDelay > 0) scheduleFill(nextDelay);
      }
    }, effectiveDelay);
  }

  chrome.storage.local.get(
    ["freeuplyProfile", "freeuplyResume", "freeuplyAutoEnabled", "freeuplyAutoSubmit"],
    (data) => {
      cachedData = data;
      autoFillEnabled = data.freeuplyAutoEnabled !== false;
      autoSubmitEnabled = data.freeuplyAutoSubmit === true;
      if (data.freeuplyProfile) {
        scheduleFill();
      } else {
        chrome.runtime.sendMessage({ type: "FREEUPLY_PULL_LOCAL_PROFILE" }, (resp) => {
          if (resp && resp.ok && resp.profile) {
            cachedData = { ...(cachedData || {}), freeuplyProfile: resp.profile };
            scheduleFill();
          } else {
            showFloatingBadge("FreeUply: Click extension icon to sync profile");
          }
        });
      }
    }
  );

  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "local") return;
    cachedData = cachedData || {};
    if (changes.freeuplyProfile) cachedData.freeuplyProfile = changes.freeuplyProfile.newValue;
    if (changes.freeuplyResume) cachedData.freeuplyResume = changes.freeuplyResume.newValue;
    if (changes.freeuplyAutoEnabled) autoFillEnabled = changes.freeuplyAutoEnabled.newValue !== false;
    if (changes.freeuplyAutoSubmit) autoSubmitEnabled = changes.freeuplyAutoSubmit.newValue === true;
    if (cachedData.freeuplyProfile) scheduleFill(300);
  });

  const observer = new MutationObserver((mutations) => {
    const onlyOwnPill = mutations.every((m) => {
      const tgt = m.target && m.target.nodeType === 1 ? m.target : m.target?.parentElement;
      return tgt && tgt.closest("#freeuply-ext-pill");
    });
    if (onlyOwnPill) return;
    scheduleFill();
  });
  observer.observe(document.documentElement, { childList: true, subtree: true });

  function extractVisiblePageJobs() {
    const host = (window.location.hostname || "").toLowerCase();
    const out = [];
    const seen = new Set();

    function pushJob(title, company, location, rawUrl, portal) {
      const cleanTitle = String(title || "").replace(/\s+/g, " ").trim();
      const cleanUrl = String(rawUrl || "").split("#")[0].trim();
      if (!cleanTitle || !cleanUrl || !/^https?:\/\//i.test(cleanUrl)) return;
      if (seen.has(cleanUrl)) return;
      seen.add(cleanUrl);
      out.push({
        id: `import_ext_${Math.abs(cleanUrl.split("").reduce((a, c) => ((a << 5) - a + c.charCodeAt(0)) | 0, 0))}`,
        title: cleanTitle.slice(0, 140),
        company: String(company || portal).replace(/\s+/g, " ").trim().slice(0, 100) || portal,
        location: String(location || "See posting").replace(/\s+/g, " ").trim().slice(0, 100),
        source: portal,
        source_platform: `${portal} (Browser Capture)`,
        portal_type: portal,
        direct_apply_url: cleanUrl,
        application_url: cleanUrl,
        original_job_url: cleanUrl,
        hours_ago: 0,
        date_posted: "Captured today",
        applicants: null,
        employment_type: "Full-time",
        work_mode: /remote/i.test(`${cleanTitle} ${location}`) ? "Remote" : "Full-time",
        verified_status: `Captured from ${portal}`
      });
    }

    if (host.includes("linkedin.")) {
      const cards = document.querySelectorAll(".job-card-container, .jobs-search-results__list-item, li[data-occludable-job-id], .base-card");
      cards.forEach((card) => {
        const linkEl = card.querySelector('a[href*="/jobs/view/"], a.job-card-container__link, a.base-card__full-link');
        let href = linkEl ? linkEl.href : "";
        const jid = card.getAttribute("data-job-id") || card.getAttribute("data-occludable-job-id") || "";
        if (!href && /^\d+$/.test(jid)) href = `https://www.linkedin.com/jobs/view/${jid}/`;
        const m = href.match(/\/jobs\/view\/(\d+)/);
        if (m) href = `https://www.linkedin.com/jobs/view/${m[1]}/`;
        const titleEl = card.querySelector(".job-card-list__title, .base-search-card__title, strong, h3") || linkEl;
        const compEl = card.querySelector(".job-card-container__primary-description, .artdeco-entity-lockup__subtitle, .base-search-card__subtitle, h4");
        const locEl = card.querySelector(".job-card-container__metadata-wrapper li, .job-search-card__location");
        pushJob(titleEl?.innerText, compEl?.innerText, locEl?.innerText, href, "LinkedIn");
      });
      if (out.length === 0) {
        document.querySelectorAll('a[href*="/jobs/view/"]').forEach((a) => {
          const m = (a.href || "").match(/\/jobs\/view\/(\d+)/);
          if (m) pushJob(a.innerText || `LinkedIn Job ${m[1]}`, "LinkedIn", "See posting", `https://www.linkedin.com/jobs/view/${m[1]}/`, "LinkedIn");
        });
      }
    } else if (host.includes("naukri.")) {
      document.querySelectorAll(".srp-jobtuple-wrapper, .jobTuple, article[data-job-id]").forEach((card) => {
        const a = card.querySelector('a.title, a[href*="job-listings"]');
        const comp = card.querySelector(".comp-name, a.subTitle");
        const loc = card.querySelector(".locWdth, .loc-wrap");
        pushJob(a?.innerText, comp?.innerText, loc?.innerText, a?.href, "Naukri");
      });
    } else if (host.includes("indeed.")) {
      document.querySelectorAll(".job_seen_beacon, td.resultContent, [data-jk]").forEach((card) => {
        const a = card.querySelector('a.jcs-JobTitle, a[href*="/viewjob"], a[href*="/rc/clk"], a[data-jk]');
        const jk = card.getAttribute("data-jk") || a?.getAttribute("data-jk") || "";
        let href = a?.href || "";
        if (jk && !href.includes("/viewjob")) href = `${window.location.origin}/viewjob?jk=${encodeURIComponent(jk)}`;
        const comp = card.querySelector('[data-testid="company-name"], .companyName');
        const loc = card.querySelector('[data-testid="text-location"], .companyLocation');
        pushJob(a?.innerText, comp?.innerText, loc?.innerText, href, "Indeed");
      });
    } else if (host.includes("simplyhired.")) {
      document.querySelectorAll('[data-testid="searchSerpJob"], li a[href*="/job/"]').forEach((el) => {
        const card = el.closest('[data-testid="searchSerpJob"]') || el.parentElement;
        const a = card?.querySelector('a[href*="/job/"]') || el;
        const comp = card?.querySelector('[data-testid="companyName"], .jobposting-company');
        const loc = card?.querySelector('[data-testid="searchSerpJobLocation"], .jobposting-location');
        pushJob(a?.innerText, comp?.innerText, loc?.innerText, a?.href, "SimplyHired");
      });
    } else if (host.includes("dice.")) {
      document.querySelectorAll('a[href*="/job-detail/"], [data-cy="card-title-link"]').forEach((a) => {
        const card = a.closest("dhi-search-card, .card, div");
        const comp = card?.querySelector('[data-cy="search-result-company-name"], a[href*="/company-profile/"]');
        const loc = card?.querySelector('[data-cy="search-result-location"]');
        pushJob(a?.innerText, comp?.innerText, loc?.innerText, a?.href, "Dice");
      });
    }

    return out.slice(0, 50);
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg && msg.type === "FREEUPLY_MANUAL_FILL") {
      chrome.storage.local.get(["freeuplyProfile", "freeuplyResume", "freeuplyAutoSubmit"], async (data) => {
        cachedData = data;
        autoSubmitEnabled = data.freeuplyAutoSubmit === true;
        const res = await runAutoFill(data.freeuplyProfile, data.freeuplyResume, true);
        const parts = [`Filled ${res.filled}`];
        if (res.attached) parts.push("Attached resume");
        if (res.action) parts.push(res.action);
        showFloatingBadge(`FreeUply: ${parts.join(" · ")}`);
        sendResponse(res);
      });
      return true;
    }
    if (msg && msg.type === "FREEUPLY_GRAB_PAGE_JOBS") {
      const jobs = extractVisiblePageJobs();
      showFloatingBadge(`FreeUply: Captured ${jobs.length} job(s) from page`);
      sendResponse({ ok: true, jobs });
      return true;
    }
  });
})();
