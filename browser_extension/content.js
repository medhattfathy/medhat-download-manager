(() => {
  "use strict";

  if (window.__medhatDMLoaded) return;
  window.__medhatDMLoaded = true;

  const MIN_WIDTH = 200;
  const MIN_HEIGHT = 130;
  const QUALITIES = [
    { label: "Best Quality (MP4)", value: "best" },
    { label: "1080p Full HD", value: "1080" },
    { label: "720p HD", value: "720" },
    { label: "480p SD", value: "480" },
    { label: "Audio Only (MP3)", value: "audio_mp3" }
  ];

  const widgets = new Map();
  let dismissedForPage = false;

  function isSocialHost() {
    const host = location.hostname.toLowerCase();
    return /(^|\.)(youtube\.com|youtu\.be|tiktok\.com|instagram\.com|vimeo\.com|dailymotion\.com|twitch\.tv|reddit\.com|bilibili\.com|x\.com|twitter\.com|facebook\.com|fb\.watch)$/i.test(
      host
    );
  }

  function resolveDirectSrc(video) {
    const candidates = [video.currentSrc, video.src];
    const sources = video.querySelectorAll("source[src]");
    for (const s of sources) candidates.push(s.src);
    for (const raw of candidates) {
      if (raw && /^https?:\/\//i.test(raw) && !raw.startsWith("blob:")) {
        return raw;
      }
    }
    return "";
  }

  function resolveVideoUrlAsync(video) {
    return new Promise((resolve) => {
      const host = location.hostname.toLowerCase();

      // X / Twitter: prefer permalink of tweet containing this video
      if (host.includes("x.com") || host.includes("twitter.com")) {
        const article = video.closest("article");
        if (article) {
          const statusLink = article.querySelector('a[href*="/status/"]');
          if (statusLink && statusLink.href) {
            resolve(statusLink.href.split("?")[0]);
            return;
          }
        }
        resolve(location.href);
        return;
      }

      // Facebook: prefer video/reel/watch permalink near player
      if (host.includes("facebook.com")) {
        const post = video.closest('[role="article"], [data-pagelet]') || document;
        const fbLink = post.querySelector(
          'a[href*="/reel/"], a[href*="/videos/"], a[href*="/watch/?v="]'
        );
        if (fbLink && fbLink.href) {
          resolve(fbLink.href);
          return;
        }
        resolve(location.href);
        return;
      }

      // Known streaming/social sites work best via yt-dlp page URL
      if (isSocialHost()) {
        resolve(location.href);
        return;
      }

      // General websites: compare direct <video> src with sniffed streams so a default 480p
      // player stream doesn't override a master HLS/DASH or 1080p/720p stream
      const direct = resolveDirectSrc(video);
      const directLooksLow = direct && /(240|360|480)p?/i.test(direct);
      if (direct && !directLooksLow) {
        resolve(direct);
        return;
      }

      // Ask background worker for highest-priority sniffed stream (master m3u8 / 1080p / mp4)
      try {
        chrome.runtime.sendMessage({ type: "GET_TAB_STREAMS" }, (resp) => {
          if (!chrome.runtime.lastError && resp?.ok && resp.streams?.length > 0) {
            const best = resp.streams[0];
            if (!direct || (best.priority >= 3)) {
              resolve(best.url);
              return;
            }
          }
          resolve(direct || location.href);
        });
      } catch {
        resolve(direct || location.href);
      }
    });
  }

  function createWidget(video) {
    const host = document.createElement("div");
    host.className = "medhat-dm-overlay-host";
    host.style.cssText =
      "position:fixed;z-index:2147483646;top:0;left:0;pointer-events:none;display:none;";

    const shadow = host.attachShadow({ mode: "open" });

    const style = document.createElement("style");
    style.textContent = `
      * { box-sizing: border-box; font-family: "Segoe UI", system-ui, -apple-system, sans-serif; }
      .wrap {
        position: relative;
        display: inline-flex;
        align-items: center;
        background: rgba(15, 23, 42, 0.90);
        border: 1px solid rgba(56, 189, 248, 0.55);
        border-radius: 999px;
        box-shadow: 0 6px 18px rgba(0, 0, 0, 0.35);
        backdrop-filter: blur(8px);
        color: #f8fafc;
        pointer-events: auto;
        user-select: none;
        overflow: visible;
        transition: opacity 0.18s ease, border-color 0.18s ease;
      }
      .wrap:hover { border-color: #38bdf8; background: rgba(15, 23, 42, 0.97); }
      .wrap.ok { border-color: #10b981; background: rgba(6, 78, 59, 0.95); }
      .wrap.err { border-color: #ef4444; background: rgba(127, 29, 29, 0.95); }
      button {
        border: none;
        background: transparent;
        color: inherit;
        cursor: pointer;
        display: inline-flex;
        align-items: center;
        gap: 6px;
        padding: 6px 11px;
        font-size: 12px;
        font-weight: 600;
        line-height: 1;
        white-space: nowrap;
      }
      .main-btn { border-radius: 999px 0 0 999px; padding-left: 10px; padding-right: 9px; }
      .main-btn:hover { background: rgba(14, 165, 233, 0.22); }
      .icon { width: 15px; height: 15px; display: inline-flex; align-items: center; justify-content: center; color: #38bdf8; flex-shrink: 0; }
      .wrap.ok .icon { color: #6ee7b7; }
      .wrap.err .icon { color: #fca5a5; }
      .sep { width: 1px; height: 16px; background: rgba(148, 163, 184, 0.30); }
      .arrow-btn { padding: 6px 8px; font-size: 10px; }
      .arrow-btn:hover { background: rgba(14, 165, 233, 0.22); }
      .close-btn { padding: 6px 9px 6px 6px; font-size: 12px; color: #94a3b8; border-radius: 0 999px 999px 0; }
      .close-btn:hover { color: #f8fafc; background: rgba(239, 68, 68, 0.28); }
      .menu {
        position: absolute;
        top: calc(100% + 6px);
        right: 0;
        min-width: 172px;
        background: rgba(15, 23, 42, 0.97);
        border: 1px solid rgba(56, 189, 248, 0.45);
        border-radius: 10px;
        box-shadow: 0 10px 26px rgba(0, 0, 0, 0.45);
        padding: 4px;
        display: none;
        flex-direction: column;
        z-index: 2147483647;
      }
      .menu.open { display: flex; }
      .menu button {
        width: 100%;
        justify-content: flex-start;
        border-radius: 7px;
        padding: 7px 10px;
        font-size: 12px;
        font-weight: 500;
        color: #e2e8f0;
      }
      .menu button:hover { background: #0ea5e9; color: #ffffff; }
    `;
    shadow.appendChild(style);

    const wrap = document.createElement("div");
    wrap.className = "wrap";

    const mainBtn = document.createElement("button");
    mainBtn.className = "main-btn";
    mainBtn.title = "Download video with Medhat Download Manager";
    mainBtn.innerHTML = `
      <span class="icon">
        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">
          <path d="M12 3v12"></path>
          <path d="M7 10l5 5 5-5"></path>
          <path d="M5 20h14"></path>
        </svg>
      </span>
      <span class="lbl">Download</span>
    `;
    const lbl = mainBtn.querySelector(".lbl");

    const sep1 = document.createElement("span");
    sep1.className = "sep";

    const arrowBtn = document.createElement("button");
    arrowBtn.className = "arrow-btn";
    arrowBtn.title = "Choose quality";
    arrowBtn.textContent = "▾";

    const sep2 = document.createElement("span");
    sep2.className = "sep";

    const closeBtn = document.createElement("button");
    closeBtn.className = "close-btn";
    closeBtn.title = "Hide on this page";
    closeBtn.textContent = "✕";

    const menu = document.createElement("div");
    menu.className = "menu";

    let menuOpen = false;
    let resetTimer = null;

    function setState(cls, text, title) {
      wrap.classList.remove("ok", "err");
      if (cls) wrap.classList.add(cls);
      lbl.textContent = text;
      mainBtn.title = title || "Download video with Medhat Download Manager";
      if (resetTimer) clearTimeout(resetTimer);
      if (cls) {
        resetTimer = setTimeout(() => {
          wrap.classList.remove("ok", "err");
          lbl.textContent = "Download";
          mainBtn.title = "Download video with Medhat Download Manager";
        }, 2800);
      }
    }

    async function send(mediaFormat) {
      menu.classList.remove("open");
      menuOpen = false;
      setState("", "Finding…", "Detecting video stream");
      const targetUrl = await resolveVideoUrlAsync(video);
      setState("", "Sending…", targetUrl);
      chrome.runtime.sendMessage(
        {
          type: "ADD_URL",
          url: targetUrl,
          referer: location.href,
          media_format: mediaFormat
        },
        (resp) => {
          if (chrome.runtime.lastError) {
            setState("err", "Extension error", chrome.runtime.lastError.message);
            return;
          }
          if (resp && resp.ok) {
            setState("ok", "Added!", "Sent to Medhat Download Manager");
          } else {
            const err = (resp && resp.error) || "Open Medhat DM app & check token";
            setState("err", "Failed", err);
          }
        }
      );
    }

    QUALITIES.forEach((q) => {
      const item = document.createElement("button");
      item.textContent = q.label;
      item.addEventListener("click", (e) => {
        e.stopPropagation();
        e.preventDefault();
        send(q.value);
      });
      menu.appendChild(item);
    });

    mainBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      e.preventDefault();
      send("best");
    });

    arrowBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      e.preventDefault();
      menuOpen = !menuOpen;
      menu.classList.toggle("open", menuOpen);
    });

    closeBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      e.preventDefault();
      dismissedForPage = true;
      hideAll();
    });

    document.addEventListener("click", (e) => {
      if (menuOpen && !host.contains(e.target)) {
        menuOpen = false;
        menu.classList.remove("open");
      }
    });

    wrap.appendChild(mainBtn);
    wrap.appendChild(sep1);
    wrap.appendChild(arrowBtn);
    wrap.appendChild(sep2);
    wrap.appendChild(closeBtn);
    wrap.appendChild(menu);
    shadow.appendChild(wrap);

    document.documentElement.appendChild(host);

    return { host, wrap, menu, isMenuOpen: () => menuOpen };
  }

  function hideAll() {
    for (const entry of widgets.values()) {
      entry.host.style.display = "none";
    }
  }

  function positionWidgets() {
    if (dismissedForPage || document.fullscreenElement) {
      hideAll();
      return;
    }

    const activeVideos = new Set(document.querySelectorAll("video"));

    for (const [video, entry] of widgets.entries()) {
      if (!activeVideos.has(video) || !document.contains(video)) {
        entry.host.remove();
        widgets.delete(video);
      }
    }

    const vw = window.innerWidth;
    const vh = window.innerHeight;

    for (const video of activeVideos) {
      const rect = video.getBoundingClientRect();
      const visible =
        rect.width >= MIN_WIDTH &&
        rect.height >= MIN_HEIGHT &&
        rect.bottom > 40 &&
        rect.top < vh - 40 &&
        rect.right > 60 &&
        rect.left < vw - 60;

      if (!visible) {
        const existing = widgets.get(video);
        if (existing && !existing.isMenuOpen()) {
          existing.host.style.display = "none";
        }
        continue;
      }

      let entry = widgets.get(video);
      if (!entry) {
        entry = createWidget(video);
        widgets.set(video, entry);
      }

      const pillWidth = 178;
      const top = Math.max(8, Math.min(vh - 48, rect.top + 12));
      const left = Math.max(8, Math.min(vw - pillWidth - 10, rect.right - pillWidth - 12));

      entry.host.style.top = `${Math.round(top)}px`;
      entry.host.style.left = `${Math.round(left)}px`;
      entry.host.style.display = "block";
    }
  }

  let lastUrl = location.href;
  setInterval(() => {
    if (location.href !== lastUrl) {
      lastUrl = location.href;
      dismissedForPage = false;
    }
    positionWidgets();
  }, 600);

  const observer = new MutationObserver(() => positionWidgets());
  if (document.documentElement) {
    observer.observe(document.documentElement, { childList: true, subtree: true });
  }

  window.addEventListener("scroll", positionWidgets, { passive: true, capture: true });
  window.addEventListener("resize", positionWidgets, { passive: true });
  document.addEventListener("fullscreenchange", positionWidgets);

  positionWidgets();
})();
