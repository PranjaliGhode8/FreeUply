// Syncs candidate profile & uploaded resume from FreeUply web app to chrome.storage.local
window.addEventListener("message", (event) => {
  if (event.source !== window) return;
  if (!event.data || event.data.type !== "FREEUPLY_SYNC_DATA") return;

  const payload = event.data.payload || {};
  chrome.storage.local.set(
    {
      freeuplyProfile: payload.profile || null,
      freeuplyResume: payload.resume || null,
      freeuplyCloudToken: payload.cloudToken || null,
      freeuplyAccountEmail: payload.accountEmail || null,
      freeuplySyncedAt: new Date().toISOString()
    },
    () => {
      window.postMessage({ type: "FREEUPLY_SYNC_ACK", ok: true }, "*");
    }
  );
});

// Announce extension presence to FreeUply page
window.postMessage({ type: "FREEUPLY_EXTENSION_READY" }, "*");
