const portInput = document.getElementById("port");
const tokenInput = document.getElementById("token");
const urlInput = document.getElementById("url");
const statusEl = document.getElementById("status");
const streamsEl = document.getElementById("streams");
const autoInterceptInput = document.getElementById("autoIntercept");

function formatSize(bytes) {
  if (!bytes || bytes <= 0) return "";
  if (bytes >= 1024 * 1024) return ` • ${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  if (bytes >= 1024) return ` • ${Math.round(bytes / 1024)} KB`;
  return "";
}

function sendUrl(url, referer, btn) {
  if (!url) {
    statusEl.textContent = "Enter a valid HTTP/HTTPS URL.";
    statusEl.style.color = "#ef4444";
    return;
  }
  statusEl.textContent = "Sending…";
  if (btn) btn.textContent = "…";
  chrome.runtime.sendMessage({ type: "ADD_URL", url, referer: referer || "" }, (resp) => {
    if (resp?.ok) {
      statusEl.textContent = "Added to Medhat DM!";
      statusEl.style.color = "#10b981";
      if (btn) btn.textContent = "✓";
      urlInput.value = "";
    } else {
      statusEl.textContent = resp?.error || "Failed to send URL.";
      statusEl.style.color = "#ef4444";
      if (btn) btn.textContent = "DL";
    }
  });
}

chrome.storage.local.get(
  ["port", "token", "autoIntercept"],
  ({ port = 17890, token = "", autoIntercept = true }) => {
    portInput.value = port;
    tokenInput.value = token;
    autoInterceptInput.checked = Boolean(autoIntercept);
  }
);

autoInterceptInput.addEventListener("change", async () => {
  await chrome.storage.local.set({ autoIntercept: autoInterceptInput.checked });
  statusEl.textContent = autoInterceptInput.checked
    ? "Auto-intercept ON: clicks go straight to Medhat DM."
    : "Auto-intercept OFF: browser downloads normally.";
  statusEl.style.color = autoInterceptInput.checked ? "#10b981" : "#f59e0b";
});

chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
  const tab = tabs?.[0];
  if (!tab || tab.id < 0) {
    streamsEl.innerHTML = '<div class="empty">No active tab.</div>';
    return;
  }
  urlInput.placeholder = tab.url || "https://example.com/file.zip";
  chrome.runtime.sendMessage({ type: "GET_TAB_STREAMS", tabId: tab.id }, (resp) => {
    const streams = resp?.streams || [];
    if (streams.length === 0) {
      streamsEl.innerHTML =
        '<div class="empty">Play a video on this page to detect streams, or click Send below to try the page URL.</div>';
      return;
    }
    streamsEl.innerHTML = "";
    for (const s of streams) {
      const row = document.createElement("div");
      row.className = "stream-item";
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = s.type;
      const meta = document.createElement("span");
      meta.className = "stream-meta";
      let name = s.url.split("/").pop().split("?")[0] || s.url;
      if (name.length > 26) name = name.slice(0, 23) + "…";
      meta.textContent = name + formatSize(s.size);
      meta.title = s.url;
      const btn = document.createElement("button");
      btn.className = "stream-dl";
      btn.textContent = "DL";
      btn.addEventListener("click", () => sendUrl(s.url, tab.url || "", btn));
      row.appendChild(badge);
      row.appendChild(meta);
      row.appendChild(btn);
      streamsEl.appendChild(row);
    }
  });
});

document.getElementById("save").addEventListener("click", async () => {
  const port = parseInt(portInput.value, 10) || 17890;
  const token = tokenInput.value.trim();
  await chrome.storage.local.set({ port, token });
  statusEl.textContent = "Checking connection…";
  try {
    const resp = await fetch(`http://127.0.0.1:${port}/api/health`);
    const data = await resp.json();
    statusEl.textContent = data.ok ? `Connected: ${data.app} v${data.version}` : "Unexpected response.";
    statusEl.style.color = data.ok ? "#10b981" : "#f59e0b";
  } catch {
    statusEl.textContent = "Saved. Open Medhat DM desktop app to connect.";
    statusEl.style.color = "#f59e0b";
  }
});

document.getElementById("send").addEventListener("click", () => {
  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
    const tab = tabs?.[0];
    const url = urlInput.value.trim() || tab?.url || "";
    sendUrl(url, tab?.url || "");
  });
});
