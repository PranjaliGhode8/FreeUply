// Background Service Worker: pulls saved profile from local FreeUply server if storage is empty
function normalizeProfile(raw) {
  if (!raw || !raw.name) return null;
  return {
    name: raw.name || "",
    email: raw.email || "",
    phone: raw.phone || "",
    location: raw.location || "",
    country: raw.country || "India",
    state: raw.state || "",
    postalCode: raw.postal_code || raw.postalCode || "",
    currentTitle: raw.current_title || raw.currentTitle || "",
    currentCompany: raw.current_company || raw.currentCompany || "",
    degree: raw.degree || "",
    fieldOfStudy: raw.field_of_study || raw.fieldOfStudy || "",
    university: raw.university || "",
    gradYear: raw.grad_year || raw.gradYear || "",
    coverNote: raw.default_cover_note || raw.coverNote || "",
    noticePeriod: raw.notice_period || raw.noticePeriod || "15 Days",
    currentCtc: raw.current_ctc || raw.currentCtc || "",
    expectedCtc: raw.expected_ctc || raw.expectedCtc || "",
    experience: raw.experience || "",
    linkedin: raw.linkedin_url || raw.linkedin || "",
    github: raw.github_url || raw.github || "",
    aiProvider: raw.ai_provider || raw.aiProvider || "auto",
    geminiApiKey: raw.gemini_api_key || raw.geminiApiKey || "",
    openaiApiKey: raw.openai_api_key || raw.openaiApiKey || "",
    resumeText: raw.resume_text || raw.resumeText || ""
  };
}

async function pullFromLocalServer() {
  for (const base of ["http://127.0.0.1:5050", "http://localhost:5050"]) {
    try {
      const res = await fetch(`${base}/api/profile`);
      if (!res.ok) continue;
      const raw = await res.json();
      const profile = normalizeProfile(raw);
      if (profile) {
        await chrome.storage.local.set({
          freeuplyProfile: profile,
          freeuplySyncedAt: new Date().toISOString()
        });
        return profile;
      }
    } catch (_) {}
  }
  return null;
}

chrome.runtime.onInstalled.addListener(() => {
  pullFromLocalServer();
});

chrome.runtime.onStartup.addListener(() => {
  pullFromLocalServer();
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg && msg.type === "FREEUPLY_PULL_LOCAL_PROFILE") {
    pullFromLocalServer().then((profile) => {
      sendResponse({ ok: Boolean(profile), profile });
    });
    return true;
  }
  if (msg && msg.type === "FREEUPLY_DRAFT_ANSWERS") {
    (async () => {
      for (const base of ["http://127.0.0.1:5050", "http://localhost:5050"]) {
        try {
          const res = await fetch(`${base}/api/agent/draft-answers`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(msg.payload || {})
          });
          if (!res.ok) continue;
          const data = await res.json();
          sendResponse({
            ok: true,
            answers: data.answers || {},
            engine: data.engine || "local_grounded",
            smart_prompt: data.smart_prompt || ""
          });
          return;
        } catch (_) {}
      }
      // Direct browser AI fallback (works seamlessly on static https://freeuply.in without local server)
      try {
        const stored = await chrome.storage.local.get(["freeuplyProfile"]);
        const prof = stored.freeuplyProfile || {};
        const reqPayload = msg.payload || {};
        const pref = (reqPayload.preferred_engine || prof.aiProvider || "auto").toLowerCase();
        const gemKey = (prof.geminiApiKey || "").trim();
        const oaiKey = (prof.openaiApiKey || "").trim();
        const sysPrompt =
          "You are assisting a job applicant with natural, honest first-person answers (3-4 crisp sentences) using ONLY facts in the candidate profile/resume. Return strict JSON.";
        const userCtx = JSON.stringify({
          company: reqPayload.company || "",
          role: reqPayload.role || "",
          job_summary: (reqPayload.jd_snippet || "").slice(0, 1200),
          extra_instruction: reqPayload.extra_instruction || "",
          candidate: {
            name: prof.name || "",
            experience: prof.experience || "",
            current_title: prof.currentTitle || "",
            current_company: prof.currentCompany || "",
            cover_note: prof.coverNote || "",
            resume: (prof.resumeText || "").slice(0, 3000)
          },
          questions: reqPayload.questions || []
        });

        const order = pref === "chatgpt" ? ["chatgpt", "gemini"] : (pref === "local" ? [] : ["gemini", "chatgpt"]);
        for (const eng of order) {
          if (eng === "gemini" && gemKey) {
            try {
              const gRes = await fetch("https://generativelanguage.googleapis.com/v1beta/interactions", {
                method: "POST",
                headers: { "Content-Type": "application/json", "x-goog-api-key": gemKey, "Api-Revision": "2026-05-20" },
                body: JSON.stringify({
                  model: "gemini-4-hydrogen",
                  system_instruction: sysPrompt,
                  input: userCtx,
                  response_format: {
                    type: "text",
                    mime_type: "application/json",
                    schema: {
                      type: "object",
                      properties: { answers: { type: "array", items: { type: "object", properties: { key: { type: "string" }, answer: { type: "string" } }, required: ["key", "answer"] } } },
                      required: ["answers"]
                    }
                  }
                })
              });
              if (gRes.ok) {
                const gd = await gRes.json();
                const parsed = JSON.parse(gd.output_text || "{}");
                const map = {};
                (parsed.answers || []).forEach((it) => { if (it && it.key) map[it.key] = it.answer || ""; });
                if (Object.keys(map).length > 0) {
                  sendResponse({ ok: true, answers: map, engine: "gemini" });
                  return;
                }
              }
            } catch (_) {}
          }
          if (eng === "chatgpt" && oaiKey) {
            try {
              const oRes = await fetch("https://api.openai.com/v1/chat/completions", {
                method: "POST",
                headers: { "Content-Type": "application/json", "Authorization": `Bearer ${oaiKey}` },
                body: JSON.stringify({
                  model: "gpt-4o-mini",
                  temperature: 0.35,
                  response_format: { type: "json_object" },
                  messages: [{ role: "system", content: sysPrompt }, { role: "user", content: userCtx }]
                })
              });
              if (oRes.ok) {
                const od = await oRes.json();
                const map = JSON.parse(od.choices?.[0]?.message?.content || "{}");
                if (Object.keys(map).length > 0) {
                  sendResponse({ ok: true, answers: map, engine: "chatgpt" });
                  return;
                }
              }
            } catch (_) {}
          }
        }
      } catch (_) {}

      sendResponse({ ok: false, answers: {} });
    })();
    return true;
  }
});
