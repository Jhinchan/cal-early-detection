/* Early Detection of the Central American Locust: sighting-alert sign-up, early-warning zone and alert markers.
   Loaded after the page's own script; uses its Leaflet `map` once it exists. */
(function () {
  const $ = (s, el = document) => el.querySelector(s);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const ago = iso => {
    if (!iso) return "not yet";
    const m = Math.round((Date.now() - new Date(iso)) / 60000);
    return m < 1 ? "just now" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} d ago`;
  };

  /* ---------- styles ---------- */
  const css = document.createElement("style");
  css.textContent = `
  .la-card { background: #fff; border: 2px solid var(--olive, #3B4A24); border-radius: 8px; padding: 16px; }
  .la-card h2 { display: flex; align-items: center; gap: 8px; }
  .la-live { width: 9px; height: 9px; border-radius: 50%; background: #C0362C; box-shadow: 0 0 0 0 rgba(192,54,44,.6); animation: la-pulse 2s infinite; flex: none; }
  @keyframes la-pulse { 70% { box-shadow: 0 0 0 9px rgba(192,54,44,0); } 100% { box-shadow: 0 0 0 0 rgba(192,54,44,0); } }
  .la-card p { margin: 0 0 10px; font-size: 14px; color: var(--muted, #5C6650); }
  .la-card form { display: flex; flex-direction: column; gap: 8px; }
  .la-card input[type=email] { padding: 10px; font: 15px var(--body, sans-serif); border: 1px solid var(--line, #C9D1B8); border-radius: 5px; }
  .la-card label { font-size: 14px; display: flex; gap: 8px; align-items: flex-start; line-height: 1.35; }
  .la-card label input { margin-top: 3px; }
  .la-card fieldset { border: 0; padding: 0; margin: 2px 0; display: flex; flex-direction: column; gap: 4px; }
  .la-card button { background: var(--olive, #3B4A24); color: var(--sage, #E9EDE0); border: 0; border-radius: 5px; padding: 10px; font: 600 15px var(--body, sans-serif); cursor: pointer; }
  .la-card button:disabled { opacity: .6; cursor: wait; }
  .la-msg { font-size: 14px; padding: 8px 10px; border-radius: 4px; display: none; }
  .la-msg.ok { display: block; background: #EEF5DF; border-left: 3px solid #3E6B00; }
  .la-msg.err { display: block; background: #F8E6E1; border-left: 3px solid #9A2B12; }
  .la-meta { font-size: 12.5px; color: var(--muted, #5C6650); margin-top: 10px; line-height: 1.45; }
  .la-list { list-style: none; margin: 10px 0 0; padding: 0; font-size: 13.5px; }
  .la-list li { border-top: 1px solid var(--line, #C9D1B8); padding: 7px 0; cursor: pointer; display: grid; grid-template-columns: 10px 1fr; gap: 2px 8px; }
  .la-list li:hover { background: var(--sage, #E9EDE0); }
  .la-list i { width: 10px; height: 10px; border-radius: 50%; margin-top: 5px; }
  .la-list small { grid-column: 2; color: var(--muted, #5C6650); }
  .la-pop { font: 14px/1.4 var(--body, sans-serif); min-width: 220px; }
  .la-pop img { width: 100%; max-height: 160px; object-fit: cover; border-radius: 4px; margin: 6px 0; }
  .la-pop .tag { display: inline-block; font-size: 11.5px; font-weight: 700; padding: 2px 6px; border-radius: 3px; color: #fff; }
  .la-legend { background: rgba(255,255,255,.94); padding: 8px 10px; border-radius: 6px; font: 12.5px/1.6 var(--body, sans-serif); box-shadow: 0 1px 6px rgba(0,0,0,.15); }
  .la-legend i { display: inline-block; width: 11px; height: 11px; border-radius: 50%; margin-right: 6px; vertical-align: -1px; }
  .la-legend b.zone { display: inline-block; width: 14px; height: 10px; border: 2px dashed #C0362C; background: rgba(192,54,44,.08); margin-right: 6px; vertical-align: -1px; }
  `;
  document.head.appendChild(css);

  const COLORS = { confirmed: "#C0362C", unconfirmed: "#E08A1E", suggested: "#E08A1E", casual: "#8C8C7A" };
  const STATUS_TEXT = { confirmed: "Confirmed", unconfirmed: "Unconfirmed", suggested: "Suggested ID", casual: "Casual record" };

  /* ---------- sign-up card ---------- */
  const card = document.createElement("section");
  card.className = "la-card";
  card.innerHTML = `
    <h2><span class="la-live" aria-hidden="true"></span>Sighting alerts</h2>
    <p>Get an email, with location, time and photo, when the Central American locust is reported anywhere in the
       <strong>United States</strong> or in Mexico's border states (Baja California, Sonora, Chihuahua, Coahuila,
       Nuevo León, Tamaulipas).</p>
    <form id="laForm" novalidate>
      <input type="email" name="email" placeholder="you@example.com" autocomplete="email" required aria-label="Email address">
      <fieldset>
        <label><input type="radio" name="area" value="all" checked> US and Mexican border states (early warning)</label>
        <label><input type="radio" name="area" value="us"> United States only</label>
      </fieldset>
      <label><input type="checkbox" name="unconfirmed" checked> Include unconfirmed reports: earlier warning, but some will be misidentified</label>
      <button type="submit">Email me alerts</button>
      <div class="la-msg" id="laMsg" role="status"></div>
    </form>
    <div class="la-meta" id="laMeta">Checking iNaturalist every 15 minutes.</div>
    <ul class="la-list" id="laList" aria-label="Reports in the watch zone"></ul>`;
  const aside = $("aside") || document.body;
  aside.insertBefore(card, aside.firstElementChild);

  $("#laForm").addEventListener("submit", async e => {
    e.preventDefault();
    const f = e.target, btn = $("button", f), msg = $("#laMsg");
    const email = f.email.value.trim();
    if (!/^\S+@\S+\.\S+$/.test(email)) { msg.className = "la-msg err"; msg.textContent = "Enter a valid email address."; return; }
    btn.disabled = true; msg.className = "la-msg"; msg.textContent = "";
    try {
      const r = await fetch("/api/alerts/subscribe", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, area: f.area.value, unconfirmed: f.unconfirmed.checked })
      });
      const d = await r.json().catch(() => ({}));
      msg.className = "la-msg " + (r.ok ? "ok" : "err");
      msg.textContent = d.message || (r.ok ? "Check your inbox." : "Something went wrong. Try again.");
      if (r.ok) f.email.value = "";
    } catch { msg.className = "la-msg err"; msg.textContent = "Couldn't reach the server. Try again."; }
    btn.disabled = false;
  });

  /* ---------- map layers ---------- */
  let zoneLayer, recLayer, markers = {};

  function whenMap(fn, tries = 0) {
    if (typeof map !== "undefined" && map && map.addLayer) return fn(map);   // eslint-disable-line no-undef
    if (tries < 100) setTimeout(() => whenMap(fn, tries + 1), 150);
  }

  function popupHtml(r) {
    const color = COLORS[r.status] || "#8C8C7A";
    return `<div class="la-pop">
      <span class="tag" style="background:${color}">${esc(STATUS_TEXT[r.status] || r.status)}</span>
      ${r.new_area ? '<span class="tag" style="background:#1F2614">New area</span>' : ""}
      <div style="margin-top:6px"><strong>${esc(r.region || "")}</strong><br>${esc(r.place || "")}</div>
      ${r.photo ? `<img src="${esc(r.photo)}" alt="Photo from the observation" loading="lazy">` : ""}
      <div>${esc(r.observed || r.observed_on || "")}${r.observer ? " · " + esc(r.observer) : ""}</div>
      ${r.label ? `<div style="color:#5C6650;font-size:12.5px;margin-top:4px">${esc(r.label)}</div>` : ""}
      ${r.obscured ? `<div style="color:#5C6650;font-size:12.5px">Exact spot hidden (within ~20 km)</div>` : ""}
      ${r.url ? `<div style="margin-top:6px"><a href="${esc(r.url)}" target="_blank" rel="noopener">Open on iNaturalist</a></div>` : ""}
    </div>`;
  }

  async function loadZone(m) {
    try {
      const gj = await (await fetch("/api/alerts/zone")).json();
      if (!gj.features) return;
      zoneLayer = L.geoJSON(gj, {
        style: { color: "#C0362C", weight: 1.5, dashArray: "5 5", fillColor: "#C0362C", fillOpacity: 0.06 },
        interactive: false
      }).addTo(m);
      zoneLayer.bringToBack();
    } catch { /* map still works without the outline */ }
  }

  async function loadRecent(m) {
    let d;
    try { d = await (await fetch("/api/alerts/recent")).json(); } catch { return; }
    if (recLayer) recLayer.remove();
    recLayer = L.layerGroup().addTo(m);
    markers = {};
    const byId = {};
    (d.zone_records || []).forEach(z => { byId[z.obs_id] = { ...z, region: "", url: `https://www.inaturalist.org/observations/${z.obs_id}` }; });
    (d.alerts || []).slice().reverse().forEach(a => { byId[a.obs_id] = { ...byId[a.obs_id], ...a, alerted: a.alerted }; });
    const items = Object.values(byId).filter(r => r.lat != null)
      .sort((a, b) => String(b.observed_on || "").localeCompare(String(a.observed_on || "")));
    items.forEach(r => {
      const color = COLORS[r.status] || "#8C8C7A";
      const mk = L.circleMarker([r.lat, r.lon], {
        radius: r.alerted ? 9 : 7, color: "#fff", weight: 2, fillColor: color, fillOpacity: 0.95
      }).bindPopup(popupHtml(r), { maxWidth: 260 }).addTo(recLayer);
      if (r.alerted) {
        L.circleMarker([r.lat, r.lon], { radius: 16, color, weight: 2, fill: false, opacity: .55, interactive: false }).addTo(recLayer);
      }
      markers[r.obs_id] = mk;
    });
    const list = $("#laList");
    list.innerHTML = items.slice(0, 6).map(r => `
      <li data-id="${r.obs_id}"><i style="background:${COLORS[r.status] || "#8C8C7A"}"></i>
        <span>${esc(r.place || r.region || "Watch zone")}</span>
        <small>${esc(r.observed_on || "")} · ${esc(STATUS_TEXT[r.status] || r.status || "")}</small></li>`).join("");
    list.querySelectorAll("li").forEach(li => li.addEventListener("click", () => focus(+li.dataset.id)));
    const want = +new URLSearchParams(location.search).get("alert");
    if (want) focus(want);
  }

  function focus(id) {
    const mk = markers[id];
    if (!mk || typeof map === "undefined") return;                               // eslint-disable-line no-undef
    map.setView(mk.getLatLng(), Math.max(map.getZoom(), 8));                     // eslint-disable-line no-undef
    mk.openPopup();
    document.getElementById("map")?.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  function addLegend(m) {
    const lg = L.control({ position: "bottomleft" });
    lg.onAdd = () => {
      const d = L.DomUtil.create("div", "la-legend");
      d.innerHTML = `<b class="zone"></b>Early-warning zone<br>
        <i style="background:${COLORS.confirmed}"></i>Confirmed in zone<br>
        <i style="background:${COLORS.unconfirmed}"></i>Unconfirmed in zone`;
      return d;
    };
    lg.addTo(m);
  }

  async function loadStatus() {
    try {
      const s = await (await fetch("/api/alerts/status")).json();
      $("#laMeta").innerHTML = `Last checked ${esc(ago(s.last_check))} · every ${esc(s.check_every_minutes)} min · `
        + `${esc(s.records_in_zone)} reports in the zone · ${esc(s.subscribers)} subscriber${s.subscribers === 1 ? "" : "s"}`
        + (s.email_ready ? "" : "<br><strong>Email sending isn't switched on yet.</strong>");
    } catch { /* leave default text */ }
  }

  whenMap(m => { loadZone(m); loadRecent(m); addLegend(m); });
  loadStatus();
  setInterval(() => { loadStatus(); whenMap(loadRecent); }, 5 * 60 * 1000);
})();
