// EV charging coverage map: plain JavaScript + Leaflet, no build step.
(() => {
  "use strict";

  const TIER_COLOR = { gap: "#d7301f", thin: "#e69f00", covered: "#1a9850" };
  const FAST_COLOR = "#3d5a98";
  const TYPE_LABEL = { airport: "Airport", stadium: "Stadium", hotel: "Hotel" };
  const PAGE = 50;
  const MILE_M = 1609.344;
  const STATIONS_MIN_ZOOM = 11;

  const $ = (sel) => document.querySelector(sel);
  const form = $("#filters");
  const tbody = $("#ranking tbody");
  const moreBtn = $("#more");

  let cities = {};
  let offset = 0;
  let total = 0;
  let selectedId = null;
  let lastCity = null;
  let pointsAbort = null;
  let stationsAbort = null;

  // ------------------------------------------------------------------ helpers

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const mi = (x) => (x == null ? "—" : `${x.toFixed(x < 10 ? 2 : 1)} mi`);

  async function getJSON(url, signal) {
    const res = await fetch(url, { signal });
    if (!res.ok) throw new Error(`${url}: ${res.status}`);
    return res.json();
  }

  function checked(name) {
    return [...form.querySelectorAll(`input[name=${name}]:checked`)].map((i) => i.value);
  }

  // Filters as query parameters. "All boxes ticked" is sent as no filter.
  function filterParams() {
    const p = new URLSearchParams();
    const city = $("#city").value;
    if (city) p.set("city", city);
    const types = checked("type");
    if (types.length < 3) p.set("type", types.join(",") || "none");
    const tiers = checked("tier");
    if (tiers.length < 3) p.set("tier", tiers.join(",") || "none");
    const q = $("#q").value.trim();
    if (q) p.set("q", q);
    return p;
  }

  function nothingSelected() {
    return checked("type").length === 0 || checked("tier").length === 0;
  }

  function syncURL() {
    const p = filterParams();
    const sort = $("#sort").value;
    if (sort !== "distance_desc") p.set("sort", sort);
    if (selectedId) p.set("venue", selectedId);
    const qs = p.toString();
    history.replaceState(null, "", qs ? `?${qs}` : location.pathname);
  }

  function restoreFromURL() {
    const p = new URLSearchParams(location.search);
    if (p.has("city")) $("#city").value = p.get("city");
    for (const name of ["type", "tier"]) {
      if (!p.has(name)) continue;
      const want = new Set(p.get(name).split(","));
      form.querySelectorAll(`input[name=${name}]`).forEach((i) => (i.checked = want.has(i.value)));
    }
    if (p.has("q")) $("#q").value = p.get("q");
    if (p.has("sort")) $("#sort").value = p.get("sort");
    return p.get("venue");
  }

  // ---------------------------------------------------------------------- map

  const map = L.map("map", { preferCanvas: true, zoomControl: true }).setView([37.5, -96], 4);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);

  const canvas = L.canvas({ padding: 0.3 });
  const venueLayer = L.layerGroup().addTo(map);
  const stationLayer = L.layerGroup().addTo(map);
  const selectionLayer = L.layerGroup().addTo(map);
  const venueMarkers = new Map();

  const legend = L.control({ position: "bottomright" });
  legend.onAdd = () => {
    const div = L.DomUtil.create("div", "legend");
    div.innerHTML = `
      <div><i style="background:${TIER_COLOR.gap}"></i>Gap: nearest fast charger &gt; 3 mi</div>
      <div><i style="background:${TIER_COLOR.thin}"></i>Thin: 1–3 mi</div>
      <div><i style="background:${TIER_COLOR.covered}"></i>Covered: ≤ 1 mi</div>
      <label><input type="checkbox" id="show-stations" checked>
        <i class="sq" style="background:${FAST_COLOR}"></i>DC fast chargers (zoom in)</label>`;
    L.DomEvent.disableClickPropagation(div);
    return div;
  };
  legend.addTo(map);

  function venueRadius(type) {
    return type === "hotel" ? 4 : 7;
  }

  async function loadPoints() {
    pointsAbort?.abort();
    pointsAbort = new AbortController();
    venueLayer.clearLayers();
    venueMarkers.clear();
    if (nothingSelected()) return;
    const data = await getJSON(`/api/coverage/points?${filterParams()}`, pointsAbort.signal);
    for (const [id, name, type, tier, lat, lon, dist] of data.rows) {
      const m = L.circleMarker([lat, lon], {
        renderer: canvas,
        radius: venueRadius(type),
        color: "#fff",
        weight: type === "hotel" ? 1 : 2,
        fillColor: TIER_COLOR[tier],
        fillOpacity: 0.9,
      }).bindTooltip(`${esc(name)}<br>${TYPE_LABEL[type]} · ${mi(dist)} to fast charger`);
      m.on("click", () => selectVenue(id, { pan: false }));
      m.addTo(venueLayer);
      venueMarkers.set(id, m);
    }
  }

  async function loadStations() {
    stationsAbort?.abort();
    stationLayer.clearLayers();
    if (!$("#show-stations")?.checked || map.getZoom() < STATIONS_MIN_ZOOM) return;
    stationsAbort = new AbortController();
    const b = map.getBounds();
    const bbox = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].map((x) => x.toFixed(5)).join(",");
    let data;
    try {
      data = await getJSON(`/api/stations?kind=fast&bbox=${bbox}`, stationsAbort.signal);
    } catch (e) {
      if (e.name !== "AbortError") console.error(e);
      return;
    }
    for (const f of data.features) {
      const [lon, lat] = f.geometry.coordinates;
      const p = f.properties;
      L.circleMarker([lat, lon], {
        renderer: canvas,
        radius: Math.min(3 + Math.sqrt(p.dc_fast), 9),
        color: "#fff",
        weight: 1,
        fillColor: FAST_COLOR,
        fillOpacity: 0.85,
      })
        .bindTooltip(`${esc(p.name)}<br>${p.dc_fast} DC fast port${p.dc_fast === 1 ? "" : "s"}${p.network ? ` · ${esc(p.network)}` : ""}`)
        .addTo(stationLayer);
    }
    venueLayer.eachLayer((l) => l.bringToFront());
  }

  let stationsTimer = null;
  map.on("moveend", () => {
    clearTimeout(stationsTimer);
    stationsTimer = setTimeout(loadStations, 250);
  });
  document.addEventListener("change", (e) => {
    if (e.target.id === "show-stations") loadStations();
  });

  function fitCity() {
    const slug = $("#city").value;
    if (slug === lastCity) return;
    lastCity = slug;
    if (slug && cities[slug]) {
      const [s, w, n, e] = cities[slug].bbox;
      map.fitBounds([[s, w], [n, e]]);
    } else {
      map.setView([37.5, -96], 4);
    }
  }

  // -------------------------------------------------------------- selection

  async function selectVenue(id, { pan = true } = {}) {
    selectedId = id;
    syncURL();
    tbody.querySelectorAll("tr").forEach((tr) => tr.classList.toggle("selected", tr.dataset.id === id));
    selectionLayer.clearLayers();

    const data = await getJSON(`/api/venues/${encodeURIComponent(id).replace(/%2F/g, "/").replace(/%3A/g, ":")}`);
    const v = data.venue;
    const here = [v.lat, v.lon];

    // 1-mile and 3-mile rings: the tier boundaries.
    for (const [miles, dash] of [[1, null], [3, "6 6"]]) {
      L.circle(here, {
        radius: miles * MILE_M, color: "#1d2433", weight: 1, fill: false, dashArray: dash, interactive: false,
      }).addTo(selectionLayer);
    }
    data.nearest_fast.forEach((s, i) => {
      if (i === 0) {
        L.polyline([here, [s.lat, s.lon]], { color: TIER_COLOR[v.tier], weight: 3, dashArray: "4 6" })
          .addTo(selectionLayer);
      }
      L.circleMarker([s.lat, s.lon], {
        radius: i === 0 ? 8 : 6, color: "#fff", weight: 2, fillColor: FAST_COLOR, fillOpacity: 1,
      })
        .bindTooltip(`${i + 1}. ${esc(s.name)} · ${mi(s.distance_mi)}`)
        .addTo(selectionLayer);
    });

    const rows = data.nearest_fast.map((s, i) => `
      <tr><td>${i + 1}</td><td>${esc(s.name)}<br><span class="venue-meta">${esc(s.network || "Non-networked")} · ${s.dc_fast_ports} fast port${s.dc_fast_ports === 1 ? "" : "s"}</span></td>
      <td class="num">${mi(s.distance_mi)}</td></tr>`).join("");
    const html = `
      <div class="popup">
        <h3>${esc(v.name)}</h3>
        <div class="meta">${TYPE_LABEL[v.type]}${v.ref && v.type === "airport" ? ` (${esc(v.ref)})` : ""} · ${esc(v.city_name)}, ${esc(v.state)}
          · <span class="badge ${v.tier}">${v.tier}</span></div>
        <div>${v.fast_stations_1mi} fast station${v.fast_stations_1mi === 1 ? "" : "s"} (${v.fast_ports_1mi} ports) within 1 mi ·
          ${v.l2_ports_quarter_mi} Level 2 ports within ¼ mi</div>
        <table>${rows}</table>
        <div class="note">Straight-line distance. Rings mark 1 and 3 miles.</div>
      </div>`;
    L.popup({ maxWidth: 340, autoPan: true }).setLatLng(here).setContent(html).openOn(map);

    if (pan) {
      const nearest = data.nearest_fast[0];
      const bounds = L.latLngBounds([here]);
      if (nearest) bounds.extend([nearest.lat, nearest.lon]);
      map.fitBounds(bounds.pad(0.6), { maxZoom: 14 });
    }
  }

  map.on("popupclose", () => {
    selectionLayer.clearLayers();
    selectedId = null;
    tbody.querySelectorAll("tr.selected").forEach((tr) => tr.classList.remove("selected"));
    syncURL();
  });

  // ------------------------------------------------------------------ table

  function renderSummary(d) {
    $("#summary").innerHTML = `
      <div class="stat"><b>${d.total.toLocaleString()}</b><span>venues</span></div>
      <div class="stat gap"><b>${d.tiers.gap.toLocaleString()}</b><span>gaps</span></div>
      <div class="stat thin"><b>${d.tiers.thin.toLocaleString()}</b><span>thin</span></div>
      <div class="stat covered"><b>${d.tiers.covered.toLocaleString()}</b><span>covered</span></div>`;
  }

  function renderRows(items) {
    for (const v of items) {
      const tr = document.createElement("tr");
      tr.dataset.id = v.id;
      if (v.id === selectedId) tr.classList.add("selected");
      tr.innerHTML = `
        <td class="rank">${v.rank}</td>
        <td><div class="venue-name">${esc(v.name)}</div>
            <div class="venue-meta">${TYPE_LABEL[v.type]} · ${esc(v.city_name)}${v.nearest_fast ? ` · ${esc(v.nearest_fast.network || "Non-networked")}` : ""}</div></td>
        <td class="num">${mi(v.nearest_fast_mi)}</td>
        <td><span class="badge ${v.tier}">${v.tier}</span></td>`;
      tr.addEventListener("click", () => selectVenue(v.id));
      tbody.appendChild(tr);
    }
  }

  async function loadPage(reset) {
    if (reset) {
      offset = 0;
      tbody.innerHTML = "";
    }
    if (nothingSelected()) {
      renderSummary({ total: 0, tiers: { gap: 0, thin: 0, covered: 0 } });
      tbody.innerHTML = `<tr><td colspan="4" class="empty">Pick at least one venue type and coverage tier.</td></tr>`;
      moreBtn.hidden = true;
      return;
    }
    const p = filterParams();
    p.set("sort", $("#sort").value);
    p.set("limit", PAGE);
    p.set("offset", offset);
    const d = await getJSON(`/api/coverage?${p}`);
    total = d.total;
    if (reset) renderSummary(d);
    if (reset && !d.items.length) {
      tbody.innerHTML = `<tr><td colspan="4" class="empty">No venues match these filters.</td></tr>`;
    }
    renderRows(d.items);
    offset += d.items.length;
    moreBtn.hidden = offset >= total;
    moreBtn.textContent = `Show more (${(total - offset).toLocaleString()} left)`;
  }

  function updateExport() {
    const p = filterParams();
    p.set("sort", $("#sort").value);
    $("#export").href = `/api/coverage.csv?${p}`;
  }

  // ------------------------------------------------------------------ wiring

  async function refresh() {
    syncURL();
    updateExport();
    fitCity();
    try {
      await Promise.all([loadPage(true), loadPoints()]);
    } catch (e) {
      if (e.name !== "AbortError") {
        console.error(e);
        tbody.innerHTML = `<tr><td colspan="4" class="empty">Could not load data. Is the database loaded?</td></tr>`;
      }
    }
  }

  let typingTimer = null;
  form.addEventListener("change", refresh);
  form.addEventListener("submit", (e) => e.preventDefault());
  $("#q").addEventListener("input", () => {
    clearTimeout(typingTimer);
    typingTimer = setTimeout(refresh, 250);
  });
  $("#sort").addEventListener("change", () => {
    syncURL();
    updateExport();
    loadPage(true);
  });
  moreBtn.addEventListener("click", () => loadPage(false));

  (async function init() {
    const data = await getJSON("/api/cities");
    const select = $("#city");
    for (const c of data.cities) {
      cities[c.slug] = c;
      const opt = document.createElement("option");
      opt.value = c.slug;
      opt.textContent = `${c.name}, ${c.state} (${c.venues.toLocaleString()} venues)`;
      select.appendChild(opt);
    }
    const venue = restoreFromURL();
    await refresh();
    if (venue) selectVenue(venue);
  })();
})();
