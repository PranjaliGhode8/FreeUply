chrome.storage.local.get(
  ["freeuplyProfile", "freeuplyResume", "freeuplySyncedAt", "freeuplyAutoEnabled", "freeuplyAutoSubmit"],
  (data) => {
    const syncState = document.getElementById("sync-state");
    const candInfo = document.getElementById("cand-info");
    const resumeInfo = document.getElementById("resume-info");
    const autoToggle = document.getElementById("auto-toggle");
    const autoSubmitToggle = document.getElementById("autosubmit-toggle");

    autoToggle.checked = data.freeuplyAutoEnabled !== false;
    if (autoSubmitToggle) autoSubmitToggle.checked = data.freeuplyAutoSubmit !== false;

    if (data.freeuplyProfile) {
      syncState.innerText = "Synced with FreeUply";
      candInfo.innerText = `${data.freeuplyProfile.name || "Candidate"} (${data.freeuplyProfile.email || "No email"})`;
    } else {
      syncState.innerText = "No profile synced yet. Open FreeUply and upload your resume or save your Profile.";
    }

    if (data.freeuplyResume && data.freeuplyResume.name) {
      resumeInfo.innerText = `Resume: ${data.freeuplyResume.name}`;
    } else {
      resumeInfo.innerText = "Resume: Not attached yet";
    }
  }
);

document.getElementById("auto-toggle").addEventListener("change", (e) => {
  chrome.storage.local.set({ freeuplyAutoEnabled: e.target.checked });
});

const autoSubmitEl = document.getElementById("autosubmit-toggle");
if (autoSubmitEl) {
  autoSubmitEl.addEventListener("change", (e) => {
    chrome.storage.local.set({ freeuplyAutoSubmit: e.target.checked });
  });
}

document.getElementById("fill-now").addEventListener("click", () => {
  const statusEl = document.getElementById("status");
  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
    if (!tabs[0]) return;
    chrome.tabs.sendMessage(tabs[0].id, { type: "FREEUPLY_MANUAL_FILL" }, (resp) => {
      if (chrome.runtime.lastError || !resp) {
        statusEl.innerText = "Open a supported job application page (Workday, Greenhouse, Lever, Ashby, LinkedIn, Naukri, Indeed) and try again.";
        return;
      }
      statusEl.innerText = `Filled ${resp.filled} field(s)` + (resp.attached ? ` & attached resume` : "");
    });
  });
});
