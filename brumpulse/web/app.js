"use strict";
const LIVE_MS = 10_000, SUMMARY_MS = 60_000;
const $ = (id) => document.getElementById(id);

// Text always goes in as text, never as HTML: stop names come from an outside feed.
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}
function svg(tag, attributes = {}, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text !== undefined) node.textContent = text;
  return node;
}
const percent = (share) => `${Math.round(share * 100)}%`;
const minutes = (seconds) => `${(seconds / 60).toFixed(1)} min`;
const hourLabel = (hour) => `${String(hour).padStart(2, "0")}:00`;
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString("en-GB",
  { hour: "2-digit", minute: "2-digit", timeZone: "Europe/London" });

function lateness(delay) {
  const whole = Math.round(delay / 60);
  if (whole === 0) return "On time";
  return `${Math.abs(whole)} min ${whole > 0 ? "late" : "early"}`;
}
function shortLateness(delay) {
  const whole = Math.round(delay / 60);
  return whole > 0 ? `+${whole}` : whole < 0 ? `\u2212${-whole}` : "0";
}
function age(seconds) {
  if (seconds < 10) return "just now";
  if (seconds < 90) return `${Math.round(seconds)} seconds ago`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} minutes ago`;
  return `${Math.round(seconds / 3600)} hours ago`;
}

async function getJson(path) {
  const response = await fetch(path);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || `HTTP ${response.status}`);
  return body;
}

// --- map ---
const map = L.map("map", { scrollWheelZoom: false }).setView([52.45, -1.89], 12);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
}).addTo(map);
const markers = new Map();
let routeDrawn = false, routeBounds = null;

const wholeRoute = L.control({ position: "topleft" });
wholeRoute.onAdd = () => {
  const button = el("button", { type: "button", className: "whole-route", textContent: "Whole route",
    onclick: () => map.fitBounds(routeBounds, { padding: [20, 20] }) });
  L.DomEvent.disableClickPropagation(button);
  return button;
};

async function drawRoute() {
  const { stops, lines } = await getJson("/api/route");
  if (!stops.length) return;
  const colour = getComputedStyle(document.documentElement).getPropertyValue("--series");
  L.polyline(lines, { color: colour, weight: 5, opacity: 0.85, interactive: false }).addTo(map);
  for (const stop of stops) {
    L.circleMarker([stop.lat, stop.lon],
      { radius: 3, color: colour, weight: 1, fillColor: "#fff", fillOpacity: 1 })
      .bindTooltip(el("span", { textContent: stop.name })).addTo(map);
  }
  routeBounds = stops.map((s) => [s.lat, s.lon]);
  map.fitBounds(routeBounds, { padding: [20, 20] });
  wholeRoute.addTo(map);
  routeDrawn = true;
}

function busIcon(bus) {
  const label = el("div", { className: bus.seen_ts ? "bus" : "bus estimated" },
    el("i", { className: `dot ${bus.state}` }), shortLateness(bus.delay));
  label.style.width = "46px";
  label.style.height = "24px";
  return L.divIcon({ html: label, className: "", iconSize: [46, 24] });
}

function describe(bus) {
  return `${lateness(bus.delay)}, towards ${bus.towards}\nNext: ${bus.next_stop} at ${clock(bus.next_ts)}\n`
    + (bus.seen_ts ? `Seen here at ${clock(bus.seen_ts)}` : "Position estimated");
}

function showBuses(live) {
  const seen = new Set();
  for (const bus of live.buses) {
    seen.add(bus.id);
    let marker = markers.get(bus.id);
    if (!marker) {
      marker = L.marker([bus.lat, bus.lon], { icon: busIcon(bus), riseOnHover: true }).addTo(map);
      marker.bindTooltip("", { direction: "top", offset: [0, -10] });
      markers.set(bus.id, marker);
    }
    marker.setLatLng([bus.lat, bus.lon]).setIcon(busIcon(bus));
    const text = el("span", { textContent: describe(bus) });
    text.style.whiteSpace = "pre";
    marker.setTooltipContent(text);
  }
  for (const [id, marker] of markers) {
    if (!seen.has(id)) { marker.remove(); markers.delete(id); }
  }

  const count = live.buses.length;
  $("bus-count").textContent = live.stale ? "Buses now" : `${count} ${count === 1 ? "bus" : "buses"} on the road`;
  const focused = document.activeElement?.dataset?.bus;
  $("buses").replaceChildren(...live.buses.map((bus) => {
    const button = el("button", { type: "button", onclick: () => map.setView([bus.lat, bus.lon], 15) },
      el("span", { textContent: `Towards ${bus.towards}` }),
      el("span", { className: "when" }, el("i", { className: `dot ${bus.state}` }), lateness(bus.delay)),
      el("small", { textContent: bus.next_stop }),
      el("small", { className: "when", textContent: clock(bus.next_ts) }));
    button.dataset.bus = bus.id;
    return el("li", {}, button);
  }));
  if (focused) document.querySelector(`[data-bus="${CSS.escape(focused)}"]`)?.focus();
  if (!count) {
    $("buses").append(el("li", { className: "empty", textContent: live.stale
      ? "Start the collector to see buses here."
      : "No live buses on this route right now." + (live.next
        ? ` The next one is timetabled for ${clock(live.next.ts)}, towards ${live.next.towards}.` : "") }));
  }
  const status = $("freshness");
  status.classList.toggle("problem", live.stale);
  status.textContent = !live.feed_ts ? "No live data yet. Start the collector."
    : live.stale ? `Collector not running. Last data ${age(live.now - live.feed_ts)}.`
      : `Live. Updated ${age(live.now - live.feed_ts)}.`;
}

// --- charts ---
const tip = $("tip");
function hover(node, text) {
  const show = (x, y) => {
    tip.textContent = text;
    tip.hidden = false;
    const box = tip.getBoundingClientRect();
    tip.style.left = `${Math.min(x + 12, innerWidth - box.width - 8)}px`;
    tip.style.top = `${Math.max(8, y - box.height - 12)}px`;
  };
  node.addEventListener("pointermove", (event) => show(event.clientX, event.clientY));
  node.addEventListener("pointerleave", () => { tip.hidden = true; });
}

let W = 560;  // set from the page, so text keeps its size on a phone
const H = 230, LEFT = 40, RIGHT = 8, TOP = 16, BOTTOM = 26;
const serviceHour = (hour) => (hour + 20) % 24;  // the bus day starts at 4am

function frame(target, hours, ticks, label, low, high) {
  W = target.clientWidth || 560;
  const chart = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" });
  const slots = hours.map((h) => serviceHour(h.hour));
  const first = Math.min(...slots), count = Math.max(...slots) - first + 1;
  const step = (W - LEFT - RIGHT) / count;
  const x = (hour) => LEFT + (serviceHour(hour) - first + 0.5) * step;
  const y = (value) => TOP + (high - value) / (high - low) * (H - TOP - BOTTOM);
  for (const tick of ticks) {
    chart.append(svg("line", { x1: LEFT, x2: W - RIGHT, y1: y(tick), y2: y(tick),
      stroke: tick === 0 ? "var(--axis)" : "var(--grid)" }));
    chart.append(svg("text", { x: LEFT - 8, y: y(tick) + 4, "text-anchor": "end" }, label(tick)));
  }
  const every = Math.ceil(24 / step);
  for (let i = 0; i < count; i += every) {
    chart.append(svg("text", { x: LEFT + (i + 0.5) * step, y: H - 6, "text-anchor": "middle" },
      String((first + i + 4) % 24).padStart(2, "0")));
  }
  target.replaceChildren(chart);
  return { chart, x, y, step };
}

function hitArea(chart, x, step, h) {
  const area = svg("rect", { class: "hit", x: x(h.hour) - step / 2, y: TOP, width: step,
    height: H - TOP - BOTTOM });
  hover(area, `${hourLabel(h.hour)} to ${hourLabel((h.hour + 1) % 24)}\n${percent(h.on_time)} on time\n`
    + `Typical delay ${minutes(h.median)}\nMiddle half ${minutes(h.low)} to ${minutes(h.high)}\n`
    + `${h.n.toLocaleString("en-GB")} stop visits`);
  chart.append(area);
}

function delayChart(hours) {
  const high = Math.max(1, ...hours.map((h) => h.high / 60));
  const low = Math.min(0, ...hours.map((h) => h.low / 60));
  const gap = [1, 2, 5, 10, 20, 50].find((g) => (high - low) / g <= 6) || 100;
  const ticks = [];
  for (let t = Math.floor(low / gap) * gap; t <= Math.ceil(high / gap) * gap; t += gap) ticks.push(t);
  const { chart, x, y, step } = frame($("delay-chart"), hours, ticks,
    (t) => String(t).replace("-", "\u2212"), ticks[0], ticks.at(-1));
  chart.setAttribute("aria-label", "Typical minutes late for each hour. Figures are in the table below.");
  for (const h of hours) {
    chart.append(svg("line", { x1: x(h.hour), x2: x(h.hour), y1: y(h.low / 60), y2: y(h.high / 60),
      stroke: "var(--series-soft)", "stroke-width": 6 }));
    chart.append(svg("circle", { cx: x(h.hour), cy: y(h.median / 60), r: 5, fill: "var(--series)",
      stroke: "var(--surface)", "stroke-width": 2 }));
    hitArea(chart, x, step, h);
  }
}

function shareChart(hours) {
  const { chart, x, y, step } = frame($("share-chart"), hours, [0, 0.25, 0.5, 0.75, 1], percent, 0, 1);
  chart.setAttribute("aria-label", "Share of buses on time for each hour. Figures are in the table below.");
  const width = Math.min(24, step * 0.6);
  const worst = hours.reduce((a, b) => (b.on_time < a.on_time ? b : a));
  const best = hours.reduce((a, b) => (b.on_time > a.on_time ? b : a));
  for (const h of hours) {
    const left = x(h.hour) - width / 2, top = y(h.on_time), base = y(0);
    const r = Math.min(4, base - top);
    chart.append(svg("path", { fill: "var(--series)",
      d: `M${left},${base}V${top + r}q0,${-r} ${r},${-r}h${width - 2 * r}q${r},0 ${r},${r}V${base}Z` }));
    if (step >= 24 && (h === worst || h === best)) {  // too narrow: labels would hit the next bar
      chart.append(svg("text", { class: "value", x: x(h.hour), y: top - 5, "text-anchor": "middle" },
        percent(h.on_time)));
    }
    hitArea(chart, x, step, h);
  }
}

function table(headings, rows) {
  return el("table", {},
    el("thead", {}, el("tr", {}, ...headings.map((h) => el("th", { scope: "col", textContent: h })))),
    el("tbody", {}, ...rows.map((row) => el("tr", {},
      ...row.map((cell) => el("td", { textContent: cell }))))));
}
const empty = (text) => el("p", { className: "empty", textContent: text });

function tile(value, label) {
  return el("div", { className: "panel tile" }, el("strong", { textContent: value }),
    el("span", { textContent: label }));
}

function showSummary(s) {
  $("route").textContent = s.route;
  document.title = `Route ${s.route} | BrumPulse`;
  const enough = s.visits >= s.needed;
  $("tiles").replaceChildren(
    tile(enough ? percent(s.on_time) : "\u2013", enough ? "of stop visits on time" : "On time: not enough data yet"),
    tile(enough ? minutes(s.median) : "\u2013", enough ? "typical delay" : "Typical delay: not enough data yet"),
    tile(s.visits.toLocaleString("en-GB"), s.since
      ? `stop visits since ${new Date(s.since * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short" })}`
      : "stop visits"),
    tile(s.trips_due ? percent(s.trips_seen / s.trips_due) : "\u2013",
      s.trips_due ? `of trips seen live while recording (${s.trips_seen} of ${s.trips_due})`
        : "Trips seen live: none due yet"));

  const hours = [...s.hours].sort((a, b) => serviceHour(a.hour) - serviceHour(b.hour));
  $("hours-details").hidden = !hours.length;
  if (hours.length) {
    delayChart(hours);
    shareChart(hours);
    $("hours-table").replaceWith(Object.assign(table(
      ["Hour", "Stop visits", "Typical delay", "Middle half", "On time"],
      hours.map((h) => [hourLabel(h.hour), h.n.toLocaleString("en-GB"), minutes(h.median),
        `${minutes(h.low)} to ${minutes(h.high)}`, percent(h.on_time)])), { id: "hours-table" }));
  } else {
    for (const id of ["delay-chart", "share-chart"]) {
      $(id).replaceChildren(empty(`An hour appears here once it has ${s.needed} stop visits.`));
    }
  }

  $("basis").textContent = s.visits
    ? `Delays: ${percent(s.timed / s.visits)} timed from bus locations, the rest from TfWM's last estimate for the stop.`
    : "Delays are timed from bus locations, or from TfWM's last estimate for the stop.";
  $("truth").textContent = !s.accuracy.length ? "" : s.accuracy[0].measured
    ? "Judged against when each bus left, from its locations."
    : "Judged against TfWM's own last estimate, which makes them look better.";
  $("accuracy").replaceChildren(s.accuracy.length
    ? table(["Made", "Forecasts", "TfWM forecast", "Timetable alone"], s.accuracy.map((a) => [
      `${a.horizon} min ahead`, a.n.toLocaleString("en-GB"),
      `${minutes(a.error)}, ${percent(a.within)}`,
      `${minutes(a.timetable_error)}, ${percent(a.timetable_within)}`]))
    : empty(`Fills in once ${s.needed} buses have been followed from forecast to stop.`));

  const { wet, dry } = s.weather;
  $("weather").replaceChildren(wet.n >= s.needed && dry.n >= s.needed
    ? table(["Weather", "Hours", "Stop visits", "Typical delay", "On time"],
      [["Rain", wet], ["Dry", dry]].map(([name, w]) => [name, w.hours,
        w.n.toLocaleString("en-GB"), minutes(w.median), percent(w.on_time)]))
    : empty(wet.n + dry.n ? `Needs ${s.needed} stop visits each in wet and dry hours. So far: ${wet.n} wet, ${dry.n} dry.`
      : "No weather saved yet. Run: python -m brumpulse weather"));
}

// --- keep up to date ---
async function refreshLive() {
  try {
    if (!routeDrawn) await drawRoute();
    showBuses(await getJson("/api/live"));
  } catch (error) {
    $("freshness").classList.add("problem");
    $("freshness").textContent = error instanceof TypeError
      ? "The dashboard has stopped. Run it again, then reload this page." : error.message;
  }
}
let latest = null;
async function refreshSummary() {
  try { showSummary(latest = await getJson("/api/summary")); } catch (error) { console.error(error); }
}
const whenVisible = (work) => () => { if (!document.hidden) work(); };
refreshSummary();
refreshLive();
setInterval(whenVisible(refreshLive), LIVE_MS);
setInterval(whenVisible(refreshSummary), SUMMARY_MS);
addEventListener("resize", () => { if (latest) showSummary(latest); });
document.addEventListener("visibilitychange", whenVisible(refreshLive));
