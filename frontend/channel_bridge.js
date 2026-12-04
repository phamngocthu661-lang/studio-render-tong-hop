(() => {
  const curScript = document.currentScript;
  const urlParams = new URLSearchParams(window.location.search);
  const CHANNEL_KEY =
    (curScript && curScript.getAttribute("data-channel")) ||
    urlParams.get("channel") ||
    "nhat_drama";
  window.__STUDIO_CHANNEL__ = CHANNEL_KEY;

  if (urlParams.get("embedded") === "1") {
    const st = document.createElement("style");
    st.textContent = `
      .studio-header > div:first-child,
      #btn-open-license-modal,
      #license-modal {
        display: none !important;
      }
      .studio-header {
        height: 40px !important;
        padding-left: 12px !important;
        padding-right: 12px !important;
      }
    `;
    document.head.appendChild(st);
  }

  const origFetch = window.fetch.bind(window);
  window.fetch = async (input, init = {}) => {
    const reqUrl = typeof input === "string" ? input : (input && input.url) || "";
    const opts = Object.assign({}, init || {});
    if (reqUrl.startsWith("/api/") || reqUrl.includes("/api/")) {
      const hdrs = new Headers(opts.headers || (input instanceof Request ? input.headers : undefined) || {});
      if (!hdrs.has("X-Studio-Channel")) {
        hdrs.set("X-Studio-Channel", CHANNEL_KEY);
      }
      opts.headers = hdrs;
    }
    const resp = await origFetch(input, opts);
    if (resp.status === 403 && window.parent && window.parent.StudioHost && typeof window.parent.StudioHost.onLicenseForbidden === "function") {
      try {
        const clone = resp.clone();
        const errData = await clone.json();
        const code = String(errData.code || "");
        if (!code.startsWith("LOCAL_GUARD_")) {
          window.parent.StudioHost.onLicenseForbidden(errData.detail || "Chưa kích hoạt Key bản quyền!", CHANNEL_KEY);
        }
      } catch (_) {}
    }
    return resp;
  };

  const OrigWS = window.WebSocket;
  window.WebSocket = function (url, protocols) {
    let fixedUrl = String(url || "");
    if (fixedUrl.includes("/ws") && !fixedUrl.includes("channel=")) {
      fixedUrl += (fixedUrl.includes("?") ? "&" : "?") + "channel=" + encodeURIComponent(CHANNEL_KEY);
    }
    return protocols !== undefined ? new OrigWS(fixedUrl, protocols) : new OrigWS(fixedUrl);
  };
  window.WebSocket.prototype = OrigWS.prototype;
})();
