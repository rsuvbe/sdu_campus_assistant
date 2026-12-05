"use strict";

/* Your timetable (US17, US18): the week as the student portal draws it, days
   across and hours down; adding, editing and deleting a class; reading a
   screenshot of the portal's Course Schedule into classes; and the reminders.
   The server checks everything again (app/main.py). */

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const R = window.SDUReminders;
const SHORT = [t("Mo"), t("Tu"), t("We"), t("Th"), t("Fr"), t("Sa"), t("Su")];
const FIRST = 8 * 60 + 30;     // the portal's day: 08:30 ...
const LAST = 22 * 60 + 20;     // ... to 22:20
const hhmm = (n) => `${String(Math.floor(n / 60)).padStart(2, "0")}:${String(n % 60).padStart(2, "0")}`;

let classes = [];
let editing = null;            // the class the form changes, or null when it adds one
let shown = null;              // the class on the card

/* ---------------------------------------------------------------- loading */
async function boot() {
  // the server marks a visitor's page (<body data-visitor>, finish.css shows them #visitor),
  // and brings an account holder's week inside the page (#page-data): drawn at once
  if (document.body.hasAttribute("data-visitor")) return;
  setupReminders();
  const carried = $("#page-data");
  if (carried) {
    classes = JSON.parse(carried.textContent).classes;
    changed();
    loadRooms();
  } else {
    await loadWeek();
  }
  if (location.hash === "#import") openImport();
}

// the room picker on the form: not needed for the first paint
async function loadRooms() {
  try {
    const rooms = await fetch("/api/rooms");
    if (rooms.status === 401) { location.replace("/login?next=%2Fschedule"); return; }
    if (rooms.ok) $("#tt-rooms").innerHTML = (await rooms.json())
      .map((r) => `<option value="${esc(r.value)}" label="${esc(r.label)}"></option>`).join("");
  } catch { /* the form still takes a typed room; the server checks it */ }
}

// without the carried week (an old page from the cache): both at once, as before
async function loadWeek() {
  try {
    const [week, rooms] = await Promise.all([fetch("/api/schedule"), fetch("/api/rooms")]);
    if (week.status === 401) { location.replace("/login?next=%2Fschedule"); return; }
    if (!week.ok || !rooms.ok) throw new Error(`${(week.ok ? rooms : week).status}`);
    classes = (await week.json()).classes;
    $("#tt-rooms").innerHTML = (await rooms.json())
      .map((r) => `<option value="${esc(r.value)}" label="${esc(r.label)}"></option>`).join("");
    changed();
  } catch (err) {
    $("#sch-grid").innerHTML = `<p class="tt-empty">${esc(t("Couldn't load your timetable ({error}). Reload the page to try again.", { error: err.message }))}</p>`;
  }
}

// after any change: the grid, the next class, the reminders
function changed() {
  classes.sort((a, b) => a.day - b.day || a.start.localeCompare(b.start));
  renderGrid();
  renderNext();
  R.setClasses(classes);
  const n = classes.length;
  $("#sch-count").textContent = n ? tn(n, "{n} class a week · only you can see it", "{n} classes a week · only you can see it")
    : t("Only you can see it.");
}

/* ------------------------------------------------------------ the grid */
function parts(subject) {
  // "INF 304 [04-P]" -> the course and its group, as the portal prints them
  const m = /^(.*?)\s*\[([^\]]+)\]\s*$/.exec(subject);
  return m ? { name: m[1], group: m[2] } : { name: subject, group: "" };
}

function renderGrid() {
  const days = classes.some((c) => c.day === 6) ? 7 : 6;
  const starts = classes.map((c) => R.minutes(c.start));
  const ends = classes.map((c) => R.minutes(c.end));
  // whole portal hours, stretched to fit a class before 08:30 or after 22:20
  const first = Math.min(FIRST, ...starts.map((m) => FIRST - Math.ceil((FIRST - m) / 60) * 60));
  const slots = Math.ceil((Math.max(LAST, ...ends) - first) / 60);
  const today = R.campus().day;
  const next = R.nextClass(classes).next;

  let html = `<div class="sch-corner">${esc(t("Day/"))}<br>${esc(t("Hour"))}</div>`;
  for (let d = 0; d < days; d++) {
    html += `<div class="sch-dayhead${d === today ? " today" : ""}"><b>${SHORT[d]}</b><span>${esc(d === today ? t("Today") : t(R.DAY_NAMES[d]))}</span></div>`;
  }
  html += `<div class="sch-hours">${Array.from({ length: slots }, (_, i) =>
    `<div class="sch-hour"><b>${hhmm(first + i * 60)}</b><span>${hhmm(first + i * 60 + 50)}</span></div>`).join("")}</div>`;
  for (let d = 0; d < days; d++) {
    const mine = classes.filter((c) => c.day === d);
    html += `<div class="sch-col${d === today ? " today" : ""}" data-day="${d}">`;
    for (let i = 0; i < slots; i++) {
      const at = hhmm(first + i * 60);
      html += `<button type="button" class="sch-slot" data-day="${d}" data-at="${at}" aria-label="${esc(t("Add a class on {day} at {time}", { day: t(R.DAY_NAMES[d]), time: at }))}"></button>`;
    }
    for (const { c, lane, lanes } of placed(mine)) {
      const top = (R.minutes(c.start) - first) / 60;
      const len = (R.minutes(c.end) - R.minutes(c.start)) / 60;
      const { name, group } = parts(c.subject);
      // an hour or less: the row already says when, so the room keeps the space
      const short = len <= 1 ? " short" : "";
      html += `<button type="button" class="sch-class${short}${c.on_campus === false ? " away" : ""}${next && next.class_id === c.class_id ? " next" : ""}"
        data-id="${c.class_id}"
        style="--top:${top};--len:${len};--lane:${lane};--lanes:${lanes}"
        aria-label="${esc(t("{subject}, {day} {start} to {end}, {room}", { subject: c.subject, day: c.day_name, start: c.start, end: c.end, room: c.room_label }))}">
        <span class="sch-code">${esc(name)}${group ? ` <i>[${esc(group)}]</i>` : ""}</span>
        <span class="sch-room"><svg class="i" aria-hidden="true"><use href="#i-pin"/></svg>${esc(c.room_label)}</span>
        <span class="sch-span">${esc(c.start)}–${esc(c.end)}</span>
      </button>`;
    }
    html += `</div>`;
  }
  const grid = $("#sch-grid");
  grid.style.setProperty("--days", days);
  grid.style.setProperty("--slots", slots);
  grid.dataset.first = first;
  grid.innerHTML = html;
  grid.querySelectorAll(".sch-slot").forEach((b) => b.addEventListener("click", () =>
    openForm(null, { day: +b.dataset.day, start: b.dataset.at })));
  grid.querySelectorAll(".sch-class").forEach((b) => b.addEventListener("click", () => openCard(+b.dataset.id)));
  $("#sch-hint").textContent = classes.length
    ? t("Tap a class for the way to it, or an empty hour to add one there.")
    : t("Your week is empty. Import a screenshot of the portal's Course Schedule, or tap an hour to add a class.");
  drawNow();
  scrollToToday();
}

/* Classes that overlap share their column side by side. */
function placed(list) {
  const out = [];
  let group = [], end = -1;
  const flush = () => {
    const lanes = [];
    for (const c of group) {
      let lane = lanes.findIndex((e) => e <= R.minutes(c.start));
      if (lane < 0) { lane = lanes.length; lanes.push(0); }
      lanes[lane] = R.minutes(c.end);
      out.push({ c, lane, lanes: 0 });
    }
    out.slice(-group.length).forEach((p) => { p.lanes = lanes.length; });
    group = [];
  };
  for (const c of list) {
    if (group.length && R.minutes(c.start) >= end) flush();
    group.push(c);
    end = Math.max(end, R.minutes(c.end));
  }
  if (group.length) flush();
  return out;
}

// the line across today at this minute
function drawNow() {
  document.querySelector(".sch-now")?.remove();
  const col = document.querySelector(".sch-col.today");
  if (!col) return;
  const first = +$("#sch-grid").dataset.first;
  const at = (R.campus().minute - first) / 60;
  const slots = +$("#sch-grid").style.getPropertyValue("--slots");
  if (at < 0 || at > slots) return;
  const line = document.createElement("div");
  line.className = "sch-now";
  line.style.setProperty("--top", at);
  line.setAttribute("aria-hidden", "true");
  col.append(line);
}

let scrolled = false;
function scrollToToday() {
  if (scrolled) return;
  scrolled = true;
  const box = $("#sch-scroll");
  const col = document.querySelector(".sch-col.today");
  if (col && box.scrollWidth > box.clientWidth) box.scrollLeft = Math.max(0, col.offsetLeft - 64 - 8);
}

/* ----------------------------------------------------------- next class */
function renderNext() {
  const box = $("#sch-next");
  const { onNow, next, at } = R.nextClass(classes);
  if (!next) { box.hidden = true; return; }
  const when = R.whenSaid(at);
  const away = next.on_campus === false;
  box.innerHTML = `
    <div class="sch-next-text">
      <p class="field-label">${esc(t("Your next class"))}${onNow ? ` · ${esc(t("on now: {subject} until {end}", { subject: onNow.subject, end: onNow.end }))}` : ""}</p>
      <p class="sch-next-title">${esc(next.subject)}</p>
      <p class="sch-next-when">${esc(when[0].toUpperCase() + when.slice(1))}, ${esc(next.start)}–${esc(next.end)} · <b>${esc(next.room_label)}</b> · ${esc(next.where)}</p>
    </div>
    ${away ? "" : `<a class="btn-go" href="${R.NEXT_ROUTE}">${esc(t("How do I get there"))}<svg class="i" aria-hidden="true"><use href="#i-right"/></svg></a>`}`;
  box.hidden = false;
}

// once a minute: the line moves, and a class that has begun hands "next" on
setInterval(() => { drawNow(); renderNext(); }, 60e3);

/* ----------------------------------------------------------- dialogs */
function openDialog(d) {
  if (!d.open) d.showModal();
}
document.querySelectorAll("dialog").forEach((d) => {
  d.addEventListener("click", (e) => {
    // a press on the backdrop, or on a close button
    if (e.target === d || e.target.closest("[data-close]")) d.close();
  });
});

function openCard(id) {
  shown = classes.find((c) => c.class_id === id);
  if (!shown) return;
  const c = shown;
  $("#cc-day").textContent = c.day_name;
  $("#cc-title").textContent = c.subject;
  $("#cc-time").textContent = `${c.start}–${c.end}`;
  $("#cc-room").textContent = c.room_label;
  $("#cc-where").textContent = c.where;
  const route = $("#cc-route");
  route.hidden = c.on_campus === false;
  route.href = R.routeTo(c);
  const del = $("#cc-delete");
  del.textContent = t("Delete");
  delete del.dataset.sure;
  openDialog($("#class-card"));
}

$("#cc-edit").addEventListener("click", () => {
  $("#class-card").close();
  openForm(shown);
});

$("#cc-delete").addEventListener("click", async (e) => {
  const button = e.currentTarget;
  if (!button.dataset.sure) {             // a second press deletes
    button.dataset.sure = "1";
    button.textContent = t("Press again to delete");
    return;
  }
  try {
    const res = await fetch(`/api/schedule/${shown.class_id}`, { method: "DELETE" });
    if (res.status === 401) { location.replace("/login?next=%2Fschedule"); return; }
    if (!res.ok && res.status !== 404) throw new Error(res.statusText);
    classes = classes.filter((c) => c.class_id !== shown.class_id);
    $("#class-card").close();
    changed();
  } catch (err) {
    button.textContent = t("Couldn't delete ({error})", { error: err.message });
  }
});

/* ------------------------------------------------------- add or edit */
function openForm(entry, preset = {}) {
  editing = entry ? entry.class_id : null;
  ttClear();
  $("#tt-form-title").textContent = entry ? t("Edit the class") : t("Add a class");
  $("#tt-submit").textContent = entry ? t("Save changes") : t("Add class");
  $("#tt-subject").value = entry ? entry.subject : "";
  $("#tt-day").value = entry ? entry.day : (preset.day ?? R.campus().day % 7);
  $("#tt-start").value = entry ? entry.start : (preset.start || "");
  $("#tt-end").value = entry ? entry.end : (preset.start ? hhmm(R.minutes(preset.start) + 50) : "");
  $("#tt-room").value = entry ? entry.room_value : "";
  openDialog($("#class-form"));
  $("#tt-subject").focus();
}

function ttClear() {
  $("#tt-error").hidden = true;
  document.querySelectorAll(".tt-form .field").forEach((f) => f.classList.remove("bad"));
}

function ttError(message, field) {
  const box = $("#tt-error");
  box.textContent = message;
  box.hidden = false;
  const wrap = field && $(`#tt-field-${field}`);
  if (wrap) { wrap.classList.add("bad"); wrap.querySelector("input, select").focus(); }
}

async function saveClass(event) {
  event.preventDefault();
  ttClear();
  const body = { subject: $("#tt-subject").value.trim(), day: Number($("#tt-day").value),
                 start: $("#tt-start").value, end: $("#tt-end").value, room: $("#tt-room").value.trim() };
  if (!body.subject) return ttError(t("Enter the subject."), "subject");
  if (!body.start) return ttError(t("Enter when the class starts."), "start");
  if (!body.end) return ttError(t("Enter when the class ends."), "end");
  if (body.end <= body.start) return ttError(t("A class has to end after it starts."), "end");
  if (!body.room) return ttError(t("Choose the room."), "room");

  const button = $("#tt-submit");
  button.disabled = true;
  try {
    const res = await fetch(editing ? `/api/schedule/${editing}` : "/api/schedule", {
      method: editing ? "PUT" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (res.ok) {
      classes = classes.filter((c) => c.class_id !== data.class_id).concat(data);
      $("#class-form").close();
      changed();
    } else if (res.status === 401) {
      location.replace("/login?next=%2Fschedule");
    } else {
      const d = data.detail;
      if (d && typeof d === "object") ttError(d.message, d.field);
      else ttError(typeof d === "string" ? d : t("Something went wrong. Try again."));
    }
  } catch (err) {
    ttError(t("Couldn't reach the server ({error}).", { error: err.message }));
  }
  button.disabled = false;
}

$("#tt-form").addEventListener("submit", saveClass);
$("#open-add").addEventListener("click", () => openForm(null));

/* ------------------------------------------- the calendar subscription */
/* One link per account that a calendar app reads again by itself: Google
   through its "add by URL" page, an iPhone, a Mac or Outlook through webcal://.
   The reminder time chosen here goes with it, and the link stays the same. */
let feed = null;

function showFeed(next) {
  feed = next;
  $("#rm-google").href = feed.google;
  $("#rm-webcal").href = feed.webcal;
}

function feedState(text) { $("#rm-sub-state").textContent = text; }

async function loadFeed() {
  try {
    const res = await fetch("/api/calendar/subscription");
    if (!res.ok) throw new Error(String(res.status));
    showFeed(await res.json());
    if (feed.lead !== R.settings().lead) saveFeedLead(R.settings().lead, true);
  } catch {
    feedState(t("The calendar link couldn't be loaded. Reload the page to try again."));
  }
}

async function saveFeedLead(minutes, quiet = false) {
  try {
    const res = await fetch("/api/calendar/subscription", {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ lead: minutes }),
    });
    if (!res.ok) throw new Error(String(res.status));
    showFeed(await res.json());
    if (!quiet) feedState(t("Your calendar will remind you {n} minutes before each class, once it next reads the link.", { n: minutes }));
  } catch {
    feedState(t("Couldn't save the reminder time for your calendar."));
  }
}

$("#rm-copy").addEventListener("click", async () => {
  if (!feed) return;
  try {
    await navigator.clipboard.writeText(feed.url);
    feedState(t("Link copied. In your calendar, add a calendar “from URL” (or “by subscription”) and paste it."));
  } catch {
    window.prompt(t("Copy the link:"), feed.url);
  }
});

$("#rm-reset").addEventListener("click", async () => {
  if (!confirm(t("Make a new link? Calendars subscribed with the old one stop getting your week; subscribe again with the new one."))) return;
  try {
    const res = await fetch("/api/calendar/subscription/reset", { method: "POST" });
    if (!res.ok) throw new Error(String(res.status));
    showFeed(await res.json());
    feedState(t("A new link is ready. The old one no longer works."));
  } catch {
    feedState(t("Couldn't make a new link. Try again."));
  }
});

/* --------------------------------------------------------- reminders */
function setupReminders() {
  loadFeed();
  const lead = $("#rm-lead");
  const toggle = $("#rm-toggle");
  const s = R.settings();
  lead.value = String(s.lead);
  const paint = () => {
    const { on, lead: mins } = R.settings();
    toggle.setAttribute("aria-pressed", String(on));
    toggle.querySelector("span").textContent = on ? t("Turn off reminders") : t("Turn on reminders");
    $("#rm-ics").href = `/api/schedule.ics?lead=${mins}`;
    const perm = "Notification" in window ? Notification.permission : "unsupported";
    $("#rm-state").textContent = !on ? t("Reminders are off.")
      : perm === "granted" ? t("On: a notification and a note on the page {n} minutes before each class.", { n: mins })
      : perm === "denied" ? t("On, as a note on the page {n} minutes before each class. Notifications are blocked for this site in your browser's settings.", { n: mins })
      : perm === "unsupported" ? t("On, as a note on the page {n} minutes before each class. This browser can't show notifications; add the calendar file for those.", { n: mins })
      : t("On, as a note on the page {n} minutes before each class.", { n: mins });
  };
  lead.addEventListener("change", () => {
    R.save({ lead: Number(lead.value) });
    paint();
    saveFeedLead(Number(lead.value));
  });
  toggle.addEventListener("click", async () => {
    const on = !R.settings().on;
    if (on) await R.askPermission();
    R.save({ on });
    paint();
  });
  paint();
}

/* ------------------------------------------------- import a screenshot */
const TESSERACT = "https://cdn.jsdelivr.net/npm/tesseract.js@5.1.1/dist/tesseract.min.js";
let reviewRows = [];
let cutOff = false;
let shotUrl = null;

function openImport() {
  importStep("pick");
  $("#im-file").value = "";
  openDialog($("#import"));
}
// the text reader (about 4 MB, once) loads while the screenshot is chosen: from
// the moment the file picker is asked for, or a picture is dragged over
const warmOnce = () => warmReader().catch(() => { reader = null; });
$("#im-file").addEventListener("click", warmOnce);
$("#im-drop").addEventListener("dragenter", warmOnce);

/* The text reader, started as the dialog opens and kept until a reading ends.
   `onReaderLog` is where its progress goes, set by the reading under way. */
let reader = null;
let onReaderLog = () => {};
function warmReader() {
  reader ??= loadScript(TESSERACT).then(async () => {
    const worker = await Tesseract.createWorker("eng", 1, { logger: (m) => onReaderLog(m) });
    await worker.setParameters({ tessedit_pageseg_mode: "11" });
    return worker;
  });
  return reader;
}
$("#open-import").addEventListener("click", openImport);
$("#im-again").addEventListener("click", () => { importStep("pick"); $("#im-file").value = ""; });

function importStep(step) {
  $("#im-pick").hidden = step !== "pick";
  $("#im-work").hidden = step !== "work";
  $("#im-review").hidden = step !== "review";
}

function progress(fraction, text) {
  $("#im-bar").style.width = `${Math.round(fraction * 100)}%`;
  if (text) $("#im-status").textContent = text;
}

$("#im-file").addEventListener("change", (e) => { if (e.target.files[0]) readShot(e.target.files[0]); });
const drop = $("#im-drop");
["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((t) => drop.addEventListener(t, () => drop.classList.remove("over")));
drop.addEventListener("drop", (e) => {
  e.preventDefault();
  const file = [...(e.dataTransfer?.files || [])].find((f) => f.type.startsWith("image/"));
  if (file) readShot(file);
});
document.addEventListener("paste", (e) => {
  if (!$("#import").open || $("#im-pick").hidden) return;
  const item = [...(e.clipboardData?.items || [])].find((i) => i.type.startsWith("image/"));
  if (item) { e.preventDefault(); readShot(item.getAsFile()); }
});

function loadScript(src) {
  return new Promise((resolve, reject) => {
    if (window.Tesseract) { resolve(); return; }
    const s = document.createElement("script");
    s.src = src;
    s.onload = resolve;
    s.onerror = () => reject(new Error(t("couldn't load the text reader")));
    document.head.append(s);
  });
}

function imageOf(file) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error(t("that file isn't a picture this browser can open")));
    img.src = URL.createObjectURL(file);
  });
}

async function readShot(file) {
  importStep("work");
  progress(0.02, t("Opening the picture…"));
  let worker = null;
  try {
    const img = await imageOf(file);
    if (shotUrl) URL.revokeObjectURL(shotUrl);
    shotUrl = img.src;
    const canvas = document.createElement("canvas");
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(img, 0, 0);
    // a screenshot of the portal in a dark mode is turned back to light first
    const pixels = ScheduleOCR.undark(ctx.getImageData(0, 0, canvas.width, canvas.height));

    const found0 = ScheduleOCR.findGrid(pixels);
    if (!found0) throw new Error(t("no timetable table found in it. Take the screenshot of the portal's Course Schedule, with the whole table in view"));

    /* Only the table is read. A phone's screenshot is mostly something else (the
       browser, the portal's menu) and its table is small: cut out, it can be made
       larger for the same work. */
    const pad = 4;
    const x0 = Math.max(0, Math.floor(found0.xs[0]) - pad), y0 = Math.max(0, Math.floor(found0.ys[0]) - pad);
    const x1 = Math.min(canvas.width, Math.ceil(found0.xs[found0.xs.length - 1]) + pad + 1);
    const y1 = Math.min(canvas.height, Math.ceil(found0.ys[found0.ys.length - 1]) + pad + 1);
    const table = ScheduleOCR.crop(pixels, x0, y0, x1 - x0, y1 - y0);
    // a table that runs off the picture (a phone held sideways, a short screen)
    // is read as far as it goes, and the review says the rest wasn't in it
    cutOff = ScheduleOCR.runsOff(pixels, found0);
    // or it ends at the picture's edge before the portal's last hour (21:30) does
    const atEdge = y1 >= canvas.height - 1 - pad;
    const grid = { xs: found0.xs.map((x) => x - x0), ys: found0.ys.map((y) => y - y0) };
    /* Small text reads better larger, by a whole factor, which keeps every
       letter's strokes the same width. How much larger depends on the picture:
       one blurred by a phone's zoom reads best about 2400 pixels across, a sharp
       one from a computer about 1600. The first reading is kept when every class
       in it has a room that looks like one and its group; otherwise the table is
       read at the other size too, and the better reading kept. */
    const scales = [...new Set([2400, 1600].map((n) => Math.max(1, Math.min(4, Math.round(n / table.width)))))];
    const inks = ScheduleOCR.inkMap(table);

    progress(0.08, t("Loading the text reader (once, about 4 MB)…"));
    let pass = 0;
    onReaderLog = (m) => {
      const share = 0.65 / scales.length, from = 0.25 + pass * share;
      const n = Math.round(((pass + m.progress) / scales.length) * 100);
      if (m.status === "recognizing text") progress(from + m.progress * share, t("Reading the timetable… {n}%", { n }));
      else if (/load/.test(m.status)) progress(0.08 + (m.progress || 0) * 0.17);
    };
    worker = await warmReader();
    reader = null;   // this reading has it now, and ends it
    let best = null;
    for (const scale of scales) {
      const ready = ScheduleOCR.prepare(table, scale, inks);
      const big = document.createElement("canvas");
      big.width = ready.width;
      big.height = ready.height;
      big.getContext("2d").putImageData(new ImageData(ready.data, ready.width, ready.height), 0, 0);
      const { data } = await worker.recognize(big);
      const words = data.words.map((w) => ({ text: w.text, bbox: w.bbox }));
      const read = ScheduleOCR.readTable(words, grid, scale);
      read.score = ScheduleOCR.score(read.classes);
      if (!best || read.score > best.score) best = read;
      pass++;
      if (read.classes.length && read.score === read.classes.length * 2.5) break;   // clean: no need
    }
    const { classes: found, problem } = best;
    if (atEdge && best.lastHour && best.lastHour < "21:30") cutOff = true;
    if (problem) throw new Error(t(problem).replace(/\.$/, "").toLowerCase());
    if (!found.length) throw new Error(t("no classes found in the table"));

    progress(0.95, t("Finding the rooms on the plans…"));
    const res = await fetch("/api/schedule/rooms", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(found.map((c) => ({ room: c.room || "" }))),
    });
    const rooms = res.ok ? await res.json() : found.map((c) => ({ on_campus: false, room_value: c.room, where: "" }));
    // a room that isn't in the directory can't be saved (US17): that class waits
    // unticked until a room from the list is chosen for it
    // and two hours of one class the server found in one room (a hall read "I 110"
    // in one hour and "I 111" in the next) are one class again
    reviewRows = ScheduleOCR.join(found.map((c, i) => ({ ...c, ...rooms[i], keep: !!rooms[i].on_campus })));
    showReview();
  } catch (err) {
    importStep("pick");
    const lead = $("#im-pick .auth-lead");
    lead.dataset.text ??= lead.innerHTML;
    lead.innerHTML = `<span class="form-error">${esc(t("Couldn't read it: {error}.", { error: err.message }))}</span> ${lead.dataset.text}`;
  } finally {
    onReaderLog = () => {};
    if (worker) worker.terminate();
  }
}

function showReview() {
  importStep("review");
  const n = reviewRows.length;
  const away = reviewRows.filter((r) => !r.on_campus).length;
  $("#im-found").textContent = tn(n, "Found {n} class. Check them against your screenshot and put right anything read wrong.",
    "Found {n} classes. Check them against your screenshot and put right anything read wrong.")
    + (away ? " " + tn(away, "{n} room isn't in the room directory (an online class, another building): choose a room from the list to keep it, or leave it out.",
      "{n} rooms aren't in the room directory (an online class, another building): choose a room from the list to keep them, or leave them out.") : "")
    + (cutOff ? " " + t("The table runs off the edge of the screenshot, so the hours or days past it aren't here. Take another screenshot of the rest and add it to these.") : "");
  $("#im-shot").innerHTML = `<img src="${shotUrl}" alt="${esc(t("Your screenshot"))}">`;
  $("#im-mode").hidden = !classes.length;
  $("#im-error").hidden = true;
  $("#im-rows").innerHTML = reviewRows.map((r, i) => `
    <tr data-row="${i}">
      <td><input type="checkbox" data-f="keep" ${r.keep ? "checked" : ""} aria-label="${esc(t("Keep this class"))}"></td>
      <td><input type="text" data-f="subject" maxlength="80" value="${esc(r.subject + (r.section ? ` [${r.section}]` : ""))}" aria-label="${esc(t("Subject"))}"></td>
      <td><select data-f="day" aria-label="${esc(t("Day"))}">${SHORT.map((d, k) => `<option value="${k}"${k === r.day ? " selected" : ""}>${d}</option>`).join("")}</select></td>
      <td><input type="time" data-f="start" value="${esc(r.start)}" aria-label="${esc(t("Starts"))}"></td>
      <td><input type="time" data-f="end" value="${esc(r.end)}" aria-label="${esc(t("Ends"))}"></td>
      <td><input type="text" data-f="room" list="tt-rooms" maxlength="80" value="${esc(r.room_value)}" aria-label="${esc(t("Room"))}">
          <span class="im-where${r.on_campus ? "" : " away"}">${esc(r.on_campus ? r.where : t("Not in the room directory"))}</span></td>
    </tr>`).join("");
}

// an edit in the review table goes back into its row; a room is looked up again
let lookup = null;
$("#im-rows").addEventListener("input", (e) => {
  const tr = e.target.closest("tr");
  if (!tr) return;
  const row = reviewRows[+tr.dataset.row];
  const f = e.target.dataset.f;
  if (f === "keep") row.keep = e.target.checked;
  else if (f === "day") row.day = Number(e.target.value);
  else if (f === "subject") { row.subject = e.target.value; row.section = null; }
  else if (f === "room") {
    row.room_value = e.target.value;
    clearTimeout(lookup);
    lookup = setTimeout(async () => {
      const res = await fetch("/api/schedule/rooms", { method: "POST", headers: { "Content-Type": "application/json" },
                                                       body: JSON.stringify([{ room: row.room_value }]) });
      if (!res.ok) return;
      const [found] = await res.json();
      row.on_campus = found.on_campus;
      if (found.on_campus) row.room_value = found.room_value;
      const where = tr.querySelector(".im-where");
      where.textContent = found.on_campus ? found.where : t("Not in the room directory");
      where.classList.toggle("away", !found.on_campus);
      // a room from the list now: the class can be kept
      if (found.on_campus && !row.keep) { row.keep = true; tr.querySelector('[data-f="keep"]').checked = true; tr.classList.remove("off"); }
    }, 350);
  } else row[f] = e.target.value;
  tr.classList.toggle("off", !row.keep);
});

$("#im-save").addEventListener("click", async () => {
  const keep = reviewRows.map((r, i) => ({ r, i })).filter(({ r }) => r.keep);
  const box = $("#im-error");
  box.hidden = true;
  document.querySelectorAll("#im-rows tr").forEach((tr) => tr.classList.remove("bad"));
  if (!keep.length) { box.textContent = t("Tick at least one class to save."); box.hidden = false; return; }
  const roomless = keep.find(({ r }) => !r.on_campus);
  if (roomless) {
    document.querySelector(`#im-rows tr[data-row="${roomless.i}"]`)?.classList.add("bad");
    box.textContent = t("{subject}: choose its room from the list, or untick it.", { subject: roomless.r.subject });
    box.hidden = false;
    return;
  }
  const replace = !classes.length || document.querySelector('input[name="im-mode"]:checked').value === "replace";
  const body = {
    replace,
    classes: keep.map(({ r }) => ({ subject: r.subject + (r.section ? ` [${r.section}]` : ""), day: r.day,
                                    start: r.start, end: r.end, room: r.room_value })),
  };
  const button = $("#im-save");
  button.disabled = true;
  try {
    const res = await fetch("/api/schedule/import", { method: "POST", headers: { "Content-Type": "application/json" },
                                                       body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (res.ok) {
      classes = data.classes;
      $("#import").close();
      changed();
    } else {
      const d = data.detail;
      const at = d && typeof d === "object" && d.row != null ? keep[d.row] : null;
      if (at) document.querySelector(`#im-rows tr[data-row="${at.i}"]`)?.classList.add("bad");
      box.textContent = (d && d.message) || (typeof d === "string" ? d : t("Something went wrong. Try again."));
      box.hidden = false;
    }
  } catch (err) {
    box.textContent = t("Couldn't reach the server ({error}).", { error: err.message });
    box.hidden = false;
  }
  button.disabled = false;
});

boot();
