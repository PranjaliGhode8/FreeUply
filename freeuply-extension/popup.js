function renderPopupData(data) {
  const syncState = document.getElementById("sync-state");
  const resumeInfo = document.getElementById("resume-info");
  const autoToggle = document.getElementById("auto-toggle");
  const autoSubmitToggle = document.getElementById("autosubmit-toggle");

  autoToggle.checked = data.freeuplyAutoEnabled !== false;
  autoSubmitToggle.checked = data.freeuplyAutoSubmit === true;

  if (data.freeuplyProfile) {
    syncState.innerText = "Synced and ready";
    document.getElementById("p-name").value = data.freeuplyProfile.name || "";
    document.getElementById("p-email").value = data.freeuplyProfile.email || "";
    document.getElementById("p-phone").value = data.freeuplyProfile.phone || "";
    if (document.getElementById("p-ai-provider")) {
      document.getElementById("p-ai-provider").value = data.freeuplyProfile.aiProvider || "auto";
    }
  } else {
    syncState.innerText = "Enter details below or pull from FreeUply";
  }

  if (data.freeuplyResume && data.freeuplyResume.name) {
    resumeInfo.innerText = `Resume: ${data.freeuplyResume.name}`;
  } else {
    resumeInfo.innerText = "Resume: Not attached yet";
  }
}

chrome.storage.local.get(
  ["freeuplyProfile", "freeuplyResume", "freeuplyAutoEnabled", "freeuplyAutoSubmit"],
  (data) => {
    renderPopupData(data);
    if (!data.freeuplyProfile) {
      chrome.runtime.sendMessage({ type: "FREEUPLY_PULL_LOCAL_PROFILE" }, (resp) => {
        if (resp && resp.ok) {
          chrome.storage.local.get(
            ["freeuplyProfile", "freeuplyResume", "freeuplyAutoEnabled", "freeuplyAutoSubmit"],
            renderPopupData
          );
        }
      });
    }
  }
);

document.getElementById("p-resume").addEventListener("change", (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    const str = String(reader.result || "");
    const idx = str.indexOf(",");
    if (idx !== -1) {
      const resumeObj = {
        name: file.name,
        type: file.type || "application/pdf",
        base64: str.slice(idx + 1)
      };
      chrome.storage.local.set({ freeuplyResume: resumeObj }, () => {
        document.getElementById("resume-info").innerText = `Resume: ${file.name}`;
        document.getElementById("status").innerText = `Attached ${file.name}`;
      });
    }
  };
  reader.readAsDataURL(file);
});

document.getElementById("save-profile").addEventListener("click", () => {
  chrome.storage.local.get(["freeuplyProfile"], (data) => {
    const updated = {
      ...(data.freeuplyProfile || {}),
      name: document.getElementById("p-name").value.trim(),
      email: document.getElementById("p-email").value.trim(),
      phone: document.getElementById("p-phone").value.trim(),
      aiProvider: document.getElementById("p-ai-provider") ? document.getElementById("p-ai-provider").value : "auto"
    };
    chrome.storage.local.set({ freeuplyProfile: updated }, () => {
      document.getElementById("sync-state").innerText = "Synced and ready";
      document.getElementById("status").innerText = "Profile saved & synced to open tabs!";
    });
  });
});

document.getElementById("pull-local").addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "FREEUPLY_PULL_LOCAL_PROFILE" }, (resp) => {
    if (resp && resp.ok) {
      chrome.storage.local.get(
        ["freeuplyProfile", "freeuplyResume", "freeuplyAutoEnabled", "freeuplyAutoSubmit"],
        renderPopupData
      );
      document.getElementById("status").innerText = "Pulled profile from http://127.0.0.1:5050!";
    } else {
      document.getElementById("status").innerText = "Local server (5050) not reachable; enter details above.";
    }
  });
});

document.getElementById("auto-toggle").addEventListener("change", (e) => {
  chrome.storage.local.set({ freeuplyAutoEnabled: e.target.checked });
});

document.getElementById("autosubmit-toggle").addEventListener("change", (e) => {
  chrome.storage.local.set({ freeuplyAutoSubmit: e.target.checked });
});

document.getElementById("fill-now").addEventListener("click", () => {
  const statusEl = document.getElementById("status");
  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
    if (!tabs[0]) return;
    chrome.tabs.sendMessage(tabs[0].id, { type: "FREEUPLY_MANUAL_FILL" }, (resp) => {
      if (chrome.runtime.lastError || !resp) {
        statusEl.innerText = "Refresh the job tab once after reloading the extension, then try again.";
        return;
      }
      statusEl.innerText = `Filled ${resp.filled} field(s)` + (resp.attached ? " & attached resume" : "") + (resp.action ? ` · ${resp.action}` : "");
    });
  });
});

document.getElementById("capture-job").addEventListener("click", () => {
  const statusEl = document.getElementById("status");
  chrome.tabs.query({ active: true, currentWindow: true }, async (tabs) => {
    if (!tabs[0] || !tabs[0].url) return;
    let jobUrl = tabs[0].url;
    try {
      const u = new URL(jobUrl);
      if (u.hostname.toLowerCase().includes("linkedin.") && !u.pathname.toLowerCase().includes("/jobs/view/")) {
        const cid = u.searchParams.get("currentJobId");
        if (cid && /^\d+$/.test(cid)) {
          jobUrl = `https://www.linkedin.com/jobs/view/${cid}/`;
        }
      }
    } catch (_) {}

    statusEl.innerText = "Sending job to FreeUply...";
    for (const base of ["http://127.0.0.1:5050", "http://localhost:5050"]) {
      try {
        const res = await fetch(`${base}/api/job-from-url?url=${encodeURIComponent(jobUrl)}`);
        const data = await res.json();
        if (res.ok && data.ok && data.job) {
          statusEl.innerText = `Imported: ${data.job.title} (${data.job.source})`;
          return;
        }
      } catch (_) {}
    }
    chrome.tabs.create({ url: `https://freeuply.in/?import=${encodeURIComponent(jobUrl)}#results` });
  });
});

document.getElementById("grab-all-jobs").addEventListener("click", () => {
  const statusEl = document.getElementById("status");
  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
    if (!tabs[0]) return;
    statusEl.innerText = "Scanning visible jobs on page...";
    chrome.tabs.sendMessage(tabs[0].id, { type: "FREEUPLY_GRAB_PAGE_JOBS" }, (resp) => {
      if (chrome.runtime.lastError || !resp || !resp.ok) {
        statusEl.innerText = "Open a LinkedIn, Naukri, Indeed, SimplyHired, or Dice search page and refresh once.";
        return;
      }
      const grabbed = resp.jobs || [];
      if (grabbed.length === 0) {
        statusEl.innerText = "No job cards detected on this tab. Scroll the job list and try again.";
        return;
      }
      chrome.storage.local.get(["freeuplyCapturedJobs"], async (stored) => {
        const existing = Array.isArray(stored.freeuplyCapturedJobs) ? stored.freeuplyCapturedJobs : [];
        const byUrl = new Map();
        [...grabbed, ...existing].forEach((j) => {
          if (j && j.direct_apply_url && !byUrl.has(j.direct_apply_url)) {
            byUrl.set(j.direct_apply_url, j);
          }
        });
        const merged = Array.from(byUrl.values()).slice(0, 200);
        chrome.storage.local.set({ freeuplyCapturedJobs: merged }, async () => {
          for (const base of ["http://127.0.0.1:5050", "http://localhost:5050"]) {
            try {
              await fetch(`${base}/api/captured-jobs`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ jobs: grabbed })
              });
              break;
            } catch (_) {}
          }
          statusEl.innerText = `Captured ${grabbed.length} job(s) into FreeUply!`;
        });
      });
    });
  });
});
