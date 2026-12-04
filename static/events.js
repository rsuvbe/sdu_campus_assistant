"use strict";

/* The events page (US19, US20): what is coming up, soonest first. The
   search box and the period go to the server, which asks the events table; the
   page shows the answer. A row goes to the map and asks about that event, so its
   room lights up on the plan and its card comes up in the answers.

   Most events are copied from SDU Life (life.sdu.edu.kz) by the server, at most
   every half hour. Their title and description are changed on SDU Life; an
   administrator can only correct their place and times from the poster here.

   Below the events, the university's own news from sdu.edu.kz. An administrator
   (CAMPUS_ADMINS on the server) also gets Add, Edit and Delete, and can start an
   event from a news story. */

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const icon = (name, cls = "i") => `<svg class="${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;

const EVENT_TYPING_DELAY = 200;
const eventsView = {
  seq: 0,          // the request on its way; an older answer that comes back late is dropped
  timer: null,
  ranges: null,    // today, this week and this month as the server counts them
  chip: "",        // the period chip pressed: "" for all, null once the dates are set by hand
};

function setupEvents() {
  const from = $("#ev-from"), to = $("#ev-to");
  $("#ev-q").addEventListener("input", () => {
    clearTimeout(eventsView.timer);
    eventsView.timer = setTimeout(loadEvents, EVENT_TYPING_DELAY);
  });
  [from, to].forEach((input) => input.addEventListener("change", () => {
    eventsView.chip = null;
    loadEvents();
  }));
  $("#ev-filter").querySelectorAll(".chip").forEach((chip) => chip.addEventListener("click", () => {
    const key = chip.dataset.range;
    const range = eventsView.ranges?.[key];
    if (key && !range) return;       // the first answer has not come back yet
    from.value = range ? range.from : "";
    to.value = range ? range.to : "";
    eventsView.chip = key;
    loadEvents();
  }));
}

async function loadEvents() {
  clearTimeout(eventsView.timer);
  const seq = ++eventsView.seq;
  const list = $("#ev-list");
  const params = new URLSearchParams();
  const fields = { q: $("#ev-q").value.trim(), from: $("#ev-from").value, to: $("#ev-to").value };
  Object.entries(fields).forEach(([key, value]) => { if (value) params.set(key, value); });

  // a chip shows the period in force: all when no dates are set, none once they are typed in
  const pressed = eventsView.chip ?? (fields.from || fields.to ? null : "");
  $("#ev-filter").querySelectorAll(".chip").forEach((chip) =>
    chip.setAttribute("aria-pressed", String(chip.dataset.range === pressed)));

  let data;
  try {
    const res = await fetch(`/api/events?${params}`);
    if (res.status === 401) { window.location.replace("/login?next=%2Fevents"); return; }
    if (res.status === 400) {
      const { detail } = await res.json();
      if (seq === eventsView.seq) showEventsMessage(detail?.message || t("Those dates can't be used."));
      return;
    }
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    data = await res.json();
  } catch (err) {
    if (seq === eventsView.seq) {
      showEventsMessage(t("Couldn't load the events ({error}). Check your connection and try again.", { error: err.message }), true);
    }
    return;
  }
  if (seq !== eventsView.seq) return;

  eventsView.ranges = data.ranges;
  showSources(data.sources || []);
  $("#ev-controls").hidden = !data.total;     // nothing to search in an empty list
  $("#ev-count").textContent = !data.total ? ""
    : data.count === data.total ? tn(data.count, "{n} event upcoming", "{n} events upcoming")
    : tn(data.total, "{count} of {n} upcoming event", "{count} of {n} upcoming events", { count: data.count });

  shownEvents = data.events;
  if (data.events.length) {
    list.innerHTML = `<ul class="dir-list">${data.events.map(eventRow).join("")}</ul>`;
    list.querySelectorAll("[data-ev-edit]").forEach((b) => b.addEventListener("click", () =>
      openEventForm(shownEvents.find((e) => e.event_id === b.dataset.evEdit))));
    list.querySelectorAll("[data-ev-delete]").forEach((b) => b.addEventListener("click", () => deleteEvent(b)));
    list.querySelectorAll("[data-ev-uncorrect]").forEach((b) => b.addEventListener("click", () => uncorrectEvent(b)));
  } else if (data.total) {
    // events exist, but the search or the dates took every one of them out
    list.innerHTML = `<div class="ev-empty">
      <p><b>${esc(t("No upcoming events match."))}</b> ${esc(t("Try another word, or a longer period."))}</p>
      <button type="button" class="btn-line" data-ev-clear>${esc(t("Clear search and dates"))}</button></div>`;
    list.querySelector("[data-ev-clear]").addEventListener("click", () => {
      $("#ev-q").value = $("#ev-from").value = $("#ev-to").value = "";
      eventsView.chip = "";
      loadEvents();
      $("#ev-q").focus();
    });
  } else {
    list.innerHTML = `<div class="ev-empty"><p><b>${esc(t("No upcoming events yet."))}</b> ${esc(t("They'll appear here, soonest first, as SDU Life announces them. Until then, the university's latest news is below."))}</p></div>`;
  }
}

// where the events come from, and when they were last copied
function showSources(sources) {
  const box = $("#ev-source");
  const life = sources[0];
  box.hidden = !life;
  if (!life) return;
  const source = `<a href="${esc(life.url)}" target="_blank" rel="noopener noreferrer">${esc(life.name)}</a>`;
  const from = life.synced_at
    ? esc(t("From {source}, copied {when}", { when: eventStamp(life.synced_at) })).replace("{source}", source)
    : esc(t("From {source}")).replace("{source}", source);
  box.innerHTML = `${icon("refresh")}<span>${from}${
    life.stale ? esc(t(" · it couldn't be reached just now")) : ""}</span>${
    admin ? `<button type="button" class="btn-text" data-ev-sync>${esc(t("Update now"))}</button>` : ""}`;
  box.querySelector("[data-ev-sync]")?.addEventListener("click", syncNow);
}

// "2026-11-11 14:05" → "today at 14:05", or "11 Nov at 14:05"
function eventStamp(stamp) {
  const [day, time] = stamp.split(" ");
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Almaty" });
  if (day === today) return t("today at {time}", { time });
  const d = new Date(`${day}T00:00`);
  return t("{day} {month} at {time}", { day: d.getDate(), month: d.toLocaleString(LOCALE, { month: "short" }), time });
}

async function syncNow(e) {
  const button = e.currentTarget;
  button.disabled = true;
  button.textContent = t("Updating…");
  const res = await fetch("/api/events/sync", { method: "POST" }).catch(() => null);
  if (res && res.ok) { loadEvents(); return; }
  button.disabled = false;
  button.textContent = t("Couldn't update. Try again");
}

// a message where the list would be: the server's own words for a bad date, or a failed request
function showEventsMessage(text, retry = false) {
  $("#ev-count").textContent = "";
  $("#ev-list").innerHTML = `<div class="ev-error" role="alert">${icon("alert")}<span>${esc(text)}</span></div>${
    retry ? `<button type="button" class="btn-line ev-retry" data-ev-retry>${esc(t("Try again"))}</button>` : ""}`;
  $("#ev-list [data-ev-retry]")?.addEventListener("click", loadEvents);
}

function eventRow(ev) {
  const [weekday, dayNum, month] = ev.date.split(" ");
  const where = ev.where ? `, ${ev.where}` : "";
  const more = [
    ev.link ? `<a class="btn-text ev-link" href="${esc(ev.link)}" target="_blank" rel="noopener noreferrer">${
      esc(ev.source === "sdulife" ? t("On SDU Life") : t("Announcement"))}${icon("out-link")}</a>` : "",
    admin && ev.editable ? `<button type="button" class="btn-text" data-ev-edit="${esc(ev.event_id)}">${esc(t("Edit"))}</button>
      <button type="button" class="btn-text" data-ev-delete="${esc(ev.event_id)}">${esc(t("Delete"))}</button>` : "",
    admin && ev.source ? `<button type="button" class="btn-text" data-ev-edit="${esc(ev.event_id)}">${esc(t("Correct place and time"))}</button>${
      ev.corrected ? `<button type="button" class="btn-text" data-ev-uncorrect="${esc(ev.event_id)}">${esc(t("Undo correction"))}</button>` : ""}` : "",
  ].join("");
  return `<li class="ev-item reveal"><a class="dir-row ev-row${ev.on_now ? " open" : ""}" href="/?ask=${encodeURIComponent(ev.ask)}"
      title="${esc(ev.title)}${where ? ` (${esc(ev.where)})` : ""}"
      aria-label="${esc(`${ev.title}, ${ev.date}, ${ev.time}, ${ev.place}${where}${ev.organizer ? `, ${t("by {name}", { name: ev.organizer })}` : ""}${ev.on_now ? `, ${t("on now")}` : ""}`)}">
      <span class="ev-date"><span>${esc(weekday)}</span><b>${esc(dayNum)}</b><span>${esc(month)}</span></span>
      <span class="dir-text ev-text"><b>${esc(ev.title)}</b><span class="where">${esc(ev.place)}${
        ev.where ? ` <span class="ev-spot">${icon("pin")}${esc(ev.where)}</span>` : ""} · ${esc(ev.time)}${
        ev.organizer ? ` · ${esc(ev.organizer)}` : ""}${ev.corrected ? ` · <span class="ev-fixed">${esc(t("checked against the poster"))}</span>` : ""}</span>${
        ev.description ? `<span class="ev-desc">${esc(ev.description)}</span>` : ""}</span>
      ${ev.on_now ? `<span class="state">${esc(t("On now"))}</span>` : ""}</a>
      ${more ? `<div class="ev-more">${more}</div>` : ""}</li>`;
}

/* ------------------------------------------------------- news from SDU */
let news = [];

async function loadNews() {
  const list = $("#news-list");
  try {
    const res = await fetch("/api/news");
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    const data = await res.json();
    news = data.items;
    list.removeAttribute("aria-busy");
    if (!news.length) {
      list.innerHTML = `<li class="ev-empty"><p>${esc(t("The university's site couldn't be reached just now."))} <a href="${esc(data.source)}" target="_blank" rel="noopener noreferrer">${esc(t("Open sdu.edu.kz for its news."))}</a></p></li>`;
      return;
    }
    list.innerHTML = news.map(newsItem).join("");
    // a picture that can't be had gets the same plain cover as a story with none
    const plain = (img) => img.replaceWith(Object.assign(document.createElement("span"),
      { className: "news-pic none", ariaHidden: "true" }));
    list.querySelectorAll("img.news-pic").forEach((img) => {
      if (img.complete && !img.naturalWidth && img.currentSrc) plain(img);
      else img.addEventListener("error", () => plain(img), { once: true });
    });
    list.querySelectorAll("[data-make]").forEach((b) => b.addEventListener("click", () => {
      const item = news[Number(b.dataset.make)];
      openEventForm(null, { title: item.title, description: item.excerpt, link: item.link });
    }));
    if (data.stale && data.fetched_at) {
      $("#news-intro").textContent = t("The latest from the university's site as of {when}; it couldn't be reached just now.", { when: data.fetched_at });
    }
  } catch (err) {
    list.removeAttribute("aria-busy");
    list.innerHTML = `<li class="ev-error" role="alert">${icon("alert")}<span>${esc(t("Couldn't load the news ({error}).", { error: err.message }))}</span></li>`;
  }
}

/* the day a story was published, in the page's language ("18 қараша 2026") */
function newsDate(item) {
  const d = new Date(String(item.published || "").replace(" ", "T"));
  return isNaN(d) ? item.date : d.toLocaleDateString(LOCALE, { day: "numeric", month: "long", year: "numeric" });
}

function newsItem(item, i) {
  return `<li class="news-item reveal">
    <a class="news-link" href="${esc(item.link)}" target="_blank" rel="noopener noreferrer">
      ${item.image ? `<img class="news-pic" src="${esc(item.image)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : `<span class="news-pic none" aria-hidden="true"></span>`}
      <span class="news-text">
        <span class="news-date">${esc(newsDate(item))}</span>
        <b>${esc(item.title)}</b>
        ${item.excerpt ? `<span class="news-excerpt">${esc(item.excerpt)}</span>` : ""}
      </span>
    </a>
    ${admin ? `<button type="button" class="btn-text news-make" data-make="${i}">${icon("plus")}${esc(t("Make it an event"))}</button>` : ""}
  </li>`;
}

/* ------------------------------------------- adding events (administrators) */
let admin = false;
let shownEvents = [];
let editingEvent = null;

async function whoAmI() {
  try {
    const res = await fetch("/api/auth/me");
    if (!res.ok) return;
    admin = !!(await res.json()).user.admin;
  } catch { /* not an administrator, as far as this page knows */ }
  if (!admin) return;
  $("#ev-add").hidden = false;
  $("#ev-add").addEventListener("click", () => openEventForm(null));
  try {
    const rooms = await (await fetch("/api/rooms")).json();
    $("#ef-rooms").innerHTML = rooms.map((r) => `<option value="${esc(r.value)}" label="${esc(r.label)}"></option>`).join("");
  } catch { /* the room can still be typed */ }
}

const EF = { title: "#ef-title-input", description: "#ef-description", starts: "#ef-starts", ends: "#ef-ends",
             room: "#ef-room", place: "#ef-place", link: "#ef-link" };

function openEventForm(ev, preset = {}) {
  editingEvent = ev ? ev.event_id : null;
  efClear();
  const copied = !!ev?.source;      // from SDU Life: only the place and the times are corrected here
  $("#ef-title").textContent = copied ? t("Correct the place and time") : ev ? t("Edit the event") : t("Add an event");
  $("#ef-submit").textContent = copied ? t("Save the correction") : ev ? t("Save changes") : t("Add the event");
  $("#ef-note").hidden = !copied;
  [EF.title, EF.description, EF.link].forEach((sel) => { $(sel).readOnly = copied; });
  showPoster(copied ? ev : null);
  const values = ev ? { title: ev.title, description: ev.description, starts: ev.starts_input, ends: ev.ends_input,
                        room: ev.room_value || "", place: ev.place, link: ev.link || "" }
                    : { title: "", description: "", starts: "", ends: "", room: "", place: "", link: "", ...preset };
  Object.entries(EF).forEach(([k, sel]) => { $(sel).value = values[k] ?? ""; });
  const d = $("#ev-dialog");
  if (!d.open) d.showModal();
  $(copied ? EF.starts : EF.title).focus();
}

/* ----------------------------------------- reading the poster (administrators) */
const TESSERACT = "https://cdn.jsdelivr.net/npm/tesseract.js@5.1.1/dist/tesseract.min.js";
let posterRun = 0;          // a newer dialog drops what an older reading finds

function loadTesseract() {
  return new Promise((resolve, reject) => {
    if (window.Tesseract) { resolve(); return; }
    const s = document.createElement("script");
    s.src = TESSERACT;
    s.onload = resolve;
    s.onerror = () => reject(new Error(t("the text reader couldn't be loaded")));
    document.head.append(s);
  });
}

function showPoster(ev) {
  const fig = $("#ef-poster");
  const run = ++posterRun;
  document.querySelectorAll("#ev-form .guess").forEach((f) => f.classList.remove("guess"));
  fig.hidden = !ev?.poster;
  if (fig.hidden) return;
  const img = $("#ef-poster-img");
  const say = (text) => { if (run === posterRun) $("#ef-ocr").textContent = text; };
  say(t("Loading the poster…"));
  img.onerror = () => say(t("SDU Life's poster couldn't be loaded. Type the place and the times from it."));
  img.onload = () => readPoster(img, ev, run, say);
  img.src = ev.poster;
}

// two readings, as the poster is and larger in grey: each catches what the other misses
function versions(img) {
  return [1, 2].map((scale) => {
    const c = document.createElement("canvas");
    c.width = img.naturalWidth * scale;
    c.height = img.naturalHeight * scale;
    const ctx = c.getContext("2d");
    if (scale > 1) ctx.filter = "grayscale(1) contrast(1.4)";
    ctx.drawImage(img, 0, 0, c.width, c.height);
    return c;
  });
}

async function readPoster(img, ev, run, say) {
  let worker = null;
  try {
    say(t("Reading the poster (the reader loads once, about 4 MB)…"));
    await loadTesseract();
    worker = await Tesseract.createWorker("eng");
    await worker.setParameters({ tessedit_pageseg_mode: "11" });
    let text = "";
    for (const canvas of versions(img)) text += "\n" + (await worker.recognize(canvas)).data.text;
    if (run !== posterRun) return;
    fillFromPoster(PosterOCR.readPoster(text), ev, say);
  } catch (err) {
    say(t("The poster couldn't be read ({error}). Type the place and the times from it.", { error: err.message }));
  } finally {
    worker?.terminate();
  }
}

function fillFromPoster(found, ev, say) {
  const day = ev.starts_input.slice(0, 10);              // the day stays SDU Life's
  const filled = [];
  const guess = (sel, value) => { $(sel).value = value; $(sel).closest(".field").classList.add("guess"); };
  if (found.start) {
    const length = new Date(ev.ends_input) - new Date(ev.starts_input);
    guess(EF.starts, `${day}T${found.start}`);
    let ends = found.end ? `${day}T${found.end}` : null;
    if (!ends || ends <= `${day}T${found.start}`) {
      const end = new Date(new Date(`${day}T${found.start}`).getTime() + length);
      ends = `${end.getFullYear()}-${String(end.getMonth() + 1).padStart(2, "0")}-${String(end.getDate()).padStart(2, "0")}T${
        String(end.getHours()).padStart(2, "0")}:${String(end.getMinutes()).padStart(2, "0")}`;
    }
    guess(EF.ends, ends);
    filled.push(found.end ? `${found.start}–${found.end}` : found.start);
  }
  if (found.places.length) {
    const place = found.places[0];
    const key = place.toLowerCase().replace(/\s+/g, "");
    const room = [...$("#ef-rooms").options].find((o) =>
      [o.value, o.label].some((v) => v.toLowerCase().replace(/\s+/g, "") === key));
    if (room) guess(EF.room, room.value);
    guess(EF.place, found.places.join(", "));
    filled.push(found.places.join(", "));
  }
  say(filled.length
    ? t("Read off the poster: {list}. The reader mistakes 3 for 5 and drops digits, so check them against the picture before saving.", { list: filled.join(", ") })
    : t("Nothing could be read off this poster. Type the place and the times from it."));
}

function efClear() {
  $("#ef-error").hidden = true;
  document.querySelectorAll("#ev-form .field").forEach((f) => f.classList.remove("bad"));
}

function efError(message, field) {
  const box = $("#ef-error");
  box.textContent = message;
  box.hidden = false;
  const wrap = field && $(`#ef-field-${field}`);
  if (wrap) { wrap.classList.add("bad"); wrap.querySelector("input, textarea").focus(); }
}

$("#ev-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  efClear();
  const body = Object.fromEntries(Object.entries(EF).map(([k, sel]) => [k, $(sel).value.trim()]));
  if (!body.title) return efError(t("Give the event a title."), "title");
  if (!body.starts) return efError(t("Give the day and time it starts."), "starts");
  if (!body.ends) return efError(t("Give the day and time it ends."), "ends");
  if (body.ends <= body.starts) return efError(t("An event has to end after it starts."), "ends");
  if (!body.room && !body.place) return efError(t("Say where it is, or choose a room."), "place");
  const button = $("#ef-submit");
  button.disabled = true;
  try {
    const res = await fetch(editingEvent ? `/api/events/${encodeURIComponent(editingEvent)}` : "/api/events", {
      method: editingEvent ? "PUT" : "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (res.ok) {
      $("#ev-dialog").close();
      loadEvents();
    } else {
      const d = data.detail;
      if (d && typeof d === "object") efError(d.message, d.field);
      else efError(typeof d === "string" ? d : t("Something went wrong. Try again."));
    }
  } catch (err) {
    efError(t("Couldn't reach the server ({error}).", { error: err.message }));
  }
  button.disabled = false;
});

async function uncorrectEvent(button) {
  button.disabled = true;
  button.textContent = t("Bringing SDU Life's back…");
  const res = await fetch(`/api/events/${encodeURIComponent(button.dataset.evUncorrect)}/correction`, { method: "DELETE" }).catch(() => null);
  if (res && (res.ok || res.status === 404)) loadEvents();
  else { button.disabled = false; button.textContent = t("Couldn't undo. Try again"); }
}

async function deleteEvent(button) {
  if (!button.dataset.sure) {            // a second press deletes
    button.dataset.sure = "1";
    button.textContent = t("Press again to delete");
    return;
  }
  button.disabled = true;
  const res = await fetch(`/api/events/${encodeURIComponent(button.dataset.evDelete)}`, { method: "DELETE" }).catch(() => null);
  if (res && (res.ok || res.status === 404)) loadEvents();
  else { button.disabled = false; button.textContent = t("Couldn't delete"); }
}

document.querySelectorAll("dialog").forEach((d) => d.addEventListener("click", (e) => {
  if (e.target === d || e.target.closest("[data-close]")) d.close();
}));

setupEvents();
whoAmI().then(() => { loadEvents(); loadNews(); });
