"use strict";

/* The administrators' page (US26, US27). Only the accounts in CAMPUS_ADMINS get
   it; the server answers anyone else with a page that says so, and every write
   here is checked again on the server.

   Reports: the wrong locations people sent from the answers, oldest first.
   Rooms: name, purpose and kind. Services: name, room, a note and the weekly
   hours. A correction is kept in the database over campus.db's own value, and
   "Undo the correction" puts campus.db's value back. */

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const icon = (name, cls = "i") => `<svg class="${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;

const DAYS = [t("Monday"), t("Tuesday"), t("Wednesday"), t("Thursday"), t("Friday"), t("Saturday"), t("Sunday")];
const admin = { rooms: [], types: [], services: [], reports: [], room: null, service: null };

/* ------------------------------------------------------------ requests */
async function call(path, options = {}) {
  let res;
  try {
    res = await fetch(path, { ...options, headers: options.body ? { "Content-Type": "application/json" } : {} });
  } catch (err) {
    throw Object.assign(new Error(t("Couldn't reach the server ({error}).", { error: err.message })), { field: null });
  }
  if (res.status === 401) { location.replace("/login?next=%2Fadmin"); throw new Error("signed out"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = data.detail;
    throw Object.assign(new Error(typeof d === "string" ? d : d?.message || t("Something went wrong. Try again.")),
                        { field: d?.field || null });
  }
  return data;
}

function pageError(err) {
  const box = $("#adm-error");
  box.textContent = err ? err.message : "";
  box.hidden = !err;
}

const when = (iso) => new Date(iso).toLocaleString(window.LOCALE, { dateStyle: "medium", timeStyle: "short" });

/* ------------------------------------------------------------ tabs */
function showTab(name) {
  document.querySelectorAll(".adm-tabs [role=tab]").forEach((tab) => {
    const on = tab.id === `tab-${name}`;
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
    $(`#${tab.getAttribute("aria-controls")}`).hidden = !on;
  });
  history.replaceState(null, "", `#${name}`);
  if (name === "log") loadLog();       // always the latest, it changes with every save
}

/* ------------------------------------------------------------ reports (US27) */
async function loadReports() {
  const resolved = $("#rp-resolved").checked;
  try {
    const data = await call(`/api/admin/reports${resolved ? "?resolved=1" : ""}`);
    admin.reports = data.reports;
    if (!resolved) $("#adm-open").textContent = data.reports.length ? ` ${data.reports.length}` : "";
    renderReports(resolved);
    pageError(null);
  } catch (err) {
    $("#rp-list").innerHTML = "";
    pageError(err);
  }
}

function renderReports(resolved) {
  const list = $("#rp-list");
  if (!admin.reports.length) {
    list.innerHTML = `<li class="adm-empty">${esc(resolved ? t("No report has been marked done yet.") : t("No open reports. Nobody has reported a wrong location."))}</li>`;
    return;
  }
  list.innerHTML = admin.reports.map((r) => `<li class="adm-row adm-report" id="report-${r.report_id}">
      <div class="adm-row-main">
        <p class="adm-row-title">${icon("flag")}<b>${esc(r.label)}</b> <span class="adm-tag">${esc(r.kind === "service" ? t("Service") : r.kind === "place" ? t("Place") : t("Room"))}</span>${
          r.developer_at && !r.resolved_at ? ` <span class="adm-tag dev">${esc(t("With the developer"))}</span>` : ""}${
          r.resolved_at && r.outcome ? ` <span class="adm-tag ${r.outcome}">${esc(OUTCOME[r.outcome]())}</span>` : ""}</p>
        <p class="adm-comment">${esc(r.comment)}</p>${
          r.reply ? `<p class="adm-reply"><span class="field-label">${esc(t("Your answer"))}</span> ${esc(r.reply)}</p>` : ""}
        <p class="adm-meta">${esc(t("Sent {when} by {who}", { when: when(r.created_at), who: r.reported_by || t("a visitor") }))}${
          r.developer_at ? ` · ${esc(t("handed to the developer {when} by {who}", { when: when(r.developer_at), who: r.developer_by || "—" }))}` : ""}${
          r.resolved_at ? ` · ${esc((r.outcome === "rejected" ? t("rejected {when} by {who}", { when: when(r.resolved_at), who: r.resolved_by || "—" })
                                                               : t("done {when} by {who}", { when: when(r.resolved_at), who: r.resolved_by || "—" })))}` : ""}</p>
      </div>
      <div class="adm-row-actions">
        ${r.kind === "place" ? "" : `<button type="button" class="btn-line" data-fix="${esc(r.kind)}:${esc(r.target_id)}">${icon("edit")}${esc(t("Correct it"))}</button>`}
        ${r.resolved_at ? "" : `<button type="button" class="btn-line" data-developer="${r.report_id}" data-to="${r.developer_at ? "0" : "1"}">${
          r.developer_at ? esc(t("Take it back")) : `${icon("device")}${esc(t("To the developer"))}`}</button>`}
        ${r.resolved_at
          ? `<button type="button" class="btn-line" data-resolve="${r.report_id}" data-to="0">${esc(t("Open again"))}</button>`
          : `<button type="button" class="btn-line" data-resolve="${r.report_id}" data-to="1" data-outcome="fixed">${icon("check")}${esc(t("Fixed"))}</button>
        <button type="button" class="btn-line" data-resolve="${r.report_id}" data-to="1" data-outcome="rejected">${icon("x")}${esc(t("Reject"))}</button>`}
        <button type="button" class="btn-text" data-drop="${r.report_id}">${esc(t("Delete"))}</button>
      </div>
    </li>`).join("");
}

const OUTCOME = { fixed: () => t("Fixed"), rejected: () => t("Rejected") };

// "Fixed" and "Reject" first ask for a word back: the person who reported it sees
// it on their profile. A fix may go without one; a refusal must say why.
function askReply(button) {
  const row = button.closest(".adm-report");
  row.querySelector(".adm-done")?.remove();
  const id = button.dataset.resolve;
  const rejected = button.dataset.outcome === "rejected";
  const form = document.createElement("form");
  form.className = `adm-done${rejected ? " rejected" : ""}`;
  form.noValidate = true;
  form.innerHTML = `<label class="field-label" for="reply-${id}">${esc(rejected
      ? t("Why nothing needs changing (whoever reported it sees this on their profile)")
      : t("Answer to whoever reported it (they see it on their profile)"))}</label>
    <textarea id="reply-${id}" rows="2" maxlength="1000"${rejected ? " required" : ""} placeholder="${esc(rejected
      ? t("For example: we checked, F204 really is on floor 2, by the stairs")
      : t("For example: corrected, F204 is now on floor 2"))}"></textarea>
    <p class="form-error" role="alert" hidden></p>
    <div class="adm-done-row">
      <button type="submit" class="btn-go">${rejected ? `${icon("x")}${esc(t("Reject"))}` : `${icon("check")}${esc(t("Fixed"))}`}</button>
      <button type="button" class="btn-line" data-done-cancel>${esc(t("Cancel"))}</button>
    </div>`;
  row.append(form);
  const area = form.querySelector("textarea");
  const msg = form.querySelector(".form-error");
  form.querySelector("[data-done-cancel]").addEventListener("click", () => { form.remove(); button.focus(); });
  area.addEventListener("input", () => { msg.hidden = true; area.removeAttribute("aria-invalid"); });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (rejected && !area.value.trim()) {
      msg.textContent = t("Say why: whoever reported it sees the answer.");
      msg.hidden = false;
      area.setAttribute("aria-invalid", "true");
      area.focus();
      return;
    }
    const submit = form.querySelector("[type=submit]");
    submit.disabled = true;
    try {
      await call(`/api/admin/reports/${id}/resolve`, { method: "POST",
        body: JSON.stringify({ resolved: true, outcome: rejected ? "rejected" : "fixed", reply: area.value }) });
      await loadReports();
    } catch (err) { msg.textContent = err.message; msg.hidden = false; submit.disabled = false; }
  });
  area.focus();
}

async function resolveReport(button) {
  if (button.dataset.to === "1") { askReply(button); return; }
  button.disabled = true;
  try {
    await call(`/api/admin/reports/${button.dataset.resolve}/resolve`, { method: "POST",
      body: JSON.stringify({ resolved: false }) });
    await loadReports();
  } catch (err) { pageError(err); button.disabled = false; }
}

async function developerReport(button) {
  button.disabled = true;
  const id = button.dataset.developer;
  try {
    const row = await call(`/api/admin/reports/${id}/developer`, { method: "POST",
      body: JSON.stringify({ developer: button.dataset.to === "1" }) });
    await loadReports();
    if (button.dataset.to === "1") {
      // say whether the developer was written to, under the report
      const note = document.createElement("p");
      note.className = `adm-note${row.mailed ? "" : " warn"}`;
      note.setAttribute("role", "status");
      note.textContent = row.mailed ? t("The developer has been emailed.")
        : t("Nobody was emailed: no developer address is set (CAMPUS_DEVELOPERS). Tell the developer yourself.");
      $(`#report-${id}`)?.append(note);
    }
  } catch (err) { pageError(err); button.disabled = false; }
}

async function dropReport(button) {
  if (!confirm(t("Delete this report? It can't be brought back."))) return;
  try {
    await call(`/api/admin/reports/${button.dataset.drop}`, { method: "DELETE" });
    await loadReports();
  } catch (err) { pageError(err); }
}

async function fixReported(spec) {
  const [kind, id] = spec.split(":");
  if (kind === "service") {
    if (!admin.services.length) await loadServices();
    const svc = admin.services.find((s) => s.service_id === id);
    if (svc) openService(svc);
  } else {
    if (!admin.rooms.length) await loadRooms();
    const room = admin.rooms.find((r) => r.code === id);
    if (room) openRoom(room);
  }
}

/* ------------------------------------------------------------ history */
const ACTIONS = {
  "room.edit": () => t("corrected the room"), "room.undo": () => t("put the room back as it was"),
  "service.edit": () => t("corrected the service"), "service.undo": () => t("put the service back as it was"),
  "report.done": () => t("marked the report fixed"), "report.rejected": () => t("rejected the report"),
  "report.reopen": () => t("opened the report again"),
  "report.developer": () => t("handed the report to the developer"), "report.back": () => t("took the report back"),
  "report.delete": () => t("deleted the report"),
  "event.add": () => t("added the event"), "event.edit": () => t("changed the event"),
  "event.delete": () => t("deleted the event"), "event.undo": () => t("dropped the event's correction"),
};

// a correction's detail is the names of the fields it changed, as the forms call them
const FIELD_NAMES = { name: () => t("Name"), purpose: () => t("Purpose"), type: () => t("Kind of room"),
                      notes: () => t("Note"), room_id: () => t("Room"), hours: () => t("Opening hours") };
function logDetail(e) {
  if (!e.detail) return "";
  if (!/\.edit$/.test(e.action) || e.action === "event.edit") return e.detail;
  return t("Changed: {list}", { list: e.detail.split(", ").map((f) => (FIELD_NAMES[f] || (() => f))()).join(", ") });
}

async function loadLog() {
  try {
    const { entries } = await call("/api/admin/log");
    const list = $("#log-list");
    if (!entries.length) {
      list.innerHTML = `<li class="adm-empty">${esc(t("Nothing has been changed yet."))}</li>`;
      return;
    }
    list.innerHTML = entries.map((e) => `<li class="adm-log-row">
        <p class="adm-log-what"><b>${esc(e.email)}</b> ${esc((ACTIONS[e.action] || (() => e.action))())} <span class="adm-tag">${esc(e.target)}</span></p>
        ${e.detail ? `<p class="adm-log-detail">${esc(logDetail(e))}</p>` : ""}
        <p class="adm-meta">${esc(when(e.at))}</p>
      </li>`).join("");
    pageError(null);
  } catch (err) { pageError(err); }
}

/* ------------------------------------------------------------ rooms (US26) */
async function loadRooms() {
  try {
    const data = await call("/api/admin/rooms");
    admin.rooms = data.rooms;
    admin.types = data.types;
    $("#rm-type").innerHTML = data.types.map((k) => `<option value="${esc(k)}">${esc(typeName(k))}</option>`).join("");
    $("#sv-rooms").innerHTML = data.rooms.map((r) => `<option value="${esc(r.code)}" label="${esc(r.name)}"></option>`).join("");
    renderRooms();
    pageError(null);
  } catch (err) { pageError(err); }
}

const TYPE_NAMES = {
  CLASS: t("Classroom"), LAB: t("Laboratory room"), HALL: t("Lecture hall"), SPEC: t("Specialised room"),
  SPORT: t("Sport and games"), FREEDOM: t("Open space"), FOOD: t("Food and drink"), STUDY: t("Study space"),
  LIBRARY: t("Library"), WC: t("Restroom"), WC_STAFF: t("Restroom, staff only"), OFFICE: t("Office"),
  INFO: t("Information desk"), WARDROBE: t("Wardrobe"), SHOP: t("Shop"), ROOM: t("Room"),
};
const typeName = (k) => TYPE_NAMES[k] || k;

function renderRooms() {
  const q = $("#rm-q").value.trim().toLowerCase();
  const rooms = admin.rooms.filter((r) => !q || [r.code, r.name, r.purpose].some((v) => v.toLowerCase().includes(q)));
  const shown = rooms.slice(0, 60);
  $("#rm-meta").textContent = q
    ? tn(rooms.length, "{n} room matches", "{n} rooms match") + (rooms.length > shown.length ? ` · ${t("the first {n} shown", { n: shown.length })}` : "")
    : t("{n} rooms in the directory; find one by its code, name or purpose.", { n: admin.rooms.length });
  $("#rm-list").innerHTML = (q ? shown : admin.rooms.filter((r) => r.edited)).map((r) => `<li class="adm-row">
      <div class="adm-row-main">
        <p class="adm-row-title"><b>${esc(r.shown)}</b>${r.name && r.name !== r.code ? ` ${esc(r.name)}` : ""}${
          r.edited ? ` <span class="adm-tag edited">${esc(t("corrected"))}</span>` : ""}</p>
        <p class="adm-meta">${esc(t("Block {block} · Floor {floor}", { block: r.block, floor: r.floor }))} · ${esc(r.purpose || typeName(r.type))}</p>
      </div>
      <div class="adm-row-actions"><button type="button" class="btn-line" data-room="${esc(r.code)}">${icon("edit")}${esc(t("Correct"))}</button></div>
    </li>`).join("") || (q ? `<li class="adm-empty">${esc(t("No room matches that."))}</li>` : "");
}

function openRoom(room) {
  admin.room = room;
  $("#rm-title").textContent = t("Correct {room}", { room: room.shown });
  $("#rm-where").textContent = t("Block {block} · Floor {floor}", { block: room.block, floor: room.floor });
  $("#rm-name").value = room.name;
  $("#rm-purpose").value = room.purpose;
  $("#rm-type").value = room.type;
  $("#rm-name-was").textContent = room.edited && room.original.name !== room.name ? t("Originally: {value}", { value: room.original.name }) : "";
  $("#rm-purpose-was").textContent = room.edited && (room.original.purpose || "") !== room.purpose
    ? t("Originally: {value}", { value: room.original.purpose || "—" }) : "";
  $("#rm-undo").hidden = !room.edited;
  formError("rm", null);
  $("#rm-dialog").showModal();
}

async function saveRoom(e) {
  e.preventDefault();
  const button = $("#rm-submit");
  button.disabled = true;
  try {
    const room = await call(`/api/admin/rooms/${encodeURIComponent(admin.room.code)}`, { method: "PUT",
      body: JSON.stringify({ name: $("#rm-name").value, purpose: $("#rm-purpose").value, type: $("#rm-type").value }) });
    replaceRoom(room);
    $("#rm-dialog").close();
  } catch (err) { formError("rm", err); }
  button.disabled = false;
}

async function undoRoom() {
  try {
    replaceRoom(await call(`/api/admin/rooms/${encodeURIComponent(admin.room.code)}/edit`, { method: "DELETE" }));
    $("#rm-dialog").close();
  } catch (err) { formError("rm", err); }
}

function replaceRoom(room) {
  admin.rooms = admin.rooms.map((r) => (r.code === room.code ? room : r));
  renderRooms();
}

/* ------------------------------------------------------------ services and hours (US26) */
async function loadServices() {
  try {
    admin.services = (await call("/api/admin/services")).services;
    renderServices();
    pageError(null);
  } catch (err) { pageError(err); }
}

const hoursText = (intervals) => (intervals || []).map(([a, b]) => `${a}–${b}`).join(", ");

function hoursSummary(hours) {
  const days = Object.keys(hours);
  if (!days.length) return t("No opening hours on file");
  return days.map((d) => `${DAYS[d].slice(0, 2)} ${hoursText(hours[d])}`).join(" · ");
}

function renderServices() {
  $("#sv-list").innerHTML = admin.services.map((s) => `<li class="adm-row">
      <div class="adm-row-main">
        <p class="adm-row-title"><b>${esc(s.name)}</b>${s.room ? ` <span class="adm-tag">${esc(s.room_label || s.room)}</span>` : ""}${
          s.edited ? ` <span class="adm-tag edited">${esc(t("corrected"))}</span>` : ""}</p>
        <p class="adm-meta">${esc(hoursSummary(s.hours))}</p>
      </div>
      <div class="adm-row-actions"><button type="button" class="btn-line" data-service="${esc(s.service_id)}">${icon("edit")}${esc(t("Correct"))}</button></div>
    </li>`).join("");
}

function openService(svc) {
  admin.service = svc;
  $("#sv-title").textContent = t("Correct {name}", { name: svc.name });
  $("#sv-name").value = svc.name;
  $("#sv-room").value = svc.room;
  $("#sv-notes").value = svc.notes;
  $("#sv-days").innerHTML = DAYS.map((day, i) => `<label class="adm-day" for="sv-day-${i}">
      <span>${esc(day)}</span>
      <input id="sv-day-${i}" data-day="${i}" type="text" inputmode="numeric" maxlength="60"
        value="${esc(hoursText(svc.hours[String(i)]))}" placeholder="${esc(t("closed"))}">
    </label>`).join("");
  $("#sv-undo").hidden = !svc.edited;
  formError("sv", null);
  $("#sv-dialog").showModal();
}

// "8:30-12:30, 13:30–17:30" -> [["08:30","12:30"],["13:30","17:30"]]; null when it can't be read
function readHours(text) {
  const out = [];
  for (const part of text.split(/[,;]/).map((p) => p.trim()).filter(Boolean)) {
    const m = part.match(/^(\d{1,2})[:.](\d{2})\s*[-–—]\s*(\d{1,2})[:.](\d{2})$/);
    if (!m) return null;
    out.push([`${m[1].padStart(2, "0")}:${m[2]}`, `${m[3].padStart(2, "0")}:${m[4]}`]);
  }
  return out;
}

async function saveService(e) {
  e.preventDefault();
  const hours = {};
  for (const input of document.querySelectorAll("#sv-days input")) {
    input.removeAttribute("aria-invalid");
    const read = readHours(input.value);
    if (read === null) {
      input.setAttribute("aria-invalid", "true");
      formError("sv", { message: t("Write the hours of {day} as 08:30–17:30, with a comma between two opening times.",
                                   { day: DAYS[input.dataset.day] }), field: "hours" });
      input.focus();
      return;
    }
    if (read.length) hours[input.dataset.day] = read;
  }
  const button = $("#sv-submit");
  button.disabled = true;
  try {
    const svc = await call(`/api/admin/services/${encodeURIComponent(admin.service.service_id)}`, { method: "PUT",
      body: JSON.stringify({ name: $("#sv-name").value, room: $("#sv-room").value, notes: $("#sv-notes").value, hours }) });
    replaceService(svc);
    $("#sv-dialog").close();
  } catch (err) {
    const day = /^hours\.(\d)$/.exec(err.field || "");
    if (day) $(`#sv-day-${day[1]}`)?.setAttribute("aria-invalid", "true");
    formError("sv", err);
  }
  button.disabled = false;
}

async function undoService() {
  try {
    replaceService(await call(`/api/admin/services/${encodeURIComponent(admin.service.service_id)}/edit`, { method: "DELETE" }));
    $("#sv-dialog").close();
  } catch (err) { formError("sv", err); }
}

function replaceService(svc) {
  admin.services = admin.services.map((s) => (s.service_id === svc.service_id ? svc : s));
  renderServices();
}

/* ------------------------------------------------------------ forms */
function formError(prefix, err) {
  document.querySelectorAll(`#${prefix}-form .field.bad`).forEach((f) => f.classList.remove("bad"));
  const box = $(`#${prefix}-error`);
  box.hidden = !err;
  if (!err) return;
  box.textContent = err.message;
  const field = (err.field || "").split(".")[0];
  if (field) $(`#${prefix}-field-${field}`)?.classList.add("bad");
}

function setup() {
  const tabs = [...document.querySelectorAll(".adm-tabs [role=tab]")];
  tabs.forEach((tab, i) => {
    tab.addEventListener("click", () => showTab(tab.id.slice(4)));
    tab.addEventListener("keydown", (e) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (!step) return;
      const next = tabs[(i + step + tabs.length) % tabs.length];
      next.focus();
      showTab(next.id.slice(4));
    });
  });
  $("#rp-resolved").addEventListener("change", loadReports);
  $("#rm-q").addEventListener("input", renderRooms);
  $("#rp-list").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.resolve) resolveReport(b);
    else if (b.dataset.developer) developerReport(b);
    else if (b.dataset.drop) dropReport(b);
    else if (b.dataset.fix) fixReported(b.dataset.fix);
  });
  $("#rm-list").addEventListener("click", (e) => {
    const b = e.target.closest("[data-room]");
    if (b) openRoom(admin.rooms.find((r) => r.code === b.dataset.room));
  });
  $("#sv-list").addEventListener("click", (e) => {
    const b = e.target.closest("[data-service]");
    if (b) openService(admin.services.find((s) => s.service_id === b.dataset.service));
  });
  $("#rm-form").addEventListener("submit", saveRoom);
  $("#sv-form").addEventListener("submit", saveService);
  $("#rm-undo").addEventListener("click", undoRoom);
  $("#sv-undo").addEventListener("click", undoService);
  document.querySelectorAll("dialog [data-close]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));

  const start = location.hash.slice(1);
  showTab(["reports", "rooms", "services", "log"].includes(start) ? start : "reports");
  // the developer's email links to its report: #report-12
  const wanted = /^report-(\d+)$/.exec(start);
  loadReports().then(() => {
    const row = wanted && $(`#report-${wanted[1]}`);
    if (!row) return;
    row.classList.add("adm-focus");
    row.scrollIntoView({ block: "center" });
  });
  loadRooms();
  loadServices();
}

setup();
