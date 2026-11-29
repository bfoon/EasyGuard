/* Command-centre map: branches, devices, authorities and incident hotspots. */
(function () {
  "use strict";
  const EG = window.EG;

  EG.commandMap = function (elId, orgId) {
    const map = EG.baseMap(elId);
    const layers = {
      branches: L.layerGroup().addTo(map),
      devices: L.layerGroup(),
      authorities: L.layerGroup().addTo(map),
      history: L.layerGroup(),
    };
    const markers = {};
    let first = true;

    function branchClass(b) {
      if (b.incidents.length) return ["alarm", "bi-exclamation-triangle-fill"];
      if (b.offline) return ["warn", "bi-wifi-off"];
      return b.arm_state === "disarmed" ? ["disarmed", "bi-unlock"] : ["armed", "bi-shield-lock-fill"];
    }

    function popup(b) {
      const inc = b.incidents.map((i) =>
        `<div class="mt-1"><span class="eg-sev eg-sev-${EG.esc(i.severity)}">${EG.esc(i.severity)}</span>
         <a href="${EG.esc(i.url)}">${EG.esc(i.ref)}</a> ${EG.esc(i.title)}</div>`).join("");
      return `<div style="min-width:220px"><div class="fw-bold">${EG.esc(b.name)}</div>
        <div class="small text-muted">${EG.esc(b.org)}</div>
        <div class="small">${EG.esc(b.address || "")}</div>
        <div class="small mt-1">${EG.esc(b.arm_label)} · ${b.devices} devices${b.offline ? ` · <span class="text-warning">${b.offline} offline</span>` : ""}</div>
        ${inc}<a class="btn btn-sm btn-outline-light mt-2" href="${EG.esc(b.url)}">Open branch</a></div>`;
    }

    function load() {
      const q = new URLSearchParams({ authorities: "1", history: document.getElementById("tgHist")?.checked ? "1" : "0" });
      if (orgId) q.set("org", orgId);
      return fetch(`/api/map/?${q}`, { credentials: "same-origin" }).then((r) => r.json()).then((d) => {
        layers.branches.clearLayers(); layers.devices.clearLayers(); layers.authorities.clearLayers(); layers.history.clearLayers();
        const pts = [];
        d.branches.forEach((b) => {
          const [cls, ic] = branchClass(b);
          const m = L.marker([b.lat, b.lng], { icon: EG.icon(cls, ic), zIndexOffset: b.incidents.length ? 1000 : 0 })
            .bindPopup(popup(b)).bindTooltip(b.name);
          m.addTo(layers.branches); markers[b.id] = m; pts.push([b.lat, b.lng]);
        });
        d.devices.forEach((v) => L.marker([v.lat, v.lng], { icon: L.divIcon({ className: "",
            html: `<div class="eg-marker dev ${v.online ? "" : "off"}"><i class="bi ${EG.esc(v.icon)}"></i></div>`, iconSize: [22, 22], iconAnchor: [11, 11] }) })
          .bindPopup(`<b>${EG.esc(v.name)}</b><div class="small">${EG.esc(v.zone || "")}</div><div class="small">${v.online ? "Online" : "OFFLINE"} · ${EG.esc(v.health)}</div><a href="${EG.esc(v.url)}">Open device</a>`)
          .addTo(layers.devices));
        d.authorities.forEach((a) => L.marker([a.lat, a.lng], { icon: EG.icon("auth", a.icon) })
          .bindPopup(`<b>${EG.esc(a.name)}</b><div class="small text-capitalize">${EG.esc(a.kind.replace("_", " "))}</div>${a.phone ? `<a class="btn btn-sm btn-primary mt-1" href="tel:${EG.esc(a.phone)}"><i class="bi bi-telephone"></i> ${EG.esc(a.phone)}</a>` : ""}`)
          .addTo(layers.authorities));
        (d.history || []).forEach(([lat, lng, w]) => L.circle([lat, lng], { radius: 250 + w * 120, color: "#ff3b47",
          weight: 0, fillOpacity: 0.12 }).addTo(layers.history));
        if (first && pts.length) { map.fitBounds(L.latLngBounds(pts).pad(0.25), { maxZoom: 12 }); first = false; }
        return d;
      });
    }

    const tg = (id, layer) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.addEventListener("change", () => {
        if (id === "tgHist") load();
        el.checked ? map.addLayer(layers[layer]) : map.removeLayer(layers[layer]);
      });
    };
    tg("tgDevices", "devices"); tg("tgAuth", "authorities"); tg("tgHist", "history");

    load();
    document.addEventListener("eg:incident", (e) => {
      load().then(() => {
        const inc = e.detail && e.detail.incident;
        if (inc && inc.lat && e.detail.action === "opened") {
          map.flyTo([inc.lat, inc.lng], 15, { duration: 1.5 });
          const m = markers[inc.branch_id];
          if (m) setTimeout(() => m.openPopup(), 1600);
        }
      });
    });
    document.addEventListener("eg:branch", load);
    document.addEventListener("eg:device", load);
    setInterval(load, 60000);
    return map;
  };
})();
