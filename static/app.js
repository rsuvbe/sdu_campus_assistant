"use strict";

const $ = (sel) => document.querySelector(sel);
const SVG_NS = "http://www.w3.org/2000/svg";
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const icon = (name, cls = "i") => `<svg class="${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;

// Starting points: what you'd read on the door, then how people actually ask.
// Each one is a real question the assistant answers.
// In Russian and Kazakh the questions are asked in that language (US22).
const EXAMPLES = [
  { tag: "D103", text: t("Where is D103?"), label: t("A classroom by its door code") },
  { tag: t("Route"), text: t("From D103 to F204"), label: t("Directions from one room to another"), plain: true },
  { tag: t("Library"), text: t("Is the library open?"), plain: true },
  { tag: "A1", text: t("Hall A1"), label: t("The round hall everyone calls A1") },
  LANG === "kk" ? { tag: "Д217", text: "Кабинет Д217", label: t("Asked in Russian") }
    : LANG === "ru" ? { tag: "F204", text: "F204 қайда?", label: t("Asked in Kazakh") }
    : { tag: "Д217", text: "Кабинет Д217", label: t("Asked in Russian") },
  { tag: "204", text: t("Room 204"), label: t("A number that's in several blocks") },
  { tag: t("Next class"), text: t("Where is my next class?"), plain: true },
];
const EXAMPLES_SHOWN = 4;

// Room labels are part of the drawing, so they only make sense once the plan is
// large enough to read: below LABEL_SCALE the map shows block letters instead.
// The two zoom levels below are absolute (1 = one plan pixel per screen pixel),
// so an answer always lands at the same readable size whatever the floor size.
const LABEL_SCALE = 0.5;
const ROOM_ZOOM = 1.15;
const BLOCK_ZOOM = 0.72;
// Answers come back in about a millisecond; a skeleton only appears when the
// network is slow, so a fast answer never flickers through a loading state.
const LOADING_DELAY = 180;

const LIST_ROWS = 12;
// how close a route is framed: never so far out that its turns can't be read
const ROUTE_MAX_ZOOM = 1.3;
const TRIP_CORNER = 18;     // how round a route's corners are drawn (plan px)
const TRIP_CHEVRON = 64;    // about how far apart its arrowheads are

const state = {
  floors: [],
  context: null,        // what the last answer asked the user to pin down
  floor: null,          // the floor currently drawn
  result: null,         // last room/service answer that has a position
  route: null,          // the walking route on show, drawn on every floor it crosses
  routeDrawn: null,     // the route and floor last drawn, so a repaint doesn't replay its draw-in
  routeFloor: null,
  view: { s: 1, fit: 1, tx: 0, ty: 0 },
  inView: null,         // the block at the centre of the stage
  cover: 0,             // how much of the stage the answers sheet hides (phone)
};

// US25: routes with no stairs, once asked for, stay asked for on this device
const STEP_FREE_KEY = "sdu-step-free";
let stepFree = false;
try { stepFree = localStorage.getItem(STEP_FREE_KEY) === "1"; } catch { /* private mode: off */ }
function setStepFree(on) {
  stepFree = on;
  try { localStorage.setItem(STEP_FREE_KEY, on ? "1" : "0"); } catch { /* kept for this page only */ }
}

const phone = () => matchMedia("(max-width: 1023px)").matches;
// a phone held in the hand: the plan fills the screen and the answers are a sheet over it
const handset = () => matchMedia("(max-width: 767px)").matches;
const smooth = () => (matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");

/* ------------------------------------------------------------ API */
// A failed answer carries the server's own sentence when it has one (US28), so
// the card says what happened in words, not "500 Internal Server Error".
async function api(path, options) {
  const res = await fetch(path, options);
  if (res.status === 401) { window.location.replace("/login"); throw new Error("signed out"); }
  if (!res.ok) {
    let said = "";
    try {
      const { detail } = await res.json();
      said = typeof detail === "string" ? detail : detail?.message || "";
    } catch { /* not JSON: a proxy's page */ }
    const err = new Error(said || `${res.status} ${res.statusText}`);
    err.said = Boolean(said);
    throw err;
  }
  return res.json();
}

// What a card says when a request failed: the server's sentence, or the connection.
function failure(err, unreached) {
  return err.said
    ? { title: t("The campus server couldn't answer"), summary: err.message }
    : { title: t("Couldn't reach the campus server"), summary: unreached };
}

/* ------------------------------------------------------------ bar and services */
async function loadHeader() {
  try {
    const { user } = await api("/api/auth/me");
    const visitor = user.role === "visitor";
    const who = $("#account-who");
    $("#account").hidden = false;
    // a visitor carries a visitor pass; an account holder, their name
    // on a phone the pass is just "Visitor", the second word stays for screen readers
    if (visitor) who.innerHTML = `${esc(t("Visitor"))}<span class="pass-word"> ${esc(t("pass"))}</span>`;
    else who.textContent = user.full_name || user.student_id;
    who.classList.toggle("pass", visitor);
    who.title = visitor ? t("Looking around without an account") : user.email;
    $("#signout-label").textContent = visitor ? t("Sign in") : t("Sign out");
    // an account holder's bar is the same as on every other page: the profile, where signing
    // out also is; the name and the sign-out button stay for a visitor, whose only way in it is
    who.hidden = !visitor;
    $("#signout").hidden = !visitor;
    // the profile: a tab on a phone (#profile-link), an icon by the account on a laptop
    const news = !visitor && user.reports_unread > 0;   // US27: a dot when a report moved on since it last looked
    document.querySelectorAll("[data-profile]").forEach((link) => {
      link.hidden = visitor;   // a visitor has no account, so no profile
      link.classList.toggle("has-news", news);
      link.setAttribute("aria-label", news ? t("Your profile: an answer to your report") : t("Your profile"));
      link.title = news ? t("An answer to your report is on your profile") : t("Your profile");
    });
    $("#timetable-link").hidden = visitor; // nor a timetable
    $("#signout").setAttribute("aria-label", visitor ? t("Sign in with an SDU account") : t("Sign out"));
    $("#signout").title = visitor ? t("You're looking around as a visitor") : t("Signed in as {name}", { name: user.full_name || user.email });
    state.account = !visitor;
    if (!visitor) loadMine();
  } catch { /* the 401 above already redirected */ }

  try {
    const s = await api("/api/stats");
    $("#stats-line").textContent = tn(s.rooms, "SDU University · {n} room on 3 floors", "SDU University · {n} rooms on 3 floors");
  } catch { /* keep default copy */ }

  loadServices();
}

/* The services page: every service by category, where it is and whether it is
   open now. A category chip narrows the list; a row asks about that service, so
   its room lights up on the plan and its card comes up in the answers. */
async function loadServices() {
  const box = $("#services");
  let services;
  try {
    services = await api("/api/services");
  } catch (err) {
    // the list is optional, the assistant still works: it says why the list is empty (US28)
    $("#dir-summary").textContent = "";
    box.innerHTML = `<p class="dir-error" role="alert">${icon("alert")}<span>${esc(err.said ? err.message
      : t("Couldn't load the services ({error}). Reload the page to try again.", { error: err.message }))}</span></p>`;
    return;
  }
  const open = services.filter((svc) => svc.open_now === true).length;
  $("#dir-summary").innerHTML = open
    ? `<i class="lamp open" aria-hidden="true"></i><span>${esc(tn(open, "{n} open now", "{n} open now"))}</span>`
    : esc(t("All closed right now"));

  const groups = [];
  services.forEach((svc) => {
    let g = groups.find((x) => x.key === svc.group);
    if (!g) groups.push(g = { key: svc.group, label: svc.group_label, items: [] });
    g.items.push(svc);
  });
  box.innerHTML = groups.map((g) => `
    <section class="dir-group" data-group="${esc(g.key)}" aria-labelledby="grp-${esc(g.key)}">
      <h3 class="dir-group-title" id="grp-${esc(g.key)}">${esc(g.label)}<span>${g.items.length}</span></h3>
      <ul class="dir-list">${g.items.map(serviceRow).join("")}</ul>
    </section>`).join("");
  box.querySelectorAll("[data-ask]").forEach((b) => b.addEventListener("click", () => ask(b.dataset.ask)));

  const filter = $("#dir-filter");
  const chips = [{ key: "", label: t("All") }, ...groups];
  filter.innerHTML = chips.map((c) =>
    `<button type="button" class="chip" data-group="${esc(c.key)}" aria-pressed="${c.key === ""}">${esc(c.label)}</button>`).join("");
  filter.querySelectorAll(".chip").forEach((chip) => chip.addEventListener("click", () => {
    filter.querySelectorAll(".chip").forEach((c) => c.setAttribute("aria-pressed", String(c === chip)));
    box.querySelectorAll(".dir-group").forEach((sec) => {
      sec.hidden = !!chip.dataset.group && sec.dataset.group !== chip.dataset.group;
    });
  }));
  if (location.hash === "#services") $("#services-page").scrollIntoView({ block: "start" });
}

function serviceRow(svc) {
  const cls = svc.open_now === true ? "open" : svc.open_now === false ? "closed" : "";
  const where = svc.location ? svc.location.text : t("Not on the plans yet");
  const aside = svc.kind === "rooms" ? tn(svc.location.count, "{n} room", "{n} rooms") : shortStatus(svc);
  const status = svc.status;
  // long office names are shown by their short name; the full one is in the tooltip
  return `<li><button type="button" class="dir-row ${cls}${svc.kind === "rooms" ? " rooms" : ""}" data-ask="${esc(svc.ask)}"
      title="${esc(svc.name)}. ${esc(status)}" aria-label="${esc(svc.name)}, ${esc(where)}, ${esc(status)}">
      <i class="lamp ${cls}" aria-hidden="true"></i>
      <span class="dir-text"><b>${esc(svc.short_name || svc.name)}</b><span class="where">${esc(where)}</span></span>
      <span class="state">${esc(aside)}</span></button></li>`;
}

function shortStatus(svc) {
  // the row has room for the closing time only; the lunch break and the rest
  // of the sentence are in the row's tooltip and in the answer
  const time = (svc.status.match(/\d{1,2}:\d{2}/) || [""])[0];
  if (svc.open_now === true) return time ? t("until {time}", { time }) : t("open");
  if (svc.open_now === false) {
    if (!time) return t("closed");
    const day = /tomorrow|завтра|ертең/i.test(svc.status) ? t("tomorrow") : "";
    return day ? t("opens {day} {time}", { day, time }) : t("opens {time}", { time });
  }
  return t("no hours yet");
}

/* ------------------------------------------------------------ the panel's screens */
/* The panel shows one thing at a time, as a map app does: the search with your
   places and the answers ("/"), or the campus directory ("/directory"), each
   beside the same plan. The section links in the bar switch them without
   reloading the plan; the browser's Back goes to the one before. */
function setView(view, push = false) {
  document.body.dataset.view = view;
  document.querySelectorAll(".site-nav [data-view]").forEach((a) => {
    if (a.dataset.view === view) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  const path = view === "directory" ? "/directory" : "/";
  if (push && location.pathname !== path) history.pushState({ view }, "", path);
  const thread = $("#thread");
  if (thread) thread.scrollTop = 0;
}
const viewOfPath = () => (location.pathname === "/directory" ? "directory" : "home");
document.addEventListener("click", (e) => {
  const a = e.target.closest("a[data-view]");
  if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button) return;
  e.preventDefault();
  setView(a.dataset.view, true);
  if (handset() && a.dataset.view === "directory") setSnap("full");
});
window.addEventListener("popstate", () => setView(viewOfPath()));
setView(viewOfPath());

/* ------------------------------------------------------------ conversation */
function renderExamples() {
  const list = $("#examples");
  EXAMPLES.forEach((ex, i) => {
    const li = document.createElement("li");
    if (i >= EXAMPLES_SHOWN) li.className = "more";
    li.innerHTML = `<button type="button" class="dest">
      <span class="tag${ex.plain ? " plain" : ""}">${esc(ex.tag)}</span>
      <span class="what">${esc(ex.label || ex.text)}</span>${icon("right")}</button>`;
    li.querySelector("button").addEventListener("click", () => ask(ex.text));
    list.appendChild(li);
  });
  const more = $("#more-examples");
  more.addEventListener("click", () => {
    const open = !list.classList.contains("open");
    list.classList.toggle("open", open);
    more.setAttribute("aria-expanded", String(open));
    more.textContent = open ? t("Fewer examples") : t("More examples");
  });
}

async function ask(text, record = true) {
  const query = text.trim();
  if (!query) return;
  const log = $("#log");
  if (document.body.dataset.view !== "home") setView("home", true);
  $("#thread").classList.add("asked");
  if (handset()) {
    // the keyboard goes away and the sheet makes room for the plan the answer lands on
    $("#q").blur();
    setSnap("half");
  }
  const go = $("#composer .btn-go");

  // every question opens a turn at the top; earlier answers fold underneath it
  log.querySelectorAll(".turn:not(.past)").forEach((t) => t.classList.add("past"));
  const turn = document.createElement("section");
  turn.className = "turn";
  turn.setAttribute("aria-label", t("Answer to: {query}", { query }));
  const q = document.createElement("p");
  q.className = "q";
  q.innerHTML = `${icon("search")}<span></span>`;
  q.querySelector("span").textContent = query;
  turn.appendChild(q);
  log.prepend(turn);
  bringIntoView(turn);

  // a card-shaped placeholder, only if the answer is slow to come back
  const pending = document.createElement("article");
  pending.className = "answer card loading";
  pending.setAttribute("aria-busy", "true");
  pending.innerHTML = `<div class="card-band"><span class="skel" style="width:6rem"></span></div>
    <div class="card-id"><div class="portrait"></div>
    <div class="id-main"><span class="skel tall" style="width:7rem"></span><span class="skel" style="width:11rem"></span></div></div>
    <span class="visually-hidden">${esc(t("Finding {query}…", { query }))}</span>`;
  const showPending = setTimeout(() => turn.appendChild(pending), LOADING_DELAY);
  go.disabled = true;

  let data;
  try {
    const carried = state.context ? `&context=${encodeURIComponent(state.context)}` : "";
    data = await api(`/api/search?q=${encodeURIComponent(query)}${carried}${record ? "" : "&record=0"}`);
  } catch (err) {
    data = { kind: "error", ...failure(err, t("The request didn't go through ({error}). Check your connection and ask again.", { error: err.message })),
             suggestions: [query] };
  }
  clearTimeout(showPending);
  pending.remove();
  go.disabled = false;

  state.context = data.context ?? null;
  turn.appendChild(renderCard(data));
  bringIntoView(turn);
  showResultOnMap(data);
  if (record && state.account && data.kind !== "error") rememberAsked(query);
}

// The newest turn sits at the top of the answers: on a laptop or in the phone's
// sheet the answers scroll back to it; on a tablet the page brings it up under
// the search field.
function bringIntoView(turn) {
  if (!phone() || handset()) { $("#thread").scrollTo({ top: 0, behavior: smooth() }); return; }
  const top = turn.getBoundingClientRect().top + window.scrollY - $("#composer").offsetHeight - 12;
  window.scrollTo({ top: Math.max(top, 0), behavior: smooth() });
}

function picks(list, cls = "picks") {
  if (!list || !list.length) return "";
  return `<div class="${cls}">${list.map((s) => `<button type="button" class="pick" data-ask="${esc(s)}">${esc(s)}${
    cls === "choices" ? icon("right") : ""}</button>`).join("")}</div>`;
}

// The route in brief, the way the corridor signs read: entrance, wing, door.
// The last sign is the door you want.
function signStrip(route) {
  if (!route || !route.length) return "";
  return `<ol class="signs" aria-label="${esc(t("Route in brief"))}">${route.map((r, i) => {
    const last = i === route.length - 1 && route.length > 1;
    return `<li class="${last ? "dest-sign" : ""}">${icon(r.icon)}<span>${esc(r.text)}</span></li>`;
  }).join("")}</ol>`;
}

function stepsList(steps) {
  if (!steps || !steps.length) return "";
  return `<ol class="steps">${steps.map((s) => LANDMARK.test(s)
    ? `<li class="landmark">${icon("exit")}<span>${esc(capitalise(s.replace(LANDMARK, "")))}</span></li>`
    : `<li><span>${esc(s)}</span></li>`).join("")}</ol>`;
}

// On a card: the route in brief, then a "How do I get there?" action that asks
// for the walk itself, from the main entrance unless another start is picked.
// A question that named its own start ("from D103 to F204") comes with the walk.
function routeBlock(d) {
  const to = d.map?.code;
  if (!to) {
    if (!d.route?.length && !d.steps?.length) return "";
    return `<section class="route" aria-label="${esc(t("How to get there"))}">
      <h4 class="field-label">${esc(t("How to get there"))}</h4>${signStrip(d.route)}${stepsList(d.steps)}</section>`;
  }
  return `<section class="route" aria-label="${esc(t("How to get there"))}">
    <h4 class="field-label">${esc(t("How to get there"))}</h4>
    <div class="trip" data-to="${esc(to)}" data-lang="${esc(d.lang || "")}">${d.directions ? tripBody(d.directions) : `
      ${signStrip(d.route)}
      <button type="button" class="btn-go trip-go" data-directions>${icon("ahead")}${esc(t("How do I get there?"))}</button>`}
    </div></section>`;
}

let tripSeq = 0;
const startLabel = (place) => capitalise(place.label.replace(/^the /, ""));

function tripBody(r, error = null) {
  const id = `from-${++tripSeq}`;
  const value = r ? startLabel(r.from) : "";
  const form = `<form class="trip-from" data-trip-from>
      <label class="field-label" for="${id}">${icon("entrance")}${esc(t("Starting from"))}</label>
      <div class="trip-row">
        <input id="${id}" name="from" list="places" value="${esc(value)}" maxlength="200" autocomplete="off"
          placeholder="${esc(t("Main entrance, or any room"))}" enterkeyhint="go" aria-describedby="${id}-hint">
        <button type="submit" class="btn-line">${esc(t("Go"))}</button>
      </div>
      <p class="trip-hint" id="${id}-hint">${esc(t("Change it to any room, and the route is worked out again from there."))}</p>
      <label class="step-free" for="${id}-sf">
        <input type="checkbox" id="${id}-sf" name="step_free" role="switch"${(r ? r.step_free : stepFree) ? " checked" : ""}>
        <span class="sf-track" aria-hidden="true"></span>
        <span class="sf-text">${icon("lift")}<span><b>${esc(t("Step-free"))}</b> ${esc(t("no stairs, by lift or ramp"))}</span></span>
      </label>
    </form>`;
  if (error) {
    return `${form}<p class="trip-error" role="alert">${icon("alert")}<span><b>${esc(error.title)}.</b> ${esc(error.summary)}</span></p>
      ${picks(error.suggestions)}`;
  }
  if (r.step_free_none) {
    // US25: no way without stairs; say it, and offer the nearest place of the kind that has one
    const alt = r.alternative;
    return `${form}
    <p class="trip-error sf-none" role="alert">${icon("lift")}<span><b>${esc(t("No step-free route"))}.</b> ${esc(r.summary)}</span></p>
    ${alt ? `<div class="sf-alt"><p>${esc(r.steps[1])}</p>
      <button type="button" class="btn-line" data-sf-alt="${esc(alt.ask)}">${icon("ahead")}${esc(t("Show {place} instead", { place: alt.label }))}</button></div>`
      : `<p class="trip-hint">${esc(r.steps[1] || "")}</p>`}`;
  }
  const floors = r.floors.length > 1
    ? `<div class="trip-floors" role="group" aria-label="${esc(t("Show a floor of the route"))}">${r.floors.map((f, i) =>
        `${i ? icon("right", "i sep") : ""}<button type="button" class="chip" data-route-floor="${f}">${esc(t("Floor {n}", { n: f }))}</button>`).join("")}</div>`
    : "";
  const steps = r.steps.map((s, i) => {
    const f = r.step_floors?.[i];
    return `<li${f != null ? ` data-floor="${f}"` : ""}><span>${esc(s)}</span></li>`;
  }).join("");
  return `${form}
    <p class="trip-sum">${esc(r.summary)}</p>
    ${signStrip(r.signs)}
    ${floors}
    <ol class="steps trip-steps" aria-label="${esc(t("Step by step"))}">${steps}</ol>
    ${r.alternatives?.length ? `<div class="trip-alts"><h4 class="field-label">${esc(t("Other ways"))}</h4>${r.alternatives.map((a) =>
      `<button type="button" class="chip" data-via="${esc(a.via)}">${icon("exit")}${esc(a.label)}<span class="alt-len">${
        esc(a.longer >= 10 ? t("{n}% longer", { n: a.longer }) : t("about as long"))}</span></button>`).join("")}</div>` : ""}
    ${note(r.note)}`;
}

// Fill a card's route from the server: on the first press, and every time the
// start is changed (the old route is replaced, on the card and on the plan).
async function loadTrip(card, d, from, via = null) {
  const trip = card.querySelector(".trip");
  trip.setAttribute("aria-busy", "true");
  let r;
  try {
    const q = `to=${encodeURIComponent(trip.dataset.to)}${from ? `&from=${encodeURIComponent(from)}` : ""}${
      via ? `&via=${encodeURIComponent(via)}` : ""}${trip.dataset.lang ? `&lang=${encodeURIComponent(trip.dataset.lang)}` : ""}${
      stepFree ? "&step_free=1" : ""}`;
    r = await api(`/api/route?${q}`);
  } catch (err) {
    r = { kind: "route_error", ...failure(err, t("The request didn't go through ({error}). Check your connection and try again.", { error: err.message })),
          suggestions: [] };
  }
  trip.removeAttribute("aria-busy");
  if (r.kind === "route_error") {
    trip.innerHTML = tripBody(null, r);
    trip.querySelector("input").value = from || "";
  } else if (r.step_free_none) {
    // the room stays lit on the plan; no line is drawn, since there is no such way
    d.directions = null;
    trip.innerHTML = tripBody(r);
    state.route = null;
    state.result = d;
    if (d.map) openFloor(d.map.floor, { focus: d.map });
  } else {
    d.directions = r;
    trip.innerHTML = tripBody(r);
    showRoute(r, undefined, d);
  }
  wireTrip(card, d);
  return r;
}

function wireTrip(card, d) {
  const trip = card.querySelector(".trip");
  if (!trip) return;
  const go = trip.querySelector("[data-directions]");
  if (go) go.addEventListener("click", async () => {
    go.disabled = true;
    await loadTrip(card, d, d.start || null);
    trip.querySelector(".trip-steps")?.scrollIntoView({ block: "nearest", behavior: smooth() });
  });
  const form = trip.querySelector("[data-trip-from]");
  if (form) form.addEventListener("submit", (e) => {
    e.preventDefault();
    const value = form.from.value.trim();
    form.from.blur();
    loadTrip(card, d, value || null);
  });
  trip.querySelectorAll("[data-ask]").forEach((b) => b.addEventListener("click", () => loadTrip(card, d, b.dataset.ask)));
  // US25: the switch works the route out again, with or without stairs, from the same start
  const sf = trip.querySelector('input[name="step_free"]');
  if (sf) sf.addEventListener("change", () => {
    setStepFree(sf.checked);
    loadTrip(card, d, trip.querySelector("[data-trip-from] input[name=from]")?.value.trim() || null);
  });
  trip.querySelectorAll("[data-sf-alt]").forEach((b) => b.addEventListener("click", () => ask(b.dataset.sfAlt)));
  // another way to a building of the grounds: out by another door, from the same start
  trip.querySelectorAll("[data-via]").forEach((b) => b.addEventListener("click", () =>
    loadTrip(card, d, trip.querySelector("[data-trip-from] input")?.value.trim() || null, b.dataset.via)));
  trip.querySelectorAll("[data-route-floor]").forEach((b) => b.addEventListener("click", () => {
    if (d.directions) showRoute(d.directions, Number(b.dataset.routeFloor), d);
  }));
  trip.querySelectorAll(".trip-steps li[data-floor]").forEach((li) => li.addEventListener("click", () => {
    if (d.directions && Number(li.dataset.floor) !== state.floor?.floor) showRoute(d.directions, Number(li.dataset.floor), d);
  }));
  markRouteFloor(trip);
}

// The start can be any room, a named place or an entrance: the field offers them all.
function fillPlaces() {
  const list = $("#places");
  if (!list || !state.floors.length) return;
  const seen = new Set();
  const opts = [];
  const add = (value, label) => {
    if (seen.has(value)) return;
    seen.add(value);
    opts.push(`<option value="${esc(value)}"${label && label !== value ? ` label="${esc(label)}"` : ""}></option>`);
  };
  add(t("Main entrance"));
  state.floors.forEach((f) => f.landmarks.filter((lm) => lm.type === "exit" && !/main entrance/.test(lm.en || lm.name))
    .forEach((lm) => add(capitalise(lm.en || lm.name), capitalise(lm.name))));
  state.floors.forEach((f) => f.rooms.forEach((r) => add(r.ask || r.code,
    t("{room} · Floor {floor}, Block {block}", { room: r.label, floor: f.floor, block: r.block }))));
  (state.grounds?.buildings || []).forEach((b) => add(b.ask, b.sub ? `${b.label} · ${b.sub}` : b.label));
  list.innerHTML = opts.join("");
}

// Opening hours as a timetable: consecutive days with the same times share a
// line ("Mon–Fri 08:30–17:30, lunch 12:30–13:30"), the way a door sign prints them.
const SHORT_DAY = { Monday: t("Mon"), Tuesday: t("Tue"), Wednesday: t("Wed"), Thursday: t("Thu"), Friday: t("Fri"), Saturday: t("Sat"), Sunday: t("Sun") };
const WEEK = Object.keys(SHORT_DAY);
// "Landmark:" opens the landmark step, in the language of the answer
const LANDMARK = /^(?:Landmark|Ориентир|Бағдар):\s*/;
function hoursLine(hours) {
  if (!hours || !hours.length) return "";
  const runs = [];
  hours.forEach((h) => {
    const key = `${h.open}|${h.close}|${h.break || ""}`;
    const last = runs[runs.length - 1];
    if (last && last.key === key && WEEK.indexOf(h.day) === WEEK.indexOf(last.to) + 1) last.to = h.day;
    else runs.push({ key, from: h.day, to: h.day, h });
  });
  const rows = runs.map((r) => {
    const days = r.from === r.to ? SHORT_DAY[r.from] : `${SHORT_DAY[r.from]}–${SHORT_DAY[r.to]}`;
    return `<li><span class="days">${days}</span><span class="times">${esc(r.h.open)}–${esc(r.h.close)}</span>${
      r.h.break ? `<span class="brk">${esc(t("lunch {time}", { time: r.h.break }))}</span>` : ""}</li>`;
  });
  // say which weekend days are closed, if any
  const covered = new Set(hours.map((h) => h.day));
  const shut = ["Saturday", "Sunday"].filter((d) => !covered.has(d)).map((d) => SHORT_DAY[d]);
  if (shut.length) rows.push(`<li class="off"><span class="days">${shut.join("–")}</span><span class="times">${esc(t("closed"))}</span></li>`);
  return `<div class="hours"><h4 class="field-label">${icon("clock")}${esc(t("Opening hours"))}</h4><ul>${rows.join("")}</ul></div>`;
}

const capitalise = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const note = (text) => (text ? `<p class="note">${icon("info")}<span>${esc(text)}</span></p>` : "");
const shortName = (name) => name.replace(/^[^—]*\b[A-I]\b[^—]* — /, "");
const faculty = (name) => (/ — /.test(name) ? shortName(name) : "");

// The card's labelled fields: one row per fact, nothing ranked by boxes.
function fields(list) {
  const rows = list.filter((f) => f && f.value !== "" && f.value != null);
  if (!rows.length) return "";
  // short fields pair up; an odd one out takes the whole row
  const short = rows.filter((f) => !f.wide);
  if (short.length % 2) short[short.length - 1].wide = true;
  return `<dl class="fields">${rows.map((f) => `<div class="${f.wide ? "wide" : ""}"><dt>${esc(f.label)}</dt><dd>${f.html ?? esc(f.value)}</dd></div>`).join("")}</dl>`;
}

function landmarkOf(d) {
  if (d.map?.landmark?.name) return capitalise(d.map.landmark.name);
  const step = (d.steps || []).find((s) => LANDMARK.test(s));
  return step ? capitalise(step.replace(LANDMARK, "")).replace(/ —.*$/, "") : "";
}

/* The portrait: where an ID card has its photo, the destination card has the
   room's own corner of the floor plan, the room lit. Drawn from the same
   geometry as the big plan. */
function portrait(d) {
  const m = d.map;
  const floor = m && state.floors.find((f) => f.floor === m.floor);
  if (!floor) return `<div class="portrait empty" aria-hidden="true">${icon("pin")}</div>`;
  const code = m.code || m.room_number;
  const room = floor.rooms.find((r) => r.code === code);
  let x0 = m.x - 30, x1 = m.x + 30, y0 = m.y - 30, y1 = m.y + 30;
  if (room?.kind === "circle") { x0 = room.cx - room.r; x1 = room.cx + room.r; y0 = room.cy - room.r; y1 = room.cy + room.r; }
  else if (room?.points) {
    const xs = room.points.map((p) => p[0]), ys = room.points.map((p) => p[1]);
    x0 = Math.min(...xs); x1 = Math.max(...xs); y0 = Math.min(...ys); y1 = Math.max(...ys);
  }
  const w = Math.max(250, (x1 - x0) * 2.1, ((y1 - y0) * 1.9) / 1.2);
  const h = w * 1.2;
  const vx = (x0 + x1) / 2 - w / 2, vy = (y0 + y1) / 2 - h / 2;
  const inBox = (x, y, pad = 120) => x > vx - pad && x < vx + w + pad && y > vy - pad && y < vy + h + pad;
  const pts = (p) => p.map((q) => `${q[0]},${q[1]}`).join(" ");
  const near = new Set((m.highlights || []).map((hl) => hl.room_number));
  const shapes = floor.rooms.filter((r) => inBox(r.x ?? r.cx, r.y ?? r.cy, 260)).map((r) => {
    const cls = r.code === code ? "tgt" : near.has(r.code) ? "near" : "";
    return r.kind === "circle"
      ? `<circle class="${cls}" cx="${r.cx}" cy="${r.cy}" r="${r.r}"/>`
      : `<polygon class="${cls}" points="${pts(r.points)}"/>`;
  }).join("");
  const exits = floor.landmarks.filter((lm) => lm.type === "exit" && inBox(lm.x, lm.y, 0))
    .map((lm) => `<rect class="ex" x="${lm.x - 11}" y="${lm.y - 11}" width="22" height="22" rx="2"/>`).join("");
  return `<figure class="portrait">
    <svg viewBox="${vx} ${vy} ${w} ${h}" role="img" aria-label="${esc(t("{room} on the floor {floor} plan", { room: m.room_number, floor: m.floor }))}">
      <g class="p-slab">${floor.areas.map((a) => `<polygon points="${pts(a.points)}"/>`).join("")}</g>
      <g class="p-hall">${floor.circulation.map((c) => `<polygon points="${pts(c.points)}"/>`).join("")}</g>
      <g class="p-rooms">${shapes}</g>${exits}
    </svg>
    <figcaption>${esc(t("Floor {n}", { n: m.floor }))}</figcaption>
  </figure>`;
}

// What a room is being shown for: the asker's next class (US18), an event (US19).
// A card that already has the title as its headline leaves it out of the occasion.
function occasion(d, withTitle = true) {
  const o = d.occasion;
  return o ? `<div class="occasion">
    <span class="field-label">${esc(o.label)}</span>
    ${withTitle ? `<p class="occasion-title">${esc(o.title)}</p>` : ""}
    <p class="occasion-when">${icon("clock")}${esc(o.when)}</p>
    ${o.aside ? `<p class="occasion-aside">${esc(o.aside)}</p>` : ""}
  </div>` : "";
}

function foot(d, withMapLink, again = t("Show the route again")) {
  return `<footer class="answer-foot" title="${esc(t("Answered in {ms} ms", { ms: d.elapsed_ms ?? "–" }))}">${
    withMapLink ? `<button type="button" class="btn-line" data-refocus>${icon("pin")}${esc(t("Show on plan"))}</button>` : ""}
    ${starButton(d)}
    ${reportButton(d)}
    <button type="button" class="btn-text" data-expand>${esc(again)}${icon("down")}</button></footer>`;
}

/* ------------------------------------------------------------ US27: report a wrong location */
// What a card's report is about: the service it shows, or its room. Anyone may send one.
function reportTarget(d) {
  if (d.kind === "service" && d.service?.service_id) return { kind: "service", target: d.service.service_id };
  if (d.kind === "room" && d.map?.code && !d.map.site) return { kind: "room", target: d.map.code };
  // a building of the grounds or a spot like the Wi-Fi Zone is a place on the map too (US27)
  if (d.kind === "site" && (d.building?.code || d.map?.code)) return { kind: "place", target: d.building?.code || d.map.code };
  return null;
}

function reportButton(d) {
  if (!reportTarget(d)) return "";
  return `<button type="button" class="btn-text report-btn" data-report aria-expanded="false">${icon("flag")}<span>${
    esc(t("Wrong location?"))}</span></button>`;
}

let reportSeq = 0;
function openReport(card, d, button) {
  let box = card.querySelector(".report");
  if (box) { box.querySelector("textarea")?.focus(); return; }
  const id = `report-${++reportSeq}`;
  box = document.createElement("form");
  box.className = "report";
  box.noValidate = true;
  box.setAttribute("aria-labelledby", `${id}-title`);
  box.innerHTML = `<h4 class="field-label" id="${id}-title">${icon("flag")}${esc(t("Report a wrong location"))}</h4>
    <label for="${id}" class="report-lead">${esc(t("What is wrong? Say where {place} really is, or what you found there.", { place: d.title }))}</label>
    <textarea id="${id}" name="comment" rows="3" maxlength="1000" required
      placeholder="${esc(t("For example: it is one floor up, next to the stairs"))}"></textarea>
    <p class="report-msg" role="alert" hidden></p>
    <div class="report-row">
      <button type="submit" class="btn-go">${esc(t("Send report"))}</button>
      <button type="button" class="btn-line" data-report-cancel>${esc(t("Cancel"))}</button>
    </div>`;
  card.querySelector(".answer-foot").after(box);
  button.setAttribute("aria-expanded", "true");
  const area = box.querySelector("textarea");
  const msg = box.querySelector(".report-msg");
  const close = () => { box.remove(); button.setAttribute("aria-expanded", "false"); button.focus(); };
  box.querySelector("[data-report-cancel]").addEventListener("click", close);
  area.addEventListener("input", () => { msg.hidden = true; area.removeAttribute("aria-invalid"); });
  box.addEventListener("submit", async (e) => {
    e.preventDefault();
    const comment = area.value.trim();
    if (!comment) {
      // an empty report is never sent (US27): the form asks for the comment
      msg.textContent = t("Write what is wrong: where it really is, or what you saw.");
      msg.hidden = false;
      area.setAttribute("aria-invalid", "true");
      area.focus();
      return;
    }
    const send = box.querySelector('button[type="submit"]');
    send.disabled = true;
    try {
      const res = await fetch("/api/reports", { method: "POST", headers: { "Content-Type": "application/json" },
                                                body: JSON.stringify({ ...reportTarget(d), comment }) });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const said = data.detail;
        throw Object.assign(new Error(typeof said === "string" ? said : said?.message || `${res.status}`), { said: Boolean(said) });
      }
      box.innerHTML = `<p class="report-done" role="status">${icon("check")}<span>${esc(data.message)}${
        data.follow ? ` <a href="${esc(data.follow)}">${esc(data.follow_label)}</a>` : ""}</span></p>`;
      button.remove();
    } catch (err) {
      msg.textContent = err.said ? err.message : t("Couldn't send the report ({error}). Try again.", { error: err.message });
      msg.hidden = false;
      send.disabled = false;
    }
  });
  area.focus();
}

function renderCard(d) {
  const card = document.createElement("article");
  card.className = "answer";

  if (d.kind === "room") {
    const r = d.room;
    const named = r.room_number.length > 5;
    card.classList.add("card");
    card.innerHTML = `
      <header class="card-band"><span class="band-where">${esc(t("Floor {floor} · Block {block}", { floor: r.floor_number, block: r.building_id }))}</span></header>
      ${occasion(d)}
      <div class="card-id">
        ${portrait(d)}
        <div class="id-main">
          <h3 class="code${named ? " named" : ""}">${esc(r.room_number)}</h3>
          ${r.facts.length ? `<p class="id-sub">${esc(r.facts.join(" · "))}</p>` : ""}
        </div>
      </div>
      ${fields([
        { label: t("Faculty"), value: faculty(r.building_name), wide: true },
        { label: t("Landmark"), value: landmarkOf(d), wide: true },
      ])}
      ${routeBlock(d)}
      ${note(d.note)}
      ${picks(d.suggestions)}
      ${foot(d, !!d.map)}`;
  } else if (d.kind === "list") {
    // every room with that purpose: a short directory, closest match first
    // places that share a name ("Study Space 2", "Restroom, Block D") are listed by
    // that name in full, with where each is and whether it is open under it
    const rows = d.results.map((r, i) => `
      <li${i >= LIST_ROWS ? ' class="more"' : ""}>${d.several ? `<button type="button" class="hit named" data-ask="${esc(r.ask)}">
        <span class="name"><b>${esc(r.room_number)}</b>
          <span class="sub">${r.status ? `<span class="${r.open === true ? "open" : ""}">${esc(r.status)}</span> · ` : ""}${esc(t("Floor {floor} · Block {block}", { floor: r.floor_number, block: r.building_id }))}</span></span>${icon("right")}</button>`
      : `<button type="button" class="hit" data-ask="${esc(r.ask)}">
        <span class="tag">${esc(r.room_number)}</span>
        <span class="what">${esc(r.purpose || "")}</span>
        <span class="loc">${esc(t("Floor {floor} · Block {block}", { floor: r.floor_number, block: r.building_id }))}</span>${icon("right")}</button>`}</li>`).join("");
    card.classList.add("listing");
    card.innerHTML = `
      <header class="listing-head">
        <h3>${esc(d.title)}</h3>
        <p>${esc(d.summary)}</p>
      </header>
      <ul class="hits">${rows}</ul>
      ${d.results.length > LIST_ROWS ? `<button type="button" class="btn-line" data-more>${esc(t("Show all {n}", { n: d.results.length }))}</button>` : ""}
      ${foot(d, !!d.map)}`;
    const more = card.querySelector("[data-more]");
    if (more) more.addEventListener("click", () => { card.querySelector(".hits").classList.add("open"); more.remove(); });
  } else if (d.kind === "block") {
    const b = d.block;
    card.classList.add("card");
    card.innerHTML = `
      <header class="card-band"><span class="band-where">${esc(b.floors.length > 1
        ? t("Block {block} · Floors {floors}", { block: b.building_id, floors: b.floors.join("–") })
        : t("Block {block} · Floor {floors}", { block: b.building_id, floors: b.floors.join("–") }))}</span></header>
      <div class="card-id">
        ${portrait(d)}
        <div class="id-main">
          <h3 class="code">${esc(b.building_id)}</h3>
          <p class="id-sub">${esc(shortName(b.name))}</p>
        </div>
      </div>
      ${occasion(d)}
      ${d.occasion ? `<p class="lede">${esc(d.summary)}</p>` : ""}
      ${fields([
        { label: t("Rooms"), value: b.rooms },
        { label: t("Floors"), value: b.floors.join(", ") },
        { label: t("Landmark"), value: landmarkOf(d), wide: true },
      ])}
      ${routeBlock(d)}
      ${d.suggestions?.length ? `<h4 class="field-label picks-label">${esc(t("Rooms you'll find here"))}</h4>${picks(d.suggestions)}` : ""}
      ${foot(d, !!d.map)}`;
  } else if (d.kind === "service") {
    const s = d.service;
    const cls = s.open_now === true ? "open" : s.open_now === false ? "closed" : "";
    const r = d.room;
    // a long official name goes under the headline; the headline carries the short one
    const head = d.title.length > 22 && s.short_name ? s.short_name : d.title;
    card.classList.add("card");
    card.innerHTML = `
      <header class="card-band"><span class="band-where">${esc(r ? t("Floor {floor} · Block {block}", { floor: r.floor_number, block: r.building_id }) : t("Not on the plans yet"))}</span></header>
      <div class="card-id">
        ${portrait(d)}
        <div class="id-main">
          <h3 class="code named">${esc(head)}</h3>
          ${head !== d.title ? `<p class="id-sub">${esc(d.title)}</p>` : ""}
          <p class="status ${cls}"><i class="lamp" aria-hidden="true"></i>${esc(s.status)}</p>
        </div>
      </div>
      ${fields(r ? [
        { label: t("Block"), value: r.building_id },
        { label: t("Floor"), value: r.floor_number },
        { label: t("Room"), value: r.room_number !== d.title ? r.room_number : "" },
        { label: t("Landmark"), value: landmarkOf(d), wide: true },
      ] : [])}
      ${hoursLine(s.hours)}
      ${s.notes ? `<p class="extra">${icon("info")}<span>${esc(s.notes)}</span></p>` : ""}
      ${d.map ? routeBlock(d)
              : `<p class="lede">${esc(t("Its exact room isn't on the digitised plans yet, so there's no route to show."))}</p>`}
      ${note(d.note)}
      ${picks(d.suggestions)}
      ${foot(d, !!d.map)}`;
  } else if (d.kind === "ambiguous") {
    // the assistant asks back: each choice is one tap away
    card.classList.add("prompt");
    card.innerHTML = `
      <header class="prompt-head">${icon("question")}<h3>${esc(d.title)}</h3></header>
      <p class="lede">${esc(d.summary)}</p>
      ${picks(d.suggestions, "choices")}`;
  } else if (d.kind === "event") {
    // an event held somewhere the plans don't show: the event is the card
    card.classList.add("prompt", "is-event");
    card.innerHTML = `
      <header class="prompt-head">${icon("clock")}<h3>${esc(d.title)}</h3></header>
      ${occasion(d, false)}
      <p class="lede">${esc(d.summary)}</p>
      ${d.map ? routeBlock(d) : ""}
      ${foot(d, !!d.map, t("Show the event again"))}`;
  } else if (d.kind === "site") {
    // a building of the grounds, apart from the main one: shown on the Campus view
    const b = d.building;
    card.classList.add("card");
    card.innerHTML = `
      <header class="card-band"><span class="band-where">${esc(b.code === "WIFI-ZONE" ? t("Floor {floor} · Block {block}", { floor: 1, block: "C" }) : t("Campus grounds"))}</span></header>
      <div class="card-id site-id">
        <div class="id-main">
          <h3 class="code named">${esc(d.title)}</h3>
          ${b.hall || b.sub ? `<p class="id-sub">${esc(b.hall ? t("In {place}", { place: b.label }) : capitalise(b.sub))}</p>` : ""}
        </div>
      </div>
      <p class="lede">${esc(d.summary)}</p>
      ${routeBlock(d)}
      ${foot(d, true)}`;
  } else {
    const isError = d.kind === "error";
    card.classList.add("prompt", isError ? "is-error" : "is-miss");
    card.innerHTML = `
      <header class="prompt-head">${icon(isError ? "alert" : "question")}<h3>${esc(d.title)}</h3></header>
      <p class="lede">${esc(d.summary)}</p>
      ${d.link ? `<a class="btn-go prompt-link" href="${esc(d.link.href)}">${esc(d.link.label)}</a>` : ""}
      ${d.suggestions?.length ? `<h4 class="field-label picks-label">${esc(isError ? t("Ask again") : t("Try one of these"))}</h4>` : ""}
      ${picks(d.suggestions)}`;
  }

  card.querySelectorAll("[data-ask]").forEach((b) => b.addEventListener("click", () => ask(b.dataset.ask)));
  const star = card.querySelector("[data-star]");
  if (star) star.addEventListener("click", () => toggleStar(star.dataset.star, star));
  const report = card.querySelector("[data-report]");
  if (report) report.addEventListener("click", () => openReport(card, d, report));
  const refocus = card.querySelector("[data-refocus]");
  if (refocus) refocus.addEventListener("click", () => {
    if (handset()) setSnap("peek");
    else if (phone()) $("#map").scrollIntoView({ block: "start", behavior: smooth() });
    showResultOnMap(d);
  });
  const expand = card.querySelector("[data-expand]");
  if (expand) expand.addEventListener("click", () => {
    card.closest(".turn").classList.remove("past");
    showResultOnMap(d);
  });
  wireTrip(card, d);
  card.sduAnswer = d;
  // a door out pressed before this question: the route starts there
  if (state.pendingStart && card.querySelector(".trip")) {
    const from = state.pendingStart;
    clearPendingStart();
    loadTrip(card, d, from);
  }
  return card;
}

/* ------------------------------------------------------------ a door out as the start */
// Pressing a door out on the plan starts a route from it: to the place on screen when
// there is one, otherwise to the next place asked for.
function startFromExit(lm) {
  const from = lm.en || lm.name;
  const card = document.querySelector("#log .turn:not(.past) article.answer");
  if (card?.sduAnswer && card.querySelector(".trip")) {
    loadTrip(card, card.sduAnswer, from);
    return;
  }
  state.pendingStart = from;
  const q = $("#q");
  if (!q.dataset.placeholder) q.dataset.placeholder = q.placeholder;
  q.placeholder = t("Where to from {exit}?", { exit: lm.name });
  showStageMsg(t("Starting from {exit}. Now ask where to.", { exit: lm.name }));
  if (handset()) setSnap("half");
  q.focus();
}

function clearPendingStart() {
  state.pendingStart = null;
  const q = $("#q");
  if (q.dataset.placeholder) { q.placeholder = q.dataset.placeholder; delete q.dataset.placeholder; }
}


/* ------------------------------------------------------------ US23: your places */
// An account's starred rooms and recent questions, kept on the server with the
// account; a visitor has neither, and nothing of theirs is sent to be kept.
const mine = { favourites: [], history: [] };

async function loadMine() {
  try {
    const [fav, hist] = await Promise.all([api("/api/favourites"), api("/api/history")]);
    mine.favourites = fav.favourites;
    mine.history = hist.history;
  } catch { return; }
  renderMine();
  syncStars();
}

function renderMine() {
  const box = $("#mine");
  if (!box) return;
  const favs = mine.favourites, hist = mine.history;
  box.hidden = !state.account || (!favs.length && !hist.length);
  $("#mine-starred").hidden = !favs.length;
  $("#mine-starred-list").innerHTML = favs.map((f) => `<li class="fav">
      <button type="button" class="chip fav-go" data-ask="${esc(f.ask)}" title="${esc(f.where)}">${icon("star", "i star-on")}<span>${esc(f.label)}</span></button>
      <button type="button" class="fav-x" data-unstar="${esc(f.code)}" aria-label="${esc(t("Unstar {room}", { room: f.label }))}" title="${esc(t("Unstar {room}", { room: f.label }))}">${icon("close")}</button>
    </li>`).join("");
  $("#mine-recent").hidden = !hist.length;
  $("#mine-recent-list").innerHTML = hist.map((h) => `<li><button type="button" class="recent" data-ask="${esc(h.query)}">${icon("clock")}<span>${esc(h.query)}</span></button></li>`).join("");
  box.querySelectorAll("[data-ask]").forEach((b) => b.addEventListener("click", () => ask(b.dataset.ask)));
  box.querySelectorAll("[data-unstar]").forEach((b) => b.addEventListener("click", () => toggleStar(b.dataset.unstar)));
}

// a question asked again goes to the top; the server keeps the same list
function rememberAsked(query) {
  const q = query.replace(/\s+/g, " ").trim();
  mine.history = [{ query: q }, ...mine.history.filter((h) => h.query !== q)].slice(0, 10);
  renderMine();
}

const starrable = (d) => (d.kind === "room" || d.kind === "service") && d.map?.code && !d.map.site;

function starButton(d) {
  if (!state.account || !starrable(d)) return "";
  const on = mine.favourites.some((f) => f.code === d.map.code);
  return `<button type="button" class="btn-line star-btn" data-star="${esc(d.map.code)}" aria-pressed="${on}">${
    icon("star", on ? "i star-on" : "i")}<span>${esc(on ? t("Starred") : t("Star"))}</span></button>`;
}

function syncStars() {
  document.querySelectorAll("[data-star]").forEach((b) => {
    const on = mine.favourites.some((f) => f.code === b.dataset.star);
    b.setAttribute("aria-pressed", String(on));
    b.innerHTML = `${icon("star", on ? "i star-on" : "i")}<span>${esc(on ? t("Starred") : t("Star"))}</span>`;
  });
}

async function toggleStar(code, button) {
  const on = mine.favourites.some((f) => f.code === code);
  if (button) button.disabled = true;
  try {
    const res = await fetch(`/api/favourites/${encodeURIComponent(code)}`, { method: on ? "DELETE" : "PUT" });
    if (res.ok || res.status === 404) {
      if (on) mine.favourites = mine.favourites.filter((f) => f.code !== code);
      else if (res.ok) mine.favourites = [...mine.favourites, await res.json()];
    }
  } catch { /* stays as it was */ }
  if (button) button.disabled = false;
  renderMine();
  syncStars();
}

/* The plan's own names (rooms, halls, exits, buildings) in the interface
   language. The English name stays for asking about the place. */
function translateMap(floors, grounds) {
  floors.forEach((f) => {
    f.rooms.forEach((r) => { r.label = t(r.label); if (r.service) r.service = t(r.service); if (r.sub) r.sub = t(r.sub); });
    f.features.forEach((x) => { if (x.label) { x.en = x.label; x.label = t(x.label); } });
    f.landmarks.forEach((lm) => { lm.en = lm.name; lm.name = t(lm.name); });
    (f.blocks || []).forEach((b) => { if (b.name) b.name = t(b.name); });
  });
  if (!grounds) return;
  (grounds.grounds || []).forEach((g) => { if (g.label) g.label = t(g.label); });
  (grounds.buildings || []).forEach((b) => { b.label = t(b.label); b.sub = b.sub ? t(b.sub) : ""; });
  (grounds.labels || []).forEach((l) => { l.text = t(l.text); if (l.sub) l.sub = t(l.sub); });
}

/* ------------------------------------------------------------ map: drawing */
const el = (name, attrs = {}, parent = null) => {
  const node = document.createElementNS(SVG_NS, name);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  if (parent) parent.appendChild(node);
  return node;
};
const path = (points) => points.map((p) => `${p[0]},${p[1]}`).join(" ");

// each floor is drawn once and kept: going back to it, or between the floors of
// a route, puts the same drawing back instead of building it again
const drawnFloors = new Map();

// Every name stays inside its room's walls. A label a little too long gets a
// smaller font; a long name of several words ("Учебное пространство") goes on
// two lines, smaller if it still must; nothing goes below 60 % of its size.
// The room's width is taken along the label (rooms in a slanting wing are
// drawn turned) and, in a round hall, across the circle at the label's height.
// Measured all at once, then changed: one layout, not one per label.
const LABEL_MARGIN = 8, LABEL_SHRINK = 0.72, LABEL_MIN = 0.6;
function labelRoom(text, lift = 0) {
  // `lift`: how far above the label's own line the text sits (a wrapped first line)
  const shape = text.parentNode.querySelector("polygon, circle");
  if (!shape) return Infinity;
  if (shape.tagName === "circle") {
    const r = shape.r.baseVal.value, dy = text.y.baseVal[0].value - lift - shape.cy.baseVal.value;
    // a curved wall closes in at the corners of a line: keep further from it
    return 2 * Math.sqrt(Math.max(0, r * r - dy * dy)) - 12;
  }
  const turn = /rotate\(([-\d.]+)/.exec(text.getAttribute("transform") || "");
  const a = (turn ? +turn[1] : 0) * Math.PI / 180;
  const along = [...shape.points].map((p) => p.x * Math.cos(a) + p.y * Math.sin(a));
  return Math.max(...along) - Math.min(...along);
}
function twoLines(words) {
  // the split that keeps the longer line shortest
  let best = null;
  for (let i = 1; i < words.length; i++) {
    const a = words.slice(0, i).join(" "), b = words.slice(i).join(" ");
    if (!best || Math.max(a.length, b.length) < Math.max(best[0].length, best[1].length)) best = [a, b];
  }
  return best;
}
// A label's width in plan units, measured with the label's own font on a canvas.
// Not getComputedTextLength(): the browser lays SVG text out in screen pixels,
// so with the plan zoomed out a 15-unit label measures in steps (13-16 units all
// came out the same) and nothing could be fitted reliably.
const measureCtx = document.createElement("canvas").getContext("2d");
function textWidth(tx, text = tx.textContent, size = null) {
  const cs = getComputedStyle(tx);
  measureCtx.font = `${cs.fontWeight} ${size ?? parseFloat(cs.fontSize)}px ${cs.fontFamily}`;
  const spacing = parseFloat(cs.letterSpacing) || 0;
  return measureCtx.measureText(text).width + spacing * text.length;
}
function fitRoomLabels(layer) {
  const texts = [...layer.querySelectorAll("g.room > text")].filter((tx) => tx.textContent.trim());
  texts.forEach((tx) => {
    const room = labelRoom(tx), size = parseFloat(getComputedStyle(tx).fontSize);
    const len = textWidth(tx, tx.textContent, size);
    const fit = (room - LABEL_MARGIN) / len;
    if (!(fit < 1)) return;
    const words = tx.textContent.trim().split(/\s+/);
    if (fit >= LABEL_SHRINK || words.length < 2 || tx.classList.contains("svc-name")) {
      tx.style.fontSize = `${size * Math.max(fit, LABEL_MIN)}px`;
      return;
    }
    const lines = twoLines(words);
    // a line under the name (the hall's number, the floor, the office) stays where
    // it is: the two lines go up and end where the one did; otherwise they centre
    const below = tx.nextElementSibling?.tagName === "text";
    const up = below ? 1.1 : 0.55;                       // the first line's lift, in em
    const widths = lines.map((line) => textWidth(tx, line, size));
    const fits = (scale) => lines.every((_, i) => {
      const lift = (i ? up - 1.1 : up) * size * scale;
      return widths[i] * scale <= labelRoom(tx, lift) - LABEL_MARGIN;
    });
    let scale = 1;
    while (scale > LABEL_MIN && !fits(scale)) scale = Math.max(LABEL_MIN, scale - 0.04);
    const x = tx.getAttribute("x");
    tx.textContent = "";
    lines.forEach((line, i) => {
      const span = document.createElementNS(SVG_NS, "tspan");
      span.setAttribute("x", x);
      span.setAttribute("dy", i ? "1.1em" : `${-up}em`);
      span.textContent = line;
      tx.append(span);
    });
    if (scale < 1) tx.style.fontSize = `${size * scale}px`;
  });
}

function drawFloor(floor) {
  const canvas = $("#canvas");
  const built = drawnFloors.get(floor) || buildFloor(floor, canvas);
  canvas.replaceChildren(built.svg, built.over);
  if (built.fit) {
    // names measured once, on screen, in the site's own font: measured in the
    // fallback one before Onest arrives, every width would be wrong
    const fit = built.fit;
    built.fit = null;
    const fonts = document.fonts
      ? Promise.all(["700 15px Onest", "600 11px Onest"].map((f) => document.fonts.load(f, "Aa Аа Әә")))
      : Promise.resolve();
    fonts.catch(() => {}).then(fit);
  }
  state.svg = built.svg;
  state.overSvg = built.over;
  state.focusLayer = built.focus;
  if (state.shown) renderView();
}

// The floors not on show are drawn ahead, while the page is idle, in a holder
// out of sight: switching to one then only puts it in place and fits its names
// (they can't be measured out of sight).
function predrawFloors() {
  const holder = document.createElement("div");
  holder.className = "predraw";
  holder.setAttribute("aria-hidden", "true");
  document.body.append(holder);
  const idle = window.requestIdleCallback || ((fn) => setTimeout(fn, 60));
  const next = () => {
    const floor = state.floors.find((f) => !drawnFloors.has(f));
    if (!floor) return;
    buildFloor(floor, holder);
    idle(next);
  };
  idle(next);
}

/** The campus round the main building, the same under every floor: drives,
    sports grounds and the buildings that stand apart. Their names keep one size
    on screen at any zoom, so they read even with the whole campus in view.
    The buildings and the grounds' names come back in a layer of their own, put
    over the plan once it is drawn: a name is wider on screen than its building
    when the whole campus is in view, and under the main building's walls or a
    neighbour's roof it was cut off. */
function drawGrounds(svg) {
  const g0 = state.grounds;
  if (!g0) return null;
  const ground = el("g", { class: "lay-grounds" }, svg);
  const named = el("g", { class: "lay-campus" }, svg);
  g0.roads.forEach((r) => el("polyline", { class: `road ${r.kind}`, points: path(r.points) }, ground));
  const centre = (pts) => {
    const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
    return [(Math.min(...xs) + Math.max(...xs)) / 2, (Math.min(...ys) + Math.max(...ys)) / 2];
  };
  g0.grounds.forEach((g) => {
    el("polygon", { class: "ground", points: path(g.points) }, ground);
    if (g.label) {
      const [x, y] = centre(g.points);
      el("text", { class: "campus-name ground-name", x, y }, named).textContent = g.label;
    }
  });
  g0.others.forEach((o) => el("polygon", { class: "other-building", points: path(o) }, ground));
  g0.buildings.forEach((b) => {
    const g = el("g", { class: `room t-building${b.ground ? " t-ground" : ""}`, "data-code": b.code, tabindex: "0", role: "button",
                        "aria-label": t("Show {place}", { place: b.label }) }, named);
    el("polygon", { points: path(b.points) }, g);
    // pieces of the same place drawn apart (the courts of the sports ground)
    (b.parts || []).forEach((p) => el("polygon", { points: path(p) }, g));
    el("text", { class: "campus-name", x: b.x, y: b.y }, g).textContent = b.label;
    if (b.sub) el("text", { class: "campus-name sub", x: b.x, y: b.y }, g).textContent = b.sub;
    const open = () => ask(b.ask, false);
    g.addEventListener("click", open);
    g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
  });
  return named;
}

function buildFloor(floor, host) {
  const svg = el("svg", {
    class: "plan", viewBox: `0 0 ${floor.width} ${floor.height}`, width: "100%", height: "100%",
    preserveAspectRatio: "xMinYMin meet",
    role: "img", "aria-label": t("Floor {n}, blocks {list}", { n: floor.floor, list: floor.blocks.map((b) => b.id).join(", ") }),
  }, host);

  const layer = (name) => el("g", { class: `lay-${name}` }, svg);
  const campus = drawGrounds(svg);
  const shell = layer("shell");
  const circulation = layer("circulation");
  const features = layer("features");
  const rooms = layer("rooms");
  const blocks = layer("blocks");
  const marks = layer("marks");
  // The answer and the route are drawn on a sheet of their own laid over the
  // plan, with a layer of its own in the browser: the route drawing itself in
  // and the target's pings then repaint only that sheet, not the whole plan
  // under it, every frame (which a phone feels, while the plan is moving too)
  const over = el("svg", {
    class: "plan plan-over", viewBox: `0 0 ${floor.width} ${floor.height}`,
    width: "100%", height: "100%", preserveAspectRatio: "xMinYMin meet", "aria-hidden": "true",
  }, host);
  const focus = el("g", { class: "lay-focus" }, over);

  // The envelope is drawn twice: once with a fat wall stroke, then again with
  // fill only, which hides the seams where the parts overlap and leaves one
  // continuous outline for the whole floor.
  const walls = el("g", { class: "walls" }, shell);
  const slab = el("g", { class: "slab" }, shell);
  floor.areas.forEach((a) => {
    el("polygon", { points: path(a.points) }, walls);
    el("polygon", { points: path(a.points) }, slab);
  });
  // a door out is reached by a passage from inside (a wing's end, the corridor, the open
  // floor): drawn as a short corridor of its own, walls and all, so the door stands at the
  // end of the building instead of on its own outside. Inside the building it is hidden
  // under the floor; its open end is the doorway.
  floor.landmarks.filter((lm) => lm.type === "exit" && lm.from).forEach((lm) => {
    const pts = `${lm.from[0]},${lm.from[1]} ${lm.x},${lm.y}`;
    el("polyline", { class: "passage", points: pts, "stroke-width": floor.spine_half * 2 + 6 }, walls);
    slab.insertBefore(el("polyline", { class: "passage", points: pts, "stroke-width": floor.spine_half * 2 }, slab),
                      slab.firstChild);
  });
  floor.volumes.forEach((v) => el("polygon", { class: "volume", points: path(v.points) }, shell));
  floor.spines.forEach((s) => el("rect", {
    class: "spine", x: s.x - floor.spine_half, y: s.y0,
    width: floor.spine_half * 2, height: s.y1 - s.y0, rx: 3,
  }, circulation));
  floor.circulation.forEach((c) => el("polygon", { class: "hall", points: path(c.points) }, circulation));

  floor.features.forEach((f) => {
    if (f.kind === "wifi") {
      // a place of its own (search "Wi-Fi zone"): lit as the answer, pressed to ask about it
      const spot = el("g", { class: "spot", "data-code": "WIFI-ZONE", tabindex: "0", role: "button",
                             "aria-label": t("Show the {place}", { place: f.label }) }, features);
      for (let i = 3; i >= 1; i--) {
        el("circle", { class: "wifi", cx: f.cx, cy: f.cy, r: (f.r * i) / 3 }, spot);
      }
      el("text", { class: "feature-label", x: f.cx, y: f.cy + 5 }, spot).textContent = f.label;
      const open = () => ask(f.en || f.label, false);
      spot.addEventListener("click", open);
      spot.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
    } else {
      const cx = f.points.reduce((a, p) => a + p[0], 0) / f.points.length;
      if (f.kind === "atrium" || f.kind === "foyer") {
        // its outline is already part of the envelope — only the name is drawn
        const top = Math.min(...f.points.map((p) => p[1]));
        if (f.label) el("text", { class: "feature-label", x: cx, y: top + 34 }, features).textContent = f.label;
      } else {
        const cy = f.points.reduce((a, p) => a + p[1], 0) / f.points.length;
        el("polygon", { class: `feature ${f.kind}`, points: path(f.points) }, features);
        el("text", { class: "feature-label", x: cx, y: cy + 4 }, features).textContent = f.label;
      }
    }
  });

  // rooms the plans draw but nobody has named: part of the building, not a destination
  (floor.fixtures || []).forEach((f) => el("polygon", { class: "fixture", points: path(f.points) }, rooms));

  const serviceLabels = [];
  floor.rooms.forEach((room) => {
    const g = el("g", {
      class: `room t-${(room.type || "none").toLowerCase()}${room.approx ? " approx" : ""}`,
      "data-code": room.code, tabindex: "0", role: "button",
      "aria-label": t("Show directions to {room}", { room: room.label }),
    }, rooms);
    if (room.kind === "circle") el("circle", { cx: room.cx, cy: room.cy, r: room.r }, g);
    else el("polygon", { points: path(room.points) }, g);
    if (room.kind === "circle") {
      // a round lecture hall: its code, and the name the campus uses for it
      const cy = room.barrel ? room.cy - 4 : room.cy + 4.5;
      el("text", { x: room.cx, y: cy }, g).textContent = room.label;
      if (room.barrel) {
        el("text", { class: "barrel", x: room.cx, y: room.cy + 17 }, g).textContent = room.barrel;
      }
    } else {
      const label = el("text", { x: room.x, y: room.y + (room.sub ? -3 : 4.5) }, g);
      if (room.angle) label.setAttribute("transform", `rotate(${room.angle} ${room.x} ${room.y})`);
      label.textContent = room.label;
      if (room.service && !room.angle) {
        g.classList.add("has-svc");
        el("title", {}, g).textContent = `${room.label} — ${room.service}`;
        serviceLabels.push({ g, label, room });
      }
      if (room.sub) {
        // a second line for the floor note: "Red Canteen" / "3rd floor"
        const sub = el("text", { class: "sub", x: room.x, y: room.y + 14 }, g);
        if (room.angle) sub.setAttribute("transform", `rotate(${room.angle} ${room.x} ${room.y})`);
        sub.textContent = room.sub;
      }
    }
    const open = () => ask(room.ask || room.code, false);
    g.addEventListener("click", open);
    g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
  });

  floor.blocks.forEach((b) => {
    const g = el("g", { class: "block-tag" }, blocks);
    el("text", { class: "letter", x: b.tag_x, y: b.tag_y }, g).textContent = b.id;
    el("text", { class: "caption", x: b.tag_x, y: b.tag_y + 34 }, g).textContent =
      b.annex ? t("annex — mirrors H") : t("Block {block}", { block: b.id });
  });

  // exits, stairs, lifts and ramps are drawn; amenities like the Wi-Fi zone are already part of the plan
  const markIcon = { stairs: "#i-stairs", elevator: "#i-lift", ramp: "#i-ramp", level: "#i-ramp" };
  // marks that would sit on one another (a stairwell and the door beside it at a wing's
  // end) are moved apart, a little each, until none overlaps
  const placed = floor.landmarks.filter((lm) => lm.type !== "amenity")
    .map((lm) => ({ lm, x: lm.draw ? lm.draw[0] : lm.x, y: lm.draw ? lm.draw[1] : lm.y }));
  const GAP = 30;
  for (let round = 0; round < 8; round++) {
    let moved = false;
    for (let i = 0; i < placed.length; i++) {
      for (let j = i + 1; j < placed.length; j++) {
        const a = placed[i], b = placed[j];
        const dx = b.x - a.x, dy = b.y - a.y;
        if (Math.abs(dx) >= GAP || Math.abs(dy) >= GAP) continue;
        moved = true;
        if (Math.abs(dx) >= Math.abs(dy)) {
          const push = (GAP - Math.abs(dx)) / 2 + 0.5, s = dx >= 0 ? 1 : -1;
          a.x -= s * push; b.x += s * push;
        } else {
          const push = (GAP - Math.abs(dy)) / 2 + 0.5, s = dy >= 0 ? 1 : -1;
          a.y -= s * push; b.y += s * push;
        }
      }
    }
    if (!moved) break;
  }
  placed.forEach(({ lm, x, y }) => {
    const door = lm.type === "exit" && lm.key;
    const g = el("g", { class: `mark ${lm.type}${door ? " go" : ""}` }, marks);
    el("rect", { x: x - 13, y: y - 13, width: 26, height: 26, rx: 3 }, g);
    el("use", { href: markIcon[lm.type] || "#i-exit", x: x - 9, y: y - 9, width: 18, height: 18 }, g);
    el("title", {}, g).textContent = lm.type === "level" ? t("Ramp {where}", { where: lm.name })
      : door ? t("{exit}: start a route from here", { exit: capitalise(lm.name) }) : lm.name;
    if (door) {
      // a door out starts a route: to what is on screen, or to the next place asked for
      g.setAttribute("tabindex", "0");
      g.setAttribute("role", "button");
      g.setAttribute("aria-label", t("Start a route from {exit}", { exit: lm.name }));
      const start = () => startFromExit(lm);
      g.addEventListener("click", start);
      g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); start(); } });
    }
  });


  // the office name goes under the room number only where it fits between the
  // walls; a narrow room keeps its tint and says it on hover instead. All the
  // names go in first and are measured together: measuring one after taking
  // another out would make the browser lay the whole plan out again each time.
  // Measured when the floor is first on screen (drawFloor): a floor drawn ahead
  // sits out of sight, where the browser lays out no text and every name measures 0.
  const fit = () => {
    const fitting = serviceLabels.map(({ g, label, room }) => {
      const xs = room.points.map((p) => p[0]), ys = room.points.map((p) => p[1]);
      const sub = el("text", { class: "svc-name", x: room.x, y: room.y + 13 }, g);
      sub.textContent = room.service;
      return { sub, label, room, width: Math.max(...xs) - Math.min(...xs), height: Math.max(...ys) - Math.min(...ys) };
    });
    fitting.map((f) => f.height >= 40 && textWidth(f.sub) <= f.width - 10).forEach((fits, i) => {
      const { sub, label, room } = fitting[i];
      if (fits) label.setAttribute("y", room.y - 3);
      else sub.remove();
    });
    fitRoomLabels(rooms);
  };

  const built = { svg, over, focus, fit };
  drawnFloors.set(floor, built);
  if (campus) svg.append(campus);   // the campus's buildings and names over the plan
  // the Main building's name, for when the whole campus is in view: over the plan
  (state.grounds?.labels || []).forEach((l) => {
    el("text", { class: "campus-name main-name", x: l.x, y: l.y }, svg).textContent = l.text;
  });
  return built;
}

/* ------------------------------------------------------------ map: answer */
function paintResult() {
  const layer = state.focusLayer;
  if (!layer) return;
  layer.innerHTML = "";
  $("#canvas").querySelectorAll(".room.is-target, .room.is-near, .spot.is-target").forEach((g) => {
    g.classList.remove("is-target", "is-near", "hl-passed", "hl-opposite", "hl-neighbour", "hl-start", "hl-area");
  });

  const routeHere = paintRoute(layer);
  const res = state.result;
  const map = res && res.map;
  if (!map || map.floor !== state.floor.floor) { $(".map").classList.toggle("focused", routeHere); return; }
  $(".map").classList.add("focused");

  (map.highlights || []).forEach((h) => {
    const g = $(`#canvas .room[data-code="${CSS.escape(h.room_number)}"]`);
    if (g) g.classList.add("is-near", `hl-${h.role}`);
  });

  // the landmark that says where a room is gives way to a route that walks there
  if (map.landmark && !routeHere) {
    const l = map.landmark;
    const g = el("g", { class: "landmark-call" }, layer);
    // start clear of the room's own label, so the dashes never strike through it
    const dx = l.x - map.x, dy = l.y - map.y, dist = Math.hypot(dx, dy) || 1;
    const lead = Math.min(30, dist / 2);
    el("line", { x1: map.x + (dx / dist) * lead, y1: map.y + (dy / dist) * lead, x2: l.x, y2: l.y }, g);
    el("circle", { cx: l.x, cy: l.y, r: 17 }, g);
  }

  // on the Campus view, the walk from the main building's door to the building
  if (map.walk && !routeHere) {
    const line = el("polyline", { class: "site-walk", points: path(map.walk) }, layer);
    el("title", {}, line).textContent = t("From the {place}", { place: t(map.walk_from) });
  }

  // an event that names blocks, not a room: the blocks are lit, no room is the target
  const target = map.area ? null : $(`#canvas :is(.room, .spot)[data-code="${CSS.escape(map.code || map.room_number)}"]`);
  if (target) target.classList.add("is-target");

  const pin = el("g", { class: "target" }, layer);
  const reach = Math.max(40, (map.radius || 0) + 14);
  // the flag stands above the room's outline, never over the label inside it
  const box = target?.getBBox();
  const flagY = Math.min(map.y - reach - 14, box ? box.y - 16 : Infinity);
  // a hall is big enough that the ping has to start outside it, or it sweeps
  // across the name printed in the middle
  el("circle", { class: map.radius ? "pulse wide" : "pulse", cx: map.x, cy: map.y, r: reach }, pin);
  const flag = el("g", { class: "flag", transform: `translate(${map.x}, ${flagY})` }, pin);
  const label = map.label || map.room_number;
  const w = 26 + label.length * 12.5;
  el("polygon", { points: "-8,12 8,12 0,21" }, flag);
  el("rect", { class: "face", x: -w / 2, y: -22, width: w, height: 34, rx: 3 }, flag);
  el("rect", { class: "rule", x: -w / 2, y: 7, width: w, height: 5 }, flag);
  el("text", { x: 0, y: -6 }, flag).textContent = label;
}

/* The walk itself: one line down the corridors on each floor it crosses, from
   the wall of the room it starts in to the wall of the room it ends in, with
   chevrons pointing the way you walk and a tag at each staircase saying which
   floor it leads to. */
function paintRoute(layer) {
  const r = state.route;
  if (!r || !state.floor) return false;
  const f = state.floor.floor;
  const legs = r.legs.filter((l) => l.floor === f);
  if (!legs.length) return false;
  // the line draws itself in when a route or a floor of it is first shown, not
  // every time the plan is repainted
  const fresh = state.routeDrawn !== r || state.routeFloor !== f;
  state.routeDrawn = r;
  state.routeFloor = f;
  const g = el("g", { class: `trip-path${fresh ? " fresh" : ""}` }, layer);
  const first = r.legs[0], last = r.legs[r.legs.length - 1];
  const lines = legs.map((l) => {
    let pts = l.points;
    // a room the walk starts or ends in is lit instead, so the line stops at its
    // wall, where the door is, and never crosses the room's name
    if (l === first && r.from.kind === "room") pts = fromWall(pts, r.from.code);
    // from an entrance, the line starts at the ring round its sign
    if (l === first && r.from.kind === "exit") pts = cutStart(pts, 21);
    if (l === last && r.to.kind === "room") pts = fromWall([...pts].reverse(), r.to.code).reverse();
    return { leg: l, pts };
  });
  // every line goes in before any is measured, and the arrowheads after all the
  // measuring: a measurement taken after a change makes the browser lay the
  // page out again first
  const drawn = lines.map(({ pts }) => {
    const d = roundedPath(pts, TRIP_CORNER);
    return [el("path", { class: "trip-case", d }, g), el("path", { class: "trip-line", d }, g)];
  });
  const marks = drawn.map(([, line]) => {
    const len = line.getTotalLength();
    return { len, chev: chevrons(line, len) };
  });
  drawn.forEach(([casing, line], i) => {
    [casing, line].forEach((p) => p.style.setProperty("--len", Math.ceil(marks[i].len) + 2));
    marks[i].chev.forEach((attrs) => el("path", attrs, g));
  });
  r.stairs.filter((m) => m.floor === f).forEach((m) => {
    const [mx, my] = m.mark || [m.x, m.y];
    // the plan draws the stairwell a few steps past the end of the corridor
    if (Math.hypot(mx - m.x, my - m.y) > 14) el("line", { class: "trip-link", x1: m.x, y1: m.y, x2: mx, y2: my }, g);
    const text = m.arrive ? t("From floor {n}", { n: m.to }) : m.to > f ? t("Up to floor {n}", { n: m.to }) : t("Down to floor {n}", { n: m.to });
    // the tag goes on the side away from the corridor the line comes down
    const near = lines.map(({ pts }) => pts).filter((p) => p.length > 1).map((p) =>
      same(p[0], [m.x, m.y]) ? p[1] : same(p[p.length - 1], [m.x, m.y]) ? p[p.length - 2] : null).find(Boolean);
    const w = 22 + text.length * 8.4;
    const tagX = near && near[0] > mx + 4 ? -18 - w : 18;
    const s = el("g", { class: "trip-stairs", transform: `translate(${mx}, ${my})` }, g);
    el("rect", { class: "tag", x: tagX, y: -15, width: w, height: 30, rx: 4 }, s);
    el("text", { x: tagX + w / 2, y: 1 }, s).textContent = text;
    el("rect", { class: "box", x: -13, y: -13, width: 26, height: 26, rx: 3 }, s);
    el("use", { href: m.lift ? "#i-lift" : "#i-stairs", x: -9, y: -9, width: 18, height: 18 }, s);
    el("title", {}, s).textContent = m.name;
  });
  const startLine = lines.find(({ leg }) => leg === first);
  if (startLine) {
    const [x, y] = r.from.kind === "exit" ? startLine.leg.points[0] : startLine.pts[0];
    const s = el("g", { class: "trip-start" }, g);
    // an entrance keeps its own sign, with a ring round it; a room's door gets a dot
    if (r.from.kind === "exit") el("circle", { class: "ring", cx: x, cy: y, r: 21 }, s);
    else {
      el("circle", { cx: x, cy: y, r: 11 }, s);
      el("circle", { class: "core", cx: x, cy: y, r: 4.5 }, s);
    }
    const room = r.from.code && $(`#canvas .room[data-code="${CSS.escape(r.from.code)}"]`);
    if (room) room.classList.add("is-near", "hl-start");
  }
  const endLine = lines.find(({ leg }) => leg === last);
  if (endLine && r.to.kind === "room" && endLine.pts.length > 1) {
    const [x, y] = endLine.pts[endLine.pts.length - 1];
    el("circle", { class: "trip-door", cx: x, cy: y, r: 6.5 }, g);
  }
  if (r.to.floor === f) {
    const room = $(`#canvas .room[data-code="${CSS.escape(r.to.code)}"]`);
    if (room) room.classList.add("is-target");
  }
  return true;
}

const same = (a, b) => Math.abs(a[0] - b[0]) < 0.5 && Math.abs(a[1] - b[1]) < 0.5;

function inRoom(room, [x, y]) {
  if (room.kind === "circle") return Math.hypot(x - room.cx, y - room.cy) < room.r;
  const p = room.points;
  let inside = false;
  for (let i = 0, j = p.length - 1; i < p.length; j = i++) {
    if ((p[i][1] > y) !== (p[j][1] > y) && x < ((p[j][0] - p[i][0]) * (y - p[i][1])) / (p[j][1] - p[i][1]) + p[i][0]) {
      inside = !inside;
    }
  }
  return inside;
}

/** The walk out of a room, from the point where it crosses the room's wall. */
function fromWall(pts, code) {
  const room = state.floor.rooms.find((rm) => rm.code === code);
  if (!room || pts.length < 2 || !inRoom(room, pts[0])) return pts;
  let i = 0;
  while (i < pts.length - 1 && inRoom(room, pts[i + 1])) i++;
  // stairs that come up inside the room: nothing to draw across it
  if (i === pts.length - 1) return [pts[pts.length - 1]];
  let a = pts[i], b = pts[i + 1];
  for (let k = 0; k < 20; k++) {
    const m = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
    if (inRoom(room, m)) a = m; else b = m;
  }
  return [b, ...pts.slice(i + 1)];
}

/** The polyline without its first `len` px. */
function cutStart(pts, len) {
  for (let i = 0; i < pts.length - 1; i++) {
    const [a, b] = [pts[i], pts[i + 1]];
    const d = Math.hypot(b[0] - a[0], b[1] - a[1]);
    if (d > len) return [[a[0] + ((b[0] - a[0]) * len) / d, a[1] + ((b[1] - a[1]) * len) / d], ...pts.slice(i + 1)];
    len -= d;
  }
  return pts;
}

/** A polyline as a path whose corners are rounded the way a walker turns. */
function roundedPath(pts, radius) {
  const xy = (p) => `${+p[0].toFixed(1)},${+p[1].toFixed(1)}`;
  let d = `M${xy(pts[0])}`;
  for (let i = 1; i < pts.length - 1; i++) {
    const p = pts[i - 1], q = pts[i], n = pts[i + 1];
    const l1 = Math.hypot(q[0] - p[0], q[1] - p[1]), l2 = Math.hypot(n[0] - q[0], n[1] - q[1]);
    const k = Math.min(radius, l1 / 2, l2 / 2);
    if (k < 1) { d += ` L${xy(q)}`; continue; }
    const a = [q[0] + ((p[0] - q[0]) * k) / l1, q[1] + ((p[1] - q[1]) * k) / l1];
    const b = [q[0] + ((n[0] - q[0]) * k) / l2, q[1] + ((n[1] - q[1]) * k) / l2];
    d += ` L${xy(a)} Q${xy(q)} ${xy(b)}`;
  }
  return pts.length > 1 ? `${d} L${xy(pts[pts.length - 1])}` : d;
}

/** Small arrowheads along a line, spaced evenly, pointing the way you walk. */
/* The arrowheads along a line, as attributes: measured now, drawn by the caller. */
function chevrons(line, len) {
  if (len < TRIP_CHEVRON * 1.2) return [];
  const count = Math.floor(len / TRIP_CHEVRON);
  const gap = len / (count + 1);
  const out = [];
  for (let i = 1; i <= count; i++) {
    const p = line.getPointAtLength(gap * i);
    const q = line.getPointAtLength(Math.min(len, gap * i + 2));
    const deg = (Math.atan2(q.y - p.y, q.x - p.x) * 180) / Math.PI;
    out.push({
      class: "trip-chev", d: "M-2.8,-4 L1.6,0 L-2.8,4",
      transform: `translate(${p.x.toFixed(1)} ${p.y.toFixed(1)}) rotate(${deg.toFixed(0)})`,
      style: `--at: ${(i / (count + 1)).toFixed(3)}`,
    });
  }
  return out;
}

function showResultOnMap(d) {
  const placed = ["room", "service", "block", "list", "site", "event"].includes(d.kind) && d.map;
  if (!placed) {
    // a new question always takes the last answer's room off the plan, even
    // when this answer has no room of its own to put there
    if (state.result || state.route) {
      state.result = null;
      state.route = null;
      paintResult();
      renderControls();
    }
    if (d.kind === "service") showStageMsg(t("{name} isn't pinned to a room yet, so there's nothing to show on the plan.", { name: d.title }));
    if (d.kind === "event") showStageMsg(t("This place isn't on the plans."));
    return;
  }
  state.result = d;
  if (d.directions && !d.directions.step_free_none) { showRoute(d.directions); return; }
  state.route = null;
  openFloor(d.map.floor, { focus: d.map });
}

/** Put a route on the plan, on the floor it starts on (or the one asked for),
    framed so the whole of that floor's part can be read. */
function showRoute(r, floorNo, card = null) {
  state.route = r;
  // the destination pinned on the plan is the one this route goes to
  if (card) state.result = card;
  // on a phone the sheet makes room, so the route can be seen above the steps
  if (handset() && $("#sheet").dataset.snap === "full") setSnap("half");
  const f = floorNo ?? r.floors[0];
  openFloor(f);
  requestAnimationFrame(() => fitRoute(f, true));
}

function fitRoute(f, animate) {
  const pts = (state.route?.legs || []).filter((l) => l.floor === f).flatMap((l) => l.points);
  if (!pts.length) return;
  // the staircase tags are part of the route: framed with it, not under the rail
  (state.route.stairs || []).filter((m) => m.floor === f).forEach((m) => {
    const [mx, my] = m.mark || [m.x, m.y];
    pts.push([mx - 150, my], [mx + 150, my]);
  });
  const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const r = stageRect();
  const pad = 70;
  // on a phone the zoom buttons stand over the plan's right edge: the route keeps clear of them
  const right = handset() ? 58 : 0;
  const w = r.width - right;
  const s = Math.max(Math.min(w / (x1 - x0 + pad * 2), r.height / (y1 - y0 + pad * 2), ROUTE_MAX_ZOOM),
                     state.view.fit);
  state.view.s = s;
  state.view.tx = w / 2 - ((x0 + x1) / 2) * s;
  state.view.ty = r.height / 2 - ((y0 + y1) / 2) * s;
  applyView(animate);
}

// a route's floor chips say which of its floors the plan is showing
function markRouteFloor(trip) {
  const f = state.floor?.floor;
  trip.querySelectorAll("[data-route-floor]").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.routeFloor) === f)));
}

/* ------------------------------------------------------------ map: controls */
function openFloor(number, { focus = null, clearResult = false } = {}) {
  const floor = state.floors.find((f) => f.floor === number) || state.floors[0];
  const changed = state.floor !== floor;
  if (clearResult) state.result = null;
  state.floor = floor;
  // every floor is drawn in the same frame, with the campus round it: another
  // floor takes the place of this one under the same view, nothing moves
  if (changed) drawFloor(floor);
  if (changed && state.shown) fadeInFloor();
  const opening = !state.shown;
  if (!state.shown) fitView(false);   // the first floor shown opens on the whole campus
  if (opening && !focus) openingView();   // ... then comes in close enough to read (US9)
  renderControls();
  paintResult();
  hideStageMsg();
  if (focus) requestAnimationFrame(() => focusRoom(focus, true));
  else updateDetail();
}

/* another floor fades in where the last one was (finish.css) */
function fadeInFloor() {
  const canvas = $(".canvas");
  if (!canvas) return;
  canvas.classList.remove("floor-in");
  void canvas.offsetWidth;
  canvas.classList.add("floor-in");
}

function renderControls() {
  const floorSeg = $("#floor-seg");
  floorSeg.innerHTML = `<span class="lbl">${esc(t("Floor"))}</span>` + state.floors.map((f) =>
    `<button type="button" data-floor="${f.floor}" aria-pressed="${state.floor?.floor === f.floor}" aria-label="${esc(t("Floor {n}", { n: f.floor }))}">${f.floor}</button>`).join("");
  floorSeg.querySelectorAll("button").forEach((b) => b.addEventListener("click",
    () => openFloor(Number(b.dataset.floor), { clearResult: true })));

  // The block rail is the corridor drawn to scale: blocks in the order you walk
  // them, each as long as it runs along the plan. The answer's block carries
  // the destination stripe; the block at the centre of the view is filled.
  const blockSeg = $("#block-seg");
  const res = state.result;
  const here = res?.map?.floor === state.floor.floor ? (res.room?.building_id || res.block?.building_id) : null;
  const order = [...state.floor.blocks].sort((a, b) => a.y0 - b.y0);
  blockSeg.innerHTML = order.map((b) =>
    `<button type="button" data-block="${b.id}" title="${esc(b.name)}" aria-label="${esc(b.name)}"
      style="flex-grow:${Math.round(b.y1 - b.y0)}"${b.id === here ? ' class="here"' : ""}><span>${b.id}</span></button>`).join("");
  blockSeg.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
    const block = state.floor.blocks.find((x) => x.id === b.dataset.block);
    focusOn(block.focus_x, (block.y0 + block.y1) / 2, BLOCK_ZOOM, true);
  }));
  state.inView = undefined;
  markInView();
  document.querySelectorAll(".trip").forEach(markRouteFloor);
}

/** Which block sits at the centre of the stage: filled on the rail, named in the bar. */
function markInView(r = stageRect()) {
  if (!state.floor) return;

  const v = state.view;
  let id = null;
  if (v.s > v.fit * 1.15) {
    const px = (r.width / 2 - v.tx) / v.s, py = (r.height / 2 - v.ty) / v.s;
    const hit = state.floor.blocks.filter((b) => py >= b.y0 && py <= b.y1)
      .sort((a, b) => Math.abs(px - a.focus_x) - Math.abs(px - b.focus_x));
    id = hit[0]?.id ?? null;
  }
  if (id === state.inView) return;
  state.inView = id;
  const seg = $("#block-seg");
  seg.querySelectorAll("button").forEach((b) => b.setAttribute("aria-current", String(b.dataset.block === id)));
  // on a phone the rail is a strip that scrolls: keep the block in view on it.
  // Measured in the next frame, once the page is laid out anyway, not now in
  // the middle of redrawing the rail
  const current = id && seg.querySelector(`[data-block="${id}"]`);
  if (current) requestAnimationFrame(() => {
    if (current.isConnected && seg.scrollWidth > seg.clientWidth) {
      seg.scrollTo({ left: current.offsetLeft - (seg.clientWidth - current.offsetWidth) / 2, behavior: smooth() });
    }
  });
  $("#map-where").innerHTML = `<b>${esc(t("Floor {n}", { n: state.floor.floor }))}</b><span>${esc(id ? t("Block {block}", { block: id }) : t("Whole campus"))}</span>`;
}

function showStageMsg(text) {
  const m = $("#stage-msg");
  m.innerHTML = `${icon("info")}<span>${esc(text)}</span>`;
  m.hidden = false;
  clearTimeout(showStageMsg.t);
  showStageMsg.t = setTimeout(hideStageMsg, 7000);
}
function hideStageMsg() { $("#stage-msg").hidden = true; }

/* ------------------------------------------------------------ map: pan & zoom */
// The plan can be dragged and zoomed, but never lost: at least this much of it
// (in screen pixels, or a third of the stage on a small screen) stays in view.
const KEEP_IN_VIEW = 140;
const MIN_ZOOM = 0.8;   // x "whole floor"
const MAX_ZOOM = 12;
const MAX_SCALE = 3;    // however small the whole campus is on the stage, rooms can be read

function clampView(r = stageRect()) {
  if (!state.floor) return;
  const v = state.view;
  const w = state.floor.width * v.s, h = state.floor.height * v.s;
  const keepX = Math.min(KEEP_IN_VIEW, r.width / 3, w), keepY = Math.min(KEEP_IN_VIEW, r.height / 3, h);
  v.tx = Math.min(Math.max(v.tx, keepX - w), r.width - keepX);
  v.ty = Math.min(Math.max(v.ty, keepY - h), r.height - keepY);
}

// The plan is drawn by the browser at the scale it is seen at: the view is the
// SVG's viewBox, not a picture of it stretched, so it stays sharp while it
// zooms and never fills in afterwards. A move is eased frame by frame, zooming
// evenly (in log scale) about a centre that travels in a straight line.
let viewTween = 0;
const MOVE_MS = 640;
const easeInOut = (k) => (k < 0.5 ? 4 * k * k * k : 1 - (-2 * k + 2) ** 3 / 2);

function applyView(animate) {
  const r = stageRect();
  clampView(r);
  const to = { ...state.view };
  cancelAnimationFrame(viewTween);
  viewTween = 0;
  updateDetail(r);
  if (!animate || !state.shown || matchMedia("(prefers-reduced-motion: reduce)").matches) {
    state.shown = to;
    renderView();
    return;
  }
  const from = { ...state.shown }, t0 = performance.now();
  const centre = (v) => [(r.width / 2 - v.tx) / v.s, (r.height / 2 - v.ty) / v.s];
  const [fx, fy] = centre(from), [tx, ty] = centre(to);
  const step = (now) => {
    const k = easeInOut(Math.min((now - t0) / MOVE_MS, 1));
    const s = Math.exp(Math.log(from.s) + (Math.log(to.s) - Math.log(from.s)) * k);
    const cx = fx + (tx - fx) * k, cy = fy + (ty - fy) * k;
    state.shown = { ...to, s, tx: r.width / 2 - cx * s, ty: r.height / 2 - cy * s };
    renderView();
    viewTween = k < 1 ? requestAnimationFrame(step) : 0;
    if (!viewTween) { state.shown = to; renderView(); }
  };
  viewTween = requestAnimationFrame(step);
}

/** A move under way stops where it is, so a finger or the wheel takes it from there. */
function settleView() {
  if (!viewTween) return;
  cancelAnimationFrame(viewTween);
  viewTween = 0;
  state.view = { ...state.view, s: state.shown.s, tx: state.shown.tx, ty: state.shown.ty };
}

// the zoom and the plan the Main building's name was last fitted to (fitMainName)
const campusFit = { s: 0, svg: null, timer: 0 };
// fitted again once the web font is in: the names are wider in it than in the fallback
document.fonts?.ready.then(() => fitMainName());
function renderView() {
  const v = state.shown;
  if (!v || !state.svg) return;
  stageRect();   // measured once, if it hasn't been
  // the drawing covers the whole stage, the part under a phone's sheet too
  const box = `${-v.tx / v.s} ${-v.ty / v.s} ${stageBox.width / v.s} ${stageBox.height / v.s}`;
  state.svg.setAttribute("viewBox", box);
  state.overSvg.setAttribute("viewBox", box);
  // names: a room's fade in as it gets big enough to read, the campus's keep one size
  const c = $("#canvas").style;
  c.setProperty("--zs", v.s.toFixed(4));
  c.setProperty("--label-a", Math.min(Math.max((v.s - LABEL_SCALE * 0.7) / (LABEL_SCALE * 0.5), 0), 1).toFixed(3));
  if (v.s !== campusFit.s || state.svg !== campusFit.svg) {
    clearTimeout(campusFit.timer);
    const first = state.svg !== campusFit.svg;
    campusFit.s = v.s;
    campusFit.svg = state.svg;
    if (first) fitMainName(); else campusFit.timer = setTimeout(fitMainName, 80);
  }
}

// The campus's names keep one size on screen, so the further out the plan is,
// the closer they come: on a narrow phone the Main building's name ran into the
// Student House's. It moves right, clear of the names beside it, or, with no
// room left before the edge of the map, steps aside (the blocks still name it).
// Measured once the zoom has settled, not on every frame of a pinch.
function fitMainName() {
  const svg = state.svg;
  const main = svg?.querySelector(".main-name");
  if (!main) return;
  main.removeAttribute("dx");
  main.removeAttribute("visibility");
  const m = main.getBoundingClientRect();
  if (!m.width) return;
  const GAP = 10;
  let push = 0;
  svg.querySelectorAll(".lay-campus text.campus-name").forEach((n) => {
    const r = n.getBoundingClientRect();
    if (r.width && r.bottom > m.top && r.top < m.bottom && r.left < m.right && r.right + GAP > m.left) {
      push = Math.max(push, r.right + GAP - m.left);
    }
  });
  // the zoom buttons stand over the map's right side: a name running under them is cut off too
  let edge = $("#canvas").getBoundingClientRect().right - GAP;
  const zoom = $(".zoom")?.getBoundingClientRect();
  if (zoom?.width && zoom.top < m.bottom && zoom.bottom > m.top) edge = Math.min(edge, zoom.left - GAP);
  if (m.right + push > edge) main.setAttribute("visibility", "hidden");
  else if (!push) return;
  else main.setAttribute("dx", (push / campusFit.s).toFixed(2));
}

// A drag or a pinch moves the plan once a frame, however often the finger reports.
let viewFrame = 0;
function scheduleView() {
  if (viewFrame) return;
  viewFrame = requestAnimationFrame(() => { viewFrame = 0; applyView(false); });
}

function updateDetail(r) {
  markInView(r);
}

// The part of the stage you can see: on a phone the sheet lies over its bottom,
// so the plan centres, fits and clamps to what is left above it. Its size is
// kept up to date by a ResizeObserver: measuring it here, right after the rail
// or the plan was rewritten, would make the browser lay the whole page out
// again first, several times for every floor or route shown.
const stageBox = { width: 0, height: 0 };
function stageRect() {
  if (!stageBox.width) {
    const r = $("#stage").getBoundingClientRect();
    stageBox.width = r.width;
    stageBox.height = r.height;
  }
  return { width: stageBox.width, height: Math.max(stageBox.height - state.cover, 96) };
}
// where the stage is on the page, for a pointer: read when the pointer moves, not while drawing
const stageAt = () => $("#stage").getBoundingClientRect();

function fitView(animate) {
  if (!state.floor) return;
  const r = stageRect();
  const s = Math.min(r.width / state.floor.width, r.height / state.floor.height) * 0.96;
  state.view = { s, fit: s, tx: (r.width - state.floor.width * s) / 2, ty: (r.height - state.floor.height * s) / 2 };
  applyView(animate);
}

/* US9: a plan opened without a question is close enough to read its room labels
   (15 units high: ~9 px at this scale), centred on the main lobby, where a walk in
   starts; "whole floor" and the block rail show the rest. */
const OPENING_SCALE = 0.6;
function openingView() {
  const lobby = state.floor.features?.find((f) => f.kind === "atrium");
  const pts = lobby?.points;
  const x = pts ? pts.reduce((a, p) => a + p[0], 0) / pts.length : state.floor.width / 2;
  const y = pts ? pts.reduce((a, p) => a + p[1], 0) / pts.length : state.floor.height / 2;
  focusOn(x + 200, y + 250, Math.min(OPENING_SCALE, MAX_SCALE), false);
}

/** Centre the plan on a point at an absolute scale (never below "whole floor"). */
function focusOn(x, y, scale, animate) {
  const r = stageRect();
  const s = Math.max(scale, state.view.fit);
  state.view.s = s;
  state.view.tx = r.width / 2 - x * s;
  state.view.ty = r.height / 2 - y * s;
  applyView(animate);
}

/** Centre the plan on an answer's room: close enough to read, and far enough
    out that the whole room and the flag over it fit the part of the plan the
    stage shows (on a narrow phone a big hall like the Library would fill it).
    `keep` holds a closer zoom the reader chose, as long as the room still fits. */
function focusRoom(map, animate, keep = 0) {
  const r = stageRect();
  // an answer that lists several places frames every one of them on this floor
  const codes = (state.result?.map === map && state.result.several) || [map.code || map.room_number];
  const shapes = [...(state.floor?.rooms || []), ...(state.grounds?.buildings || [])]
    .filter((rm) => codes.includes(rm.code));
  if (!shapes.length) { focusOn(map.x, map.y, Math.max(keep, ROOM_ZOOM), animate); return; }
  const pts = shapes.flatMap((shape) => shape.kind === "circle"
    ? [[shape.cx - shape.r, shape.cy - shape.r], [shape.cx + shape.r, shape.cy + shape.r]]
    : [...shape.points, ...(shape.parts || []).flat()]);
  // a building of the grounds is framed with the walk to it from the main building
  if (map.walk) pts.push(...map.walk);
  const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y1 = Math.max(...ys);
  // the flag stands over the room's outline (or the ping round a small one)
  const y0 = Math.min(Math.min(...ys) - 40, map.y - Math.max(40, (map.radius || 0) + 14) - 36);
  const fits = Math.min((r.width - 48) / (x1 - x0), (r.height - 24) / (y1 - y0));
  const s = Math.min(Math.max(keep, ROOM_ZOOM), fits);
  focusOn((x0 + x1) / 2, (y0 + y1) / 2, s, animate);
}

/** Zoom to an absolute scale, keeping the plan point under (mx, my) where it is. */
function zoomTo(scale, mx, my, animate, defer = false) {
  settleView();
  const v = state.view;
  const ns = Math.min(Math.max(scale, v.fit * MIN_ZOOM), Math.max(v.fit * MAX_ZOOM, MAX_SCALE));
  const px = (mx - v.tx) / v.s, py = (my - v.ty) / v.s;
  v.s = ns; v.tx = mx - px * ns; v.ty = my - py * ns;
  if (defer) scheduleView(); else applyView(animate);
}

function zoomBy(k, cx, cy) {
  const r = stageRect();
  zoomTo(state.view.s * k, cx ?? r.width / 2, cy ?? r.height / 2, cx === undefined);
}

function setupPanZoom() {
  const stage = $("#stage");
  // one finger or the mouse drags; two fingers pinch to zoom around their midpoint
  const pointers = new Map();
  let drag = null, pinch = null;
  const local = (e) => { const r = stageAt(); return { x: e.clientX - r.left, y: e.clientY - r.top }; };
  const startDrag = (p) => { drag = { x: p.x, y: p.y, tx: state.view.tx, ty: state.view.ty }; };
  const startPinch = () => {
    const [a, b] = [...pointers.values()];
    pinch = { dist: Math.hypot(b.x - a.x, b.y - a.y) || 1, s: state.view.s,
              mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2, tx: state.view.tx, ty: state.view.ty };
    drag = null;
  };

  // A press only becomes a drag once the pointer has moved: until then it is a
  // tap, so a room or a zoom button on the stage gets its click. The pointer is
  // captured from that moment on, and the click that ends a drag is swallowed.
  const DRAG_START = 4;
  let swallowClick = false;
  const capture = (id) => { try { stage.setPointerCapture(id); } catch { /* a pointer that is already gone */ } };

  stage.addEventListener("pointerdown", (e) => {
    if (e.target.closest("button, a")) return;   // the zoom buttons are pressed, not dragged
    settleView();
    pointers.set(e.pointerId, local(e));
    if (pointers.size === 2) {
      pointers.forEach((_, id) => capture(id));
      stage.classList.add("dragging");
      startPinch();
    } else if (pointers.size === 1) startDrag(local(e));
  });
  stage.addEventListener("pointermove", (e) => {
    if (!pointers.has(e.pointerId)) return;
    pointers.set(e.pointerId, local(e));
    if (pinch && pointers.size >= 2) {
      const [a, b] = [...pointers.values()];
      const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
      // move with the fingers' midpoint, then scale around it
      state.view.tx = pinch.tx + (mx - pinch.mx);
      state.view.ty = pinch.ty + (my - pinch.my);
      const factor = Math.hypot(b.x - a.x, b.y - a.y) / pinch.dist;
      const ratio = (pinch.s * factor) / state.view.s;
      zoomTo(state.view.s * ratio, mx, my, false, true);
      pinch.tx = state.view.tx; pinch.ty = state.view.ty; pinch.mx = mx; pinch.my = my;
      pinch.s = state.view.s; pinch.dist = Math.hypot(b.x - a.x, b.y - a.y) || 1;
    } else if (drag) {
      const p = pointers.get(e.pointerId);
      if (!drag.moved) {
        if (Math.hypot(p.x - drag.x, p.y - drag.y) < DRAG_START) return;
        drag.moved = true;
        capture(e.pointerId);
        stage.classList.add("dragging");
      }
      state.view.tx = drag.tx + (p.x - drag.x);
      state.view.ty = drag.ty + (p.y - drag.y);
      scheduleView();
    }
  });
  const end = (e) => {
    if (!pointers.delete(e.pointerId)) return;
    if (pinch || drag?.moved) swallowClick = true;
    if (pointers.size === 1) {
      pinch = null;
      startDrag([...pointers.values()][0]);
      drag.moved = true;   // the finger left on the glass keeps dragging
    }
    if (pointers.size === 0) { drag = null; pinch = null; stage.classList.remove("dragging"); }
  };
  stage.addEventListener("click", (e) => {
    if (!swallowClick) return;
    swallowClick = false;
    e.stopPropagation();
    e.preventDefault();
  }, true);
  stage.addEventListener("pointerup", end);
  stage.addEventListener("pointercancel", end);
  // a press that leaves the stage before it turned into a drag was never captured
  stage.addEventListener("pointerleave", (e) => { if (!stage.hasPointerCapture(e.pointerId)) end(e); });
  stage.addEventListener("wheel", (e) => {
    e.preventDefault();
    const r = stageAt();
    const v = state.view;
    zoomTo(v.s * Math.exp(-e.deltaY * 0.0015), e.clientX - r.left, e.clientY - r.top, false, true);
  }, { passive: false });

  $("#zoom-in").addEventListener("click", () => zoomBy(1.4));
  $("#zoom-out").addEventListener("click", () => zoomBy(1 / 1.4));
  $("#zoom-fit").addEventListener("click", () => fitView(true));

  let resizeT;
  new ResizeObserver(([entry]) => {
    const box = entry.borderBoxSize?.[0];
    const r = box ? null : stage.getBoundingClientRect();
    stageBox.width = box ? box.inlineSize : r.width;
    stageBox.height = box ? box.blockSize : r.height;
    clearTimeout(resizeT);
    resizeT = setTimeout(() => {
      const map = state.result?.map;
      if (state.route?.floors.includes(state.floor?.floor)) { fitView(false); fitRoute(state.floor.floor, false); }
      else if (map && map.floor === state.floor?.floor) { fitView(false); focusRoom(map, false); }
      else if (state.view.s > state.view.fit * 1.05) {
        // zoomed in: the same spot stays in the middle, at the same scale
        const v = state.view, r = stageRect();
        const x = (r.width / 2 - v.tx) / v.s, y = (r.height / 2 - v.ty) / v.s;
        fitView(false);
        focusOn(x, y, v.s, false);
      } else fitView(false);
    }, 120);
  }).observe(stage);
}

/* ------------------------------------------------------------ phone: the sheet */
// On a phone the search and the answers are one sheet over the plan. It rests
// at three heights: "peek" shows the search alone, "half" shares the screen
// with the plan, "full" is for reading. Its head drags it; a tap on the handle
// steps it up, and from the top back to half.
const SNAPS = ["peek", "half", "full"];

function snapOffset(snap) {
  const sheet = $("#sheet");
  const h = sheet.offsetHeight;
  if (snap === "full") return 0;
  const head = $("#composer").offsetTop + $("#composer").offsetHeight;
  const peek = h - head - parseFloat(getComputedStyle(sheet).paddingBottom || 0);
  if (snap === "peek") return Math.max(0, peek);
  return Math.min(Math.max(0, h - Math.round(window.innerHeight * 0.5)), peek);
}

function setSnap(snap, animate = true) {
  if (!handset()) return;
  const sheet = $("#sheet");
  const prev = sheet.dataset.snap;
  sheet.dataset.snap = snap;
  sheet.classList.toggle("dragging", !animate);
  const off = snapOffset(snap);
  sheet.style.setProperty("--sheet-y", `${off}px`);
  // what the sheet will hide once it rests, so the plan can centre above it now
  const stage = $("#stage").getBoundingClientRect();
  const sheetTop = $(".app").getBoundingClientRect().bottom - sheet.offsetHeight + off;
  state.cover = Math.max(0, stage.bottom - sheetTop);
  const zoom = $(".zoom");
  if (!animate) zoom.style.transition = "none";
  $("#map").style.setProperty("--cover", `${state.cover}px`);
  if (!animate) requestAnimationFrame(() => zoom.style.removeProperty("transition"));
  const handle = $("#sheet-handle");
  handle.setAttribute("aria-label", snap === "full" ? t("Show the plan") : t("Show more of the answers"));
  handle.setAttribute("aria-expanded", String(snap === "full"));
  if (!animate) requestAnimationFrame(() => sheet.classList.remove("dragging"));
  // the answer's room stays in sight above the sheet
  const map = state.result?.map;
  if (prev !== snap && snap !== "full" && map && map.floor === state.floor?.floor) {
    focusRoom(map, animate, state.view.s);
  }
}

function setupSheet() {
  const sheet = $("#sheet");
  const handle = $("#sheet-handle");
  let drag = null;
  let swallowClick = false;

  const offsetNow = () => new DOMMatrixReadOnly(getComputedStyle(sheet).transform).m42;
  const begin = (e) => {
    if (!handset() || e.button > 0) return;
    swallowClick = false;
    // the field and the Find button keep their own taps
    if (e.target.closest("input, .btn-go")) return;
    drag = { id: e.pointerId, y0: e.clientY, off0: offsetNow(), moved: false, last: e.clientY, t: e.timeStamp, v: 0,
             max: snapOffset("peek") };
  };
  const move = (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const dy = e.clientY - drag.y0;
    if (!drag.moved) {
      if (Math.abs(dy) < 6) return;
      drag.moved = true;
      sheet.classList.add("dragging");
      e.target.setPointerCapture?.(e.pointerId);
    }
    const off = Math.min(Math.max(drag.off0 + dy, 0), drag.max);
    sheet.style.setProperty("--sheet-y", `${off}px`);
    const dt = e.timeStamp - drag.t;
    if (dt > 0) drag.v = (e.clientY - drag.last) / dt;
    drag.last = e.clientY; drag.t = e.timeStamp;
  };
  const end = (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const d = drag;
    drag = null;
    sheet.classList.remove("dragging");
    if (!d.moved) return;
    swallowClick = true;
    // where the flick would carry the sheet, then the nearest resting height
    const landing = offsetNow() + d.v * 180;
    const best = SNAPS.map((sn) => [sn, Math.abs(snapOffset(sn) - landing)]).sort((a, b) => a[1] - b[1])[0][0];
    setSnap(best);
  };
  [handle, $("#composer")].forEach((el) => {
    el.addEventListener("pointerdown", begin);
    el.addEventListener("pointermove", move);
    el.addEventListener("pointerup", end);
    el.addEventListener("pointercancel", end);
  });
  handle.addEventListener("click", () => {
    if (swallowClick) { swallowClick = false; return; }
    const snap = sheet.dataset.snap;
    setSnap(snap === "peek" ? "half" : snap === "half" ? "full" : "half");
  });
  // typing wants room: the sheet rises with the field above the keyboard
  $("#q").addEventListener("focus", () => { if (handset()) setSnap("full"); });

  let resizeT;
  const settle = () => {
    clearTimeout(resizeT);
    resizeT = setTimeout(() => {
      if (handset()) setSnap(sheet.dataset.snap || "half", false);
      else { state.cover = 0; sheet.style.removeProperty("--sheet-y"); }
    }, 60);
  };
  window.addEventListener("resize", settle);
  setSnap(sheet.dataset.snap || "half", false);
}

/* ------------------------------------------------------------ boot */
async function boot() {
  // on a phone the frame is fixed to the screen; a field brought into view or an
  // answer scrolled to must never slide it (and the bar with it) up
  const frame = $(".app");
  frame.addEventListener("scroll", () => { if (frame.scrollTop || frame.scrollLeft) frame.scrollTo(0, 0); });
  // the full hint is cut mid-word on the narrowest phones
  // (the Russian and the Kazakh one, on any phone)
  if (matchMedia(LANG === "en" ? "(max-width: 374px)" : "(max-width: 479px)").matches) $("#q").placeholder = t("Room, hall or office");
  renderExamples();
  setupSheet();
  setupPanZoom();
  $("#composer").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = $("#q");
    const text = input.value;
    input.value = "";
    ask(text);
  });
  $("#mine-clear").addEventListener("click", async () => {
    try { await fetch("/api/history", { method: "DELETE" }); } catch { return; }
    mine.history = [];
    renderMine();
  });
  $("#signout").addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" });
    window.location.replace("/login");
  });
  loadHeader();
  try {
    const data = await api("/api/map");
    state.floors = data.floors;
    state.grounds = data.grounds;
    translateMap(state.floors, state.grounds);
    openFloor(1);   // the whole campus, with floor 1 in the main building
    fillPlaces();
    predrawFloors();
  } catch (err) {
    showStageMsg(t("Couldn't load the floor plans ({error}).", { error: err.message }));
  }
  // the events page sends a press here: /?ask=<the event's title>
  const asked = new URLSearchParams(location.search).get("ask");
  if (asked) {
    history.replaceState(null, "", "/");
    ask(asked);
  }
}

boot();
