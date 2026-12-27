/* EasyGuard client: live alerts over WebSocket, siren, browser
   notifications, polling fallback, map helpers. */
(function () {
  "use strict";
  const EG = (window.EG = window.EG || {});
  const cfg = window.EG_CONFIG || {};

  // ------------------------------------------------------------ utilities
  EG.esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  EG.csrf = () => (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || "";
  EG.fmtDur = (s) => {
    s = Math.max(0, Math.floor(s));
    const m = Math.floor(s / 60), r = s % 60;
    return m >= 60 ? `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, "0")}m` : `${m}:${String(r).padStart(2, "0")}`;
  };

  // ------------------------------------------------------------ siren (WebAudio, no files)
  let audioCtx = null, sirenTimer = null, sirenNodes = [];
  const unlockAudio = () => {
    if (!audioCtx) {
      try { audioCtx = new (window.AudioContext || window.webkitAudioContext)(); } catch (e) { /* no audio */ }
    }
    if (audioCtx && audioCtx.state === "suspended") audioCtx.resume();
  };
  document.addEventListener("click", unlockAudio, { once: false, passive: true });

  EG.siren = function (seconds = 8) {
    unlockAudio();
    if (!audioCtx) return;
    EG.stopSiren();
    const osc = audioCtx.createOscillator(), gain = audioCtx.createGain(), lfo = audioCtx.createOscillator(),
      lfoGain = audioCtx.createGain();
    osc.type = "sawtooth"; osc.frequency.value = 760;
    lfo.type = "sine"; lfo.frequency.value = 0.9; lfoGain.gain.value = 330;
    lfo.connect(lfoGain); lfoGain.connect(osc.frequency);
    gain.gain.value = 0.09;
    osc.connect(gain); gain.connect(audioCtx.destination);
    osc.start(); lfo.start();
    sirenNodes = [osc, lfo];
    sirenTimer = setTimeout(EG.stopSiren, seconds * 1000);
  };
  EG.stopSiren = function () {
    sirenNodes.forEach((n) => { try { n.stop(); } catch (e) { /* already stopped */ } });
    sirenNodes = [];
    clearTimeout(sirenTimer);
  };
  EG.beep = function () {
    unlockAudio();
    if (!audioCtx) return;
    const o = audioCtx.createOscillator(), g = audioCtx.createGain();
    o.frequency.value = 980; g.gain.value = 0.06;
    o.connect(g); g.connect(audioCtx.destination); o.start();
    setTimeout(() => o.stop(), 180);
  };

  // ------------------------------------------------------------ UI pieces
  function setBadge(delta, absolute) {
    const el = document.getElementById("egBellCount");
    if (!el) return;
    let n = absolute != null ? absolute : (parseInt(el.textContent || "0", 10) + delta);
    el.textContent = n; el.classList.toggle("d-none", n <= 0);
  }

  function toast(n) {
    const wrap = document.getElementById("egToasts");
    if (!wrap) return;
    const sev = n.severity || "info";
    const el = document.createElement("div");
    el.className = `toast align-items-center show ${sev === "critical" || sev === "high" ? "eg-toast-critical" : ""}`;
    el.setAttribute("role", "alert");
    el.innerHTML = `<div class="toast-header bg-transparent text-light border-secondary">
        <span class="eg-sev eg-sev-${EG.esc(sev)} me-2">${EG.esc(sev)}</span>
        <strong class="me-auto">${EG.esc(n.title)}</strong>
        <small>now</small><button type="button" class="btn-close btn-close-white ms-2" data-bs-dismiss="toast"></button>
      </div>
      <div class="toast-body small"><div style="white-space:pre-line">${EG.esc((n.body || "").slice(0, 280))}</div>
        <a class="btn btn-sm btn-light mt-2" href="${EG.esc(n.url || "#")}">Open &amp; respond</a></div>`;
    wrap.prepend(el);
    el.querySelector(".btn-close").addEventListener("click", () => el.remove());
    setTimeout(() => el.remove(), sev === "critical" ? 60000 : 15000);
  }

  function banner(n) {
    const b = document.getElementById("egAlarmBanner");
    if (!b) return;
    b.querySelector("[data-text]").textContent = n.title;
    b.querySelector("a").href = n.url || "#";
    b.classList.add("show");
  }
  EG.dismissBanner = () => {
    const b = document.getElementById("egAlarmBanner");
    if (b) b.classList.remove("show");
    EG.stopSiren();
  };

  function browserNotify(n) {
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    try {
      const notif = new Notification(`🚨 ${n.title}`, {
        body: (n.body || "").split("\n").slice(0, 4).join("\n"), tag: n.incident ? n.incident.id : n.id,
        requireInteraction: n.severity === "critical",
      });
      notif.onclick = () => { window.focus(); if (n.url) window.location.href = n.url; };
    } catch (e) { /* some browsers need service worker */ }
  }
  EG.askNotify = function () {
    if (!("Notification" in window)) return alert("This browser does not support notifications.");
    Notification.requestPermission().then((p) => {
      const btn = document.getElementById("egNotifyBtn");
      if (btn && p === "granted") btn.classList.add("d-none");
      unlockAudio(); EG.beep();
    });
  };

  // ------------------------------------------------------------ handling events
  const seen = new Set();
  function onNotification(n, siren) {
    if (seen.has(n.id)) return;
    seen.add(n.id);
    setBadge(1);
    toast(n);
    browserNotify(n);
    if (n.severity === "critical" || n.severity === "high") banner(n);
    if (siren && cfg.siren !== false) EG.siren(n.severity === "critical" ? 12 : 6); else EG.beep();
    document.dispatchEvent(new CustomEvent("eg:notification", { detail: n }));
  }

  function onMessage(msg) {
    if (msg.event === "notification") onNotification(msg.notification, msg.siren);
    else if (msg.event === "incident") document.dispatchEvent(new CustomEvent("eg:incident", { detail: msg }));
    else if (msg.event === "branch") document.dispatchEvent(new CustomEvent("eg:branch", { detail: msg.branch }));
    else if (msg.event === "device") document.dispatchEvent(new CustomEvent("eg:device", { detail: msg.device }));
  }

  // ------------------------------------------------------------ WebSocket with fallback
  let ws = null, backoff = 1000, pingTimer = null, pollTimer = null, lastPoll = cfg.now || new Date().toISOString(), wasLost = false;
  function setStatus(ok, text) {
    const el = document.getElementById("egWsStatus");
    if (!el) return;
    el.innerHTML = `<span class="eg-dot ${ok ? "ok" : "bad"}"></span>${EG.esc(text)}`;
  }
  function poll() {
      fetch(`/alerts/notifications/feed/?since=${encodeURIComponent(lastPoll)}`, { credentials: "same-origin" })
        .then((r) => (r.ok ? r.json() : Promise.reject(r.status))).then((d) => {
          lastPoll = d.now || lastPoll;
          (d.items || []).reverse().forEach((n) => onNotification(n, n.severity === "critical"));
          setBadge(0, d.unread);
          if ((d.items || []).length) document.dispatchEvent(new CustomEvent("eg:incident", { detail: {} }));
        }).catch(() => {});
  }
  function startPolling() { if (!pollTimer) pollTimer = setInterval(poll, 15000); }
  function stopPolling() { clearInterval(pollTimer); pollTimer = null; }

  function connect() {
    if (!cfg.authenticated) return;
    const proto = location.protocol === "https:" ? "wss" : "ws";
    try { ws = new WebSocket(`${proto}://${location.host}/ws/alerts/`); } catch (e) { startPolling(); return; }
    ws.onopen = () => {
      backoff = 1000; setStatus(true, "Live"); stopPolling();
      if (wasLost) { wasLost = false; poll(); }        // alarms raised while the line was down
      pingTimer = setInterval(() => ws.readyState === 1 && ws.send(JSON.stringify({ type: "ping" })), 25000);
    };
    ws.onmessage = (e) => { try { onMessage(JSON.parse(e.data)); } catch (err) { console.error(err); } };
    ws.onclose = () => {
      clearInterval(pingTimer); wasLost = true; setStatus(false, "Reconnecting…"); startPolling();
      setTimeout(connect, backoff); backoff = Math.min(backoff * 2, 30000);
    };
  }

  // ------------------------------------------------------------ maps
  EG.gambiaBounds = () => {
    const b = cfg.bounds || { min_lat: 13.04, max_lat: 13.84, min_lng: -16.86, max_lng: -13.78 };
    return L.latLngBounds([b.min_lat, b.min_lng], [b.max_lat, b.max_lng]);
  };
  let geoPromise = null;
  EG.loadGeo = () => geoPromise || (geoPromise = fetch(cfg.geo || "/static/geo/gambia.json")
    .then((r) => (r.ok ? r.json() : null)).catch(() => null));
  /* Base maps. None of the defaults need an API key:
       - "Dark grey" (default): Esri Canvas dark basemap + labels
       - "Night ops": OpenStreetMap rendered dark with a CSS filter
       - "Streets": standard OpenStreetMap
       - "Satellite": Esri World Imagery + place labels
     Optional: MAPTILER_KEY or a custom MAP_TILE_URL from settings become the default layer.

     Tile requests send the site origin as Referer ("strict-origin-when-cross-origin"): OpenStreetMap's
     servers block requests without one, while the rest of the app keeps the stricter same-origin policy. */
  const ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services";
  const TILE_OPTS = { referrerPolicy: "strict-origin-when-cross-origin" };
  const tile = (url, opts) => L.tileLayer(url, { ...TILE_OPTS, ...opts });

  function buildBaseLayers() {
    const t = cfg.tiles || {};
    const osmAttr = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
    const layers = {};
    if (t.custom_url) {
      layers["Custom"] = tile(t.custom_url, { attribution: t.custom_attribution || osmAttr, maxZoom: 19,
        subdomains: t.custom_subdomains || "abc" });
    }
    if (t.maptiler_key) {
      const mt = (style) => tile(`https://api.maptiler.com/maps/${style}/256/{z}/{x}/{y}.png?key=${encodeURIComponent(t.maptiler_key)}`,
        { attribution: '&copy; <a href="https://www.maptiler.com/copyright/">MapTiler</a> ' + osmAttr, maxZoom: 20 });
      layers["MapTiler dark"] = mt("streets-v2-dark");
      layers["MapTiler streets"] = mt("streets-v2");
    }
    layers["Dark grey"] = L.layerGroup([
      tile(`${ESRI}/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}`,
        { attribution: "Tiles &copy; Esri, HERE, Garmin, &copy; OpenStreetMap contributors", maxNativeZoom: 16, maxZoom: 19 }),
      tile(`${ESRI}/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}`, { maxNativeZoom: 16, maxZoom: 19 }),
    ]);
    layers["Night ops"] = tile("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
      { attribution: osmAttr, maxZoom: 19, className: "eg-tiles-dark" });
    layers["Streets"] = tile("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { attribution: osmAttr, maxZoom: 19 });
    layers["Satellite"] = L.layerGroup([
      tile(`${ESRI}/World_Imagery/MapServer/tile/{z}/{y}/{x}`,
        { attribution: "Imagery &copy; Esri, Maxar, Earthstar Geographics", maxZoom: 19 }),
      tile(`${ESRI}/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}`, { maxZoom: 19 }),
    ]);
    return layers;
  }

  function tileLayersOf(layer) {
    return layer instanceof L.TileLayer ? [layer] : layer.getLayers().filter((l) => l instanceof L.TileLayer);
  }

  /* Ask the provider for one real tile over Banjul and read the HTTP status. A blocked or key-protected
     provider still returns a picture ("Access blocked", "API KEY REQUIRED"), so the <img> loads fine and
     only the status code shows the problem. Resolves true (works), false (refused) or null (can't tell). */
  const probeCache = {};
  function probeLayer(layer) {
    const tl = tileLayersOf(layer)[0];
    if (!tl || !window.fetch) return Promise.resolve(null);
    const z = 10, x = 464, y = 473;  // tile containing Banjul / Kanifing at zoom 10
    const sub = (tl.options.subdomains || "abc")[0];
    let url;
    try {
      url = L.Util.template(tl._url, { ...tl.options, s: sub, r: "", x, y, z });
    } catch (e) { return Promise.resolve(null); }
    if (url in probeCache) return probeCache[url];
    probeCache[url] = fetch(url, { mode: "cors", referrerPolicy: TILE_OPTS.referrerPolicy, credentials: "omit" })
      .then((r) => r.ok)
      .catch(() => null);  // network/CORS failure: inconclusive, the tileerror counter decides
    return probeCache[url];
  }

  const BASE_KEY = "eg.basemap";
  function savedBase() { try { return localStorage.getItem(BASE_KEY); } catch (e) { return null; } }
  function saveBase(name) { try { localStorage.setItem(BASE_KEY, name); } catch (e) { /* storage unavailable */ } }

  EG.baseMap = function (el, opts = {}) {
    const bounds = EG.gambiaBounds();
    const map = L.map(el, { maxBounds: bounds.pad(0.35), minZoom: 7, zoomControl: true, ...opts });
    const bases = buildBaseLayers();
    const names = Object.keys(bases);
    const wanted = savedBase() || (cfg.tiles && cfg.tiles.default) || names[0];
    let current = names.includes(wanted) ? wanted : names[0];
    let errors = 0, loads = 0, tried = 0, autoSwitch = false;

    function activate(name) {
      autoSwitch = true;  // Leaflet fires baselayerchange for programmatic adds; don't treat it as a user choice
      if (current !== name && map.hasLayer(bases[current])) map.removeLayer(bases[current]);
      current = name; errors = 0; loads = 0;
      bases[name].addTo(map);
      autoSwitch = false;
      check(name);
    }

    function fallback(reason) {
      if (tried >= names.length - 1) {
        console.warn(`[EasyGuard] no base map could be loaded (${reason}); showing the Gambia border only`);
        return;
      }
      tried++;
      const next = names[(names.indexOf(current) + 1) % names.length];
      console.warn(`[EasyGuard] base map "${current}" unavailable (${reason}) – switching to "${next}"`);
      activate(next);
    }

    function check(name) {
      probeLayer(bases[name]).then((ok) => {
        if (ok === false && name === current) fallback("provider refused the request");
      });
    }

    // Second safety net: tiles that fail outright (offline, DNS, blocked host).
    names.forEach((name) => tileLayersOf(bases[name]).forEach((tl) => {
      tl.on("tileload", () => { if (name === current) loads++; });
      tl.on("tileerror", () => {
        if (name !== current) return;
        errors++;
        if (errors >= 6 && loads === 0) fallback("tiles failed to load");
      });
    }));

    map.on("baselayerchange", (e) => {
      if (autoSwitch) return;
      current = e.name; errors = 0; loads = 0; tried = 0;  // the user picked a layer: remember and verify it
      saveBase(e.name);
      check(e.name);
    });
    activate(current);

    // National border overlay: always visible, and still draws the country when no tiles load (offline ops room).
    const border = L.layerGroup().addTo(map);
    EG.loadGeo().then((geo) => {
      if (!geo) return;
      L.geoJSON(geo, {
        interactive: false,
        style: (f) => f.properties.gambia
          ? { color: "#3d8bff", weight: 2, fillColor: "#3d8bff", fillOpacity: 0.07 }
          : { color: "#33415f", weight: 1, fillColor: "#111a2e", fillOpacity: 0.35 },
      }).addTo(border);
    });
    L.control.layers(bases, { "Gambia border": border }, { position: "topright" }).addTo(map);
    map.fitBounds(bounds);
    return map;
  };

  EG.icon = (cls, bi) => L.divIcon({ className: "", html: `<div class="eg-marker ${cls}"><i class="bi ${bi}"></i></div>`,
    iconSize: [30, 30], iconAnchor: [15, 15], popupAnchor: [0, -14] });

  /** Location picker bound to two inputs; keeps the pin inside The Gambia. */
  EG.picker = function (elId, latId, lngId) {
    const latEl = document.getElementById(latId), lngEl = document.getElementById(lngId);
    const map = EG.baseMap(elId);
    let marker = null;
    const set = (lat, lng, fly) => {
      if (!EG.gambiaBounds().contains([lat, lng])) { alert("Please choose a location inside The Gambia."); return; }
      latEl.value = (+lat).toFixed(6); lngEl.value = (+lng).toFixed(6);
      if (!marker) {
        marker = L.marker([lat, lng], { draggable: true }).addTo(map);
        marker.on("dragend", (e) => { const p = e.target.getLatLng(); set(p.lat, p.lng); });
      } else marker.setLatLng([lat, lng]);
      if (fly) map.setView([lat, lng], 16);
    };
    if (latEl.value && lngEl.value) set(latEl.value, lngEl.value, true);
    map.on("click", (e) => set(e.latlng.lat, e.latlng.lng));
    [latEl, lngEl].forEach((i) => i.addEventListener("change", () => latEl.value && lngEl.value && set(latEl.value, lngEl.value, true)));
    EG.useMyLocation = () => navigator.geolocation && navigator.geolocation.getCurrentPosition(
      (p) => set(p.coords.latitude, p.coords.longitude, true), () => alert("Could not read your location."),
      { enableHighAccuracy: true, timeout: 10000 });
    return map;
  };

  // ------------------------------------------------------------ hold-to-confirm buttons (panic)
  function wireHold(btn) {
    const ms = parseInt(btn.dataset.hold || "1500", 10);
    const fill = btn.querySelector(".eg-hold-fill");
    let timer = null, sent = false;
    const form = btn.closest("form");
    const send = () => {                       // form.submit() skips the page's own checks, so make them here
      if (sent || !form.reportValidity()) return;
      sent = true; btn.disabled = true;        // one press, one alarm, also on a slow line
      const t = btn.querySelector("[data-hold-text]");
      if (t) t.textContent = "SENDING…";
      form.submit();
    };
    window.addEventListener("pageshow", (e) => { if (e.persisted) location.reload(); });
    const start = (e) => {
      e.preventDefault();
      if (sent || btn.disabled || !form.reportValidity()) return;
      if (fill) { fill.style.transition = `width ${ms}ms linear`; fill.style.width = "100%"; }
      timer = setTimeout(send, ms);
    };
    const cancel = () => {
      if (sent) return;
      clearTimeout(timer);
      if (fill) { fill.style.transition = "none"; fill.style.width = "0"; }
    };
    btn.addEventListener("mousedown", start); btn.addEventListener("touchstart", start, { passive: false });
    ["mouseup", "mouseleave", "touchend", "touchcancel"].forEach((ev) => btn.addEventListener(ev, cancel));
    btn.addEventListener("click", (e) => e.preventDefault());
  }

  // ------------------------------------------------------------ live countdowns
  function tickCountdowns() {
    document.querySelectorAll("[data-countdown]").forEach((el) => {
      let s = parseInt(el.dataset.countdown, 10) - 1;
      el.dataset.countdown = s;
      el.textContent = s > 0 ? EG.fmtDur(s) : "now";
      if (s === 0 && el.dataset.reload) setTimeout(() => location.reload(), 2500);
    });
    document.querySelectorAll("[data-since]").forEach((el) => {
      const s = (Date.now() - Date.parse(el.dataset.since)) / 1000;
      el.textContent = EG.fmtDur(s);
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    connect();
    document.querySelectorAll("[data-hold]").forEach(wireHold);
    setInterval(tickCountdowns, 1000);
    if ("Notification" in window && Notification.permission === "default") {
      const btn = document.getElementById("egNotifyBtn");
      if (btn) btn.classList.remove("d-none");
    }
    const tog = document.getElementById("egSidebarToggle");
    if (tog) tog.addEventListener("click", () => document.querySelector(".eg-sidebar").classList.toggle("open"));
  });
})();
