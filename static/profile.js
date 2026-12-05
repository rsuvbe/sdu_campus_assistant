"use strict";

/* The profile: who is signed in, the way to the timetable (US17, its own page
   at /schedule), the password change (US4) and the way out. The server checks everything again (app/auth.py, app/main.py);
   the forms only make the rules quicker to see. */

const $ = (sel) => document.querySelector(sel);
const SPECIALS = "!@#$%^&*()-_=+[]{};:,.<>?/\\|`~'\"";
let studentId = "";
let nameParts = [];   // a member of staff's name and surname, which the password may not hold

const RULES = {
  length: (pw) => pw.length >= 8 && pw.length <= 72,
  upper: (pw) => /[A-Z]/.test(pw),
  lower: (pw) => /[a-z]/.test(pw),
  digit: (pw) => /\d/.test(pw),
  special: (pw) => [...pw].some((c) => SPECIALS.includes(c)),
  notid: (pw) => !/\s/.test(pw) && !(studentId && pw.includes(studentId))
    && !nameParts.some((part) => pw.toLowerCase().includes(part)),
};

function checkRules() {
  const pw = $("#new_password").value;
  let all = true;
  document.querySelectorAll("#rules li").forEach((li) => {
    const ok = RULES[li.dataset.rule](pw);
    li.classList.toggle("ok", ok && pw.length > 0);
    if (!ok) all = false;
  });
  return all;
}

function clearMessages() {
  $("#form-error").hidden = true;
  $("#form-ok").hidden = true;
  document.querySelectorAll(".field").forEach((f) => f.classList.remove("bad"));
}

function showError(message, field) {
  const box = $("#form-error");
  box.textContent = message;
  box.hidden = false;
  if (field) {
    const input = $(`#${field}`);
    if (input) { input.closest(".field").classList.add("bad"); input.focus(); }
  }
}

async function load() {
  let user;
  try {
    const res = await fetch("/api/auth/me");
    if (res.status === 401) { window.location.replace("/login"); return; }
    if (!res.ok) throw new Error(`${res.status}`);
    ({ user } = await res.json());
  } catch (err) {
    // never a blank page (US28): say it, and how to try again
    const box = document.createElement("p");
    box.className = "form-error page-error";
    box.setAttribute("role", "alert");
    box.textContent = t("Couldn't load your profile ({error}). Reload the page to try again.", { error: err.message });
    document.querySelector("main.profile").prepend(box);
    return;
  }
  if (user.role === "visitor") { $("#visitor").hidden = false; return; }
  studentId = user.student_id || "";
  const staff = user.role === "staff";
  if (staff) nameParts = user.email.split("@")[0].split(/[.-]/).filter((part) => part.length >= 3);
  // a member of staff signs in with their name, and has no student number
  $("#p-band-role").textContent = staff ? t("Staff") : t("Student");
  // the card is headed by the name; without one on file, by the student ID.
  // The photo slot holds the initials, or the SDU mark when there is no name.
  const headline = $("#p-headline");
  headline.textContent = user.full_name || user.student_id || user.email;
  headline.classList.toggle("number", !user.full_name);
  // the ID already heads the card, so its own field would only repeat it
  $("#p-id").parentElement.hidden = !user.full_name || staff;
  const initials = (user.full_name || "").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join("");
  if (initials) $("#p-initials").textContent = initials.toUpperCase();
  else $("#p-initials").innerHTML = '<img src="/static/img/sdu-mark.png" alt="">';
  $("#p-email").textContent = user.email;
  $("#p-id").textContent = user.student_id;
  $("#p-username").value = user.email;
  $("#member").hidden = false;
  $("#admin-link").hidden = !user.admin;   // US26: only an administrator has the page
  loadTimetable();
  loadReports();
  // the timetable used to live here: an old link to it goes to its own page
  if (location.hash === "#timetable") location.replace("/schedule");
}

/* ------------------------------------------------------------ your reports (US27) */
// The wrong locations this account reported and where each stands; shown only
// when there is one. Opening the profile counts as having seen the news, so the
// dot on the profile button goes.
const REPORT_STATUS = {
  sent: () => t("Sent, not looked at yet"),
  developer: () => t("With the developer: the plan itself needs changing"),
  done: () => t("Done"),
  fixed: () => t("Fixed: the plan is put right"),
  rejected: () => t("Rejected: nothing needed changing"),
};
const CLOSED = new Set(["done", "fixed", "rejected"]);

async function loadReports() {
  let reports;
  try {
    const res = await fetch("/api/reports/mine");
    if (!res.ok) return;
    reports = (await res.json()).reports;
  } catch { return; }
  if (!reports.length) return;
  const list = $("#mr-list");
  list.replaceChildren(...reports.map((r) => {
    const li = document.createElement("li");
    li.className = `mr-item ${r.status}${r.unread ? " unread" : ""}`;
    const head = document.createElement("p");
    head.className = "mr-head";
    const label = document.createElement("b");
    label.textContent = r.label;
    const status = document.createElement("span");
    status.className = `mr-status ${r.status}`;
    status.textContent = REPORT_STATUS[r.status]();
    head.append(label, " ", status);
    if (r.unread) {
      const fresh = document.createElement("span");
      fresh.className = "mr-new";
      fresh.textContent = t("New");
      head.append(" ", fresh);
    }
    const comment = document.createElement("p");
    comment.className = "mr-comment";
    comment.textContent = r.comment;
    li.append(head, comment);
    if (r.reply) {
      const reply = document.createElement("p");
      reply.className = "mr-reply";
      const who = document.createElement("span");
      who.className = "field-label";
      who.textContent = t("Administrators' answer");
      reply.append(who, " ", r.reply);
      li.append(reply);
    }
    const meta = document.createElement("p");
    meta.className = "mr-meta";
    meta.textContent = t("Sent {when}", { when: new Date(r.created_at).toLocaleString(window.LOCALE, { dateStyle: "medium", timeStyle: "short" }) });
    li.append(meta);
    return li;
  }));
  const open = reports.filter((r) => !CLOSED.has(r.status)).length;
  $("#mr-count").textContent = open ? tn(open, "{n} still open", "{n} still open") : t("All done");
  $("#my-reports").hidden = false;
  if (reports.some((r) => r.unread)) fetch("/api/reports/mine/seen", { method: "POST" }).catch(() => {});
}

/* ------------------------------------------------------------ timetable */
// the week itself lives on /schedule; the profile shows how full it is, the next
// class and today's, so the page that opens most days answers the daily question
async function loadTimetable() {
  try {
    const res = await fetch("/api/schedule");
    if (!res.ok) return;
    const classes = (await res.json()).classes;
    const n = classes.length;
    $("#tt-count").textContent = n ? tn(n, "{n} class a week", "{n} classes a week") : t("Empty so far");
    const R = window.SDUReminders;
    if (!n || !R) return;
    const text = (s) => document.createTextNode(s);
    const { next, at } = R.nextClass(classes);
    const when = R.whenSaid(at);
    const nextBox = $("#tt-next");
    nextBox.replaceChildren();
    const label = document.createElement("p");
    label.className = "field-label";
    label.textContent = t("Your next class");
    const title = document.createElement("p");
    title.className = "tt-next-title";
    title.textContent = next.subject;
    const line = document.createElement("p");
    line.className = "tt-next-when";
    const room = document.createElement("b");
    room.textContent = next.room_label;
    line.append(text(`${when[0].toUpperCase()}${when.slice(1)}, ${next.start}–${next.end} · `), room, text(` · ${next.where}`));
    const go = document.createElement("a");
    go.className = "btn-line";
    go.href = R.NEXT_ROUTE;
    go.textContent = t("How do I get there");
    nextBox.append(label, title, line, go);

    const today = R.campus().day;
    const list = $("#tt-today");
    const mine = classes.filter((c) => c.day === today);
    list.replaceChildren(...(mine.length ? mine.map((c) => {
      const li = document.createElement("li");
      const time = document.createElement("span");
      time.className = "tt-today-time";
      time.textContent = `${c.start}–${c.end}`;
      const what = document.createElement("span");
      what.className = "tt-today-what";
      const b = document.createElement("b");
      b.textContent = c.subject;
      what.append(b, text(` · ${c.room_label}`));
      li.append(time, what);
      return li;
    }) : [Object.assign(document.createElement("li"), { className: "tt-today-none", textContent: t("No classes today.") })]));
    $("#tt-glance").hidden = false;
  } catch { /* the link still works */ }
}

async function submit(event) {
  event.preventDefault();
  clearMessages();
  const current = $("#current_password").value;
  const next = $("#new_password").value;
  if (!current) return showError(t("Enter your current password."), "current_password");
  if (!checkRules()) return showError(t("Your new password still misses one of the rules below it."), "new_password");
  if (next !== $("#confirm").value) return showError(t("The two new passwords don't match."), "confirm");
  if (next === current) return showError(t("Choose a password different from the current one."), "new_password");

  const button = $("#pw-submit");
  button.disabled = true;
  button.textContent = t("Changing…");
  try {
    const res = await fetch("/api/profile/password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ current_password: current, new_password: next }),
    });
    const data = await res.json().catch(() => ({}));
    if (res.ok) {
      $("#pw-form").reset();
      checkRules();
      const ok = $("#form-ok");
      ok.textContent = data.message || t("Your password is changed.");
      ok.hidden = false;
    } else if (res.status === 401) {
      window.location.replace("/login");
    } else {
      const d = data.detail;
      if (d && typeof d === "object") showError(d.message, d.field);
      else showError(typeof d === "string" ? d : t("Something went wrong. Try again."));
    }
  } catch (err) {
    showError(t("Couldn't reach the server ({error}).", { error: err.message }));
  }
  button.disabled = false;
  button.textContent = t("Change password");
}

$("#pw-form").addEventListener("submit", submit);
// the password form opens on demand
$("#pw-open").addEventListener("click", () => {
  $("#pw-form").hidden = false;
  $("#pw-open").hidden = true;
  $("#pw-open").setAttribute("aria-expanded", "true");
  $("#current_password").focus();
});

/* ------------------------------------------------------------ delete the account */
// Two steps: the button opens a password field, and only "Delete for good" with
// the right password deletes. Afterwards the browser goes to the sign-in page.
function deleteError(message) {
  const box = $("#del-error");
  box.textContent = message || "";
  box.hidden = !message;
  $("#field-delete_password").classList.toggle("bad", Boolean(message));
}
$("#del-open").addEventListener("click", () => {
  $("#del-open").hidden = true;
  $("#del-confirm").hidden = false;
  $("#delete_password").focus();
});
$("#del-cancel").addEventListener("click", () => {
  $("#del-confirm").hidden = true;
  $("#del-open").hidden = false;
  $("#delete_password").value = "";
  deleteError(null);
  $("#del-open").focus();
});
$("#del-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const password = $("#delete_password").value;
  if (!password) { deleteError(t("Enter your password.")); $("#delete_password").focus(); return; }
  const button = $("#del-submit");
  button.disabled = true;
  try {
    const res = await fetch("/api/profile/delete", { method: "POST", headers: { "Content-Type": "application/json" },
                                                     body: JSON.stringify({ password }) });
    const data = await res.json().catch(() => ({}));
    if (res.ok) {
      try { sessionStorage.removeItem("sdu-visit"); } catch { /* storage off */ }
      location.replace("/login");
      return;
    }
    const d = data.detail;
    deleteError(typeof d === "string" ? d : d?.message || t("Something went wrong. Try again."));
    $("#delete_password").select();
  } catch (err) {
    deleteError(t("Couldn't reach the server ({error}).", { error: err.message }));
  }
  button.disabled = false;
});
$("#new_password").addEventListener("input", checkRules);
document.querySelectorAll("[data-toggle]").forEach((b) => b.addEventListener("click", () => {
  const input = $(`#${b.dataset.toggle}`);
  const shown = input.type === "text";
  input.type = shown ? "password" : "text";
  b.textContent = shown ? t("Show") : t("Hide");
  b.setAttribute("aria-label", shown ? t("Show password") : t("Hide password"));
}));
$("#signout").addEventListener("click", async () => {
  await fetch("/api/auth/logout", { method: "POST" });
  window.location.replace("/login");
});
load();
