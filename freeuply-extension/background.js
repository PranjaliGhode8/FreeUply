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
    aiProvider: raw.ai_provider || raw.aiProvider || "auto"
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
      sendResponse({ ok: false, answers: {} });
    })();
    return true;
  }
});
