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
