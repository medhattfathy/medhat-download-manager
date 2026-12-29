const DEFAULT_PORT = 17890;
const MAX_STREAMS_PER_TAB = 15;

// tabId -> array of { url, type, size, priority, ts }
const tabStreams = new Map();
const handledDownloadIds = new Set();

const STREAM_EXT_RE = /\.(m3u8|mpd|mp4|m4v|webm|mkv|mov|flv|avi)(?:$|\?|#)/i;
const IGNORE_SEGMENT_RE = /(\/seg[-_]?\d+|segment[-_]?\d+|chunk[-_]?\d+|\.m4s(?:$|\?)|\.ts(?:$|\?)|range=\d+-\d+|bytestart=\d+)/i;

function isKnownSocialHost(urlStr) {
  try {
    const h = new URL(urlStr).hostname.toLowerCase();
    return /(^|\.)(youtube\.com|youtu\.be|tiktok\.com|instagram\.com|twitter\.com|x\.com|facebook\.com|fb\.watch|twitch\.tv)$/i.test(h);
  } catch {
    return false;
  }
}

function parseContentRangeTotal(headerVal) {
  if (!headerVal) return 0;
  const m = headerVal.match(/bytes\s+\d+-\d+\/(\d+)/i);
  return m ? (parseInt(m[1], 10) || 0) : 0;
}

function classifyStream(url, contentType, contentLength, contentRange) {
  const ct = (contentType || "").toLowerCase();
  if (IGNORE_SEGMENT_RE.test(url)) return null;

  const rangeTotal = parseContentRangeTotal(contentRange);
  const clSize = parseInt(contentLength || "0", 10) || 0;
  const size = rangeTotal > 0 ? rangeTotal : clSize;

  const isKnownFullTiny = size > 0 && size < 150 * 1024 && !contentRange;
  if (isKnownFullTiny && !/m3u8|mpd/i.test(url)) return null;

  if (/application\/(vnd\.apple\.mpegurl|x-mpegurl)|\.m3u8(?:$|\?|#)/i.test(ct + " " + url)) {
    // Prefer master/multi-variant playlists over lower-res single-variant playlists (e.g. 480p.m3u8)
    let priority = 3;
    if (/(master|playlist|manifest|index)[^/]*\.m3u8/i.test(url) && !/(240|360|480)p?/i.test(url)) {
      priority = 5;
    } else if (/(2160|1440|1080|4k)/i.test(url)) {
      priority = 4;
    } else if (/(720)/i.test(url)) {
      priority = 3;
    } else if (/(240|360|480)p?/i.test(url)) {
      priority = 1;
    }
    return { type: "HLS", size, priority };
  }
  if (/application\/dash\+xml|\.mpd(?:$|\?|#)/i.test(ct + " " + url)) {
    return { type: "DASH", size, priority: 5 };
  }
  if (ct.startsWith("video/") || STREAM_EXT_RE.test(url)) {
    let ext = "VIDEO";
    const m = url.match(/\.(mp4|m4v|webm|mkv|mov|flv|avi)(?:$|\?|#)/i);
    if (m) ext = m[1].toUpperCase();
    else if (ct.includes("mp4")) ext = "MP4";
    else if (ct.includes("webm")) ext = "WEBM";
    let priority = 2;
    if (/(2160|1440|1080|4k)/i.test(url)) priority = 4;
    else if (/(720)/i.test(url)) priority = 3;
    else if (/(240|360|480)p?/i.test(url)) priority = 1;
    return { type: ext, size, priority };
  }
  return null;
}

function recordStream(tabId, url, type, size, priority) {
  if (tabId < 0 || !url || !/^https?:\/\//i.test(url)) return;
  if (url.includes("127.0.0.1")) return;

  if (/googlevideo\.com|video\.twimg\.com\/ext_tw_video.*\/pu\/vid\/avc1.*m3u8/i.test(url)) {
    return;
  }

  let list = tabStreams.get(tabId);
  if (!list) {
    list = [];
    tabStreams.set(tabId, list);
  }
  const existingIdx = list.findIndex((item) => item.url === url);
  const entry = { url, type, size, priority, ts: Date.now() };
  if (existingIdx >= 0) {
    list[existingIdx] = entry;
  } else {
    list.unshift(entry);
    if (list.length > MAX_STREAMS_PER_TAB) {
      list.length = MAX_STREAMS_PER_TAB;
    }
  }
}

chrome.webRequest.onHeadersReceived.addListener(
  (details) => {
    if (details.tabId < 0) return;
    if (details.statusCode < 200 || details.statusCode >= 400) return;
    const headers = details.responseHeaders || [];
    let ct = "";
    let cl = "";
    let cr = "";
    for (const h of headers) {
      const name = (h.name || "").toLowerCase();
      if (name === "content-type") ct = h.value || "";
      else if (name === "content-length") cl = h.value || "";
      else if (name === "content-range") cr = h.value || "";
    }
    const cls = classifyStream(details.url, ct, cl, cr);
    if (cls) {
      recordStream(details.tabId, details.url, cls.type, cls.size, cls.priority);
    }
  },
  { urls: ["http://*/*", "https://*/*"] },
  ["responseHeaders"]
);

chrome.tabs.onRemoved.addListener((tabId) => {
  tabStreams.delete(tabId);
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.url) {
    tabStreams.delete(tabId);
  }
});

chrome.runtime.onInstalled.addListener(() => {
  chrome.storage.local.get(["autoIntercept"], (res) => {
    if (typeof res.autoIntercept === "undefined") {
      chrome.storage.local.set({ autoIntercept: true });
    }
  });
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "medhat-dm-download",
      title: "Download with Medhat Download Manager",
      contexts: ["link", "image", "video", "audio", "page"]
    });
  });
});

async function getCookiesHeader(url) {
  try {
    if (!chrome.cookies || !url || !/^https?:\/\//i.test(url)) return "";
    const cookies = await chrome.cookies.getAll({ url });
    if (!cookies || cookies.length === 0) return "";
    return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
  } catch {
    return "";
  }
}

async function sendToMedhatDM(url, referer, mediaFormat, filename, timeoutMs = 4000, includeCookies = false) {
  const { port = DEFAULT_PORT, token = "" } = await chrome.storage.local.get(["port", "token"]);
  if (!token) {
    throw new Error("API Token not set. Copy it from Medhat DM → Settings.");
  }
  let origin = "";
  try {
    if (referer) origin = new URL(referer).origin;
  } catch {
    origin = "";
  }
  const cookieHeader = includeCookies ? await getCookiesHeader(url) : "";
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const payload = {
      url,
      referer: referer || "",
      origin,
      user_agent: (typeof navigator !== "undefined" && navigator.userAgent) || "",
      media_format: mediaFormat || "best",
      start_now: true
    };
    if (filename) payload.filename = filename;
    if (cookieHeader) payload.cookie = cookieHeader;

    const resp = await fetch(`http://127.0.0.1:${port}/api/add`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Medhat-Token": token
      },
      body: JSON.stringify(payload),
      signal: controller.signal
    });
    let data = {};
    try {
      data = await resp.json();
    } catch {
      data = {};
    }
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    return data;
  } finally {
    clearTimeout(timer);
  }
}

function getBaseFilename(pathStr) {
  if (!pathStr) return "";
  const parts = pathStr.split(/[\\/]/);
  return parts[parts.length - 1] || "";
}

function showNotify(title, message) {
  try {
    chrome.notifications.create({
      type: "basic",
      iconUrl: "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2ZkAAAAASUVORK5CYII=",
      title,
      message
    });
  } catch {
    // Ignore if notifications blocked
  }
}

// Automatically intercept regular browser downloads and send straight to Medhat DM
chrome.downloads.onDeterminingFilename.addListener((item, suggest) => {
  if (handledDownloadIds.has(item.id)) {
    suggest();
    return false;
  }
  const targetUrl = item.finalUrl || item.url || "";
  if (!/^https?:\/\//i.test(targetUrl) || targetUrl.includes("127.0.0.1")) {
    suggest();
    return false;
  }
  // Ignore tiny browser internals or saved web pages
  if (item.mime && item.mime.startsWith("text/html")) {
    suggest();
    return false;
  }

  handledDownloadIds.add(item.id);
  if (handledDownloadIds.size > 500) {
    const first = handledDownloadIds.values().next().value;
    handledDownloadIds.delete(first);
  }

  (async () => {
    try {
      const { autoIntercept = true, token = "" } = await chrome.storage.local.get([
        "autoIntercept",
        "token"
      ]);
      if (!autoIntercept || !token) {
        suggest();
        return;
      }

      const cleanName = getBaseFilename(item.filename);
      await sendToMedhatDM(targetUrl, item.referrer || "", "best", cleanName, 2500, true);

      // Accepted by Medhat DM -> cancel & clear the browser's duplicate download
      try {
        suggest();
      } catch {
        // already suggested
      }
      chrome.downloads.cancel(item.id, () => {
        chrome.downloads.erase({ id: item.id });
      });
      showNotify(
        "Medhat Download Manager",
        `Downloading: ${cleanName || targetUrl.slice(0, 60)}`
      );
    } catch {
      // Desktop app closed / unreachable -> let browser finish download normally!
      try {
        suggest();
      } catch {
        // ignore
      }
    }
  })();

  return true;
});

chrome.downloads.onErased.addListener((id) => {
  handledDownloadIds.delete(id);
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== "medhat-dm-download") return;
  const pageUrl = tab?.url || info.pageUrl || "";
  let targetUrl = info.linkUrl || info.srcUrl || "";
  if (!targetUrl) {
    if (tab?.id >= 0 && !isKnownSocialHost(pageUrl)) {
      const streams = tabStreams.get(tab.id) || [];
      if (streams.length > 0) targetUrl = streams[0].url;
    }
    if (!targetUrl) targetUrl = pageUrl;
  }
  if (!targetUrl) return;
  try {
    await sendToMedhatDM(targetUrl, pageUrl, "best", "", 4000, true);
  } catch (err) {
    console.error("Medhat DM bridge error:", err);
  }
});

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg?.type === "ADD_URL") {
    const referer = msg.referer || sender?.tab?.url || "";
    sendToMedhatDM(msg.url, referer, msg.media_format || "best", msg.filename || "", 4000, true)
      .then((res) => sendResponse({ ok: true, res }))
      .catch((err) => sendResponse({ ok: false, error: err.message }));
    return true;
  }

  if (msg?.type === "GET_TAB_STREAMS") {
    const tabId = typeof msg.tabId === "number" ? msg.tabId : sender?.tab?.id;
    const streams = (tabId >= 0 && tabStreams.get(tabId)) || [];
    const sorted = [...streams].sort((a, b) => (b.priority - a.priority) || (b.ts - a.ts));
    sendResponse({ ok: true, streams: sorted });
    return false;
  }
});
