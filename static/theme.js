"use strict";

/* The theme menu, shared by the app and the sign-in page.
   No stored choice: follow the device (light or dark). A stored choice sets
   data-theme on <html>; the inline snippet in each page's <head> applies it
   before the first paint, so the page never flashes the wrong theme. */

(() => {
  // the interface language's texts (static/i18n.js), when that script is on the page
  const tr = (text, values) => (window.t ? window.t(text, values)
    : text.replace(/\{(\w+)\}/g, (m, k) => (values && k in values ? values[k] : m)));
  const KEY = "sdu-theme";
  const THEMES = [
    { id: "", label: tr("Match device"), icon: "device", note: tr("Light or dark, as your device is set") },
    { id: "light", label: tr("Light"), icon: "sun", note: tr("SDU navy on white card stock") },
    { id: "dark", label: tr("Dark"), icon: "moon", note: tr("The same card at night") },
    { id: "steppe", label: tr("Teal"), icon: "steppe", note: tr("Teal with gold and terracotta") },
    { id: "violet", label: tr("Violet"), icon: "violet", note: tr("Violet with lemon and magenta") },
  ];
  // the browser's own chrome follows the band colour of the theme
  const BAR = { light: "#2F345C", dark: "#2F345C", steppe: "#0D4A5C", violet: "#3B2462" };

  const read = () => { try { return localStorage.getItem(KEY) || ""; } catch { return ""; } };
  const write = (id) => { try { id ? localStorage.setItem(KEY, id) : localStorage.removeItem(KEY); } catch { /* private mode */ } };
  const icon = (name) => `<svg class="i" aria-hidden="true"><use href="#i-${name}"/></svg>`;

  function apply(id) {
    const root = document.documentElement;
    if (id) root.dataset.theme = id; else delete root.dataset.theme;
    const dark = id === "dark" || (!id && matchMedia("(prefers-color-scheme: dark)").matches);
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = BAR[id || (dark ? "dark" : "light")];
  }

  function mount(host) {
    host.innerHTML = `
      <button type="button" class="theme-btn" aria-haspopup="true" aria-expanded="false" aria-controls="theme-menu"></button>
      <div class="theme-menu" id="theme-menu" role="radiogroup" aria-label="${tr("Theme")}" hidden>
        ${THEMES.map((t) => `
          <button type="button" role="radio" class="theme-opt" data-theme-id="${t.id}" aria-checked="false">
            <span class="swatch ${t.id ? `sw-${t.id}` : "sw-auto"}" aria-hidden="true"></span>
            <span class="opt-text"><b>${t.label}</b><small>${t.note}</small></span>
          </button>`).join("")}
      </div>`;
    const btn = host.querySelector(".theme-btn");
    const menu = host.querySelector(".theme-menu");
    const opts = [...menu.querySelectorAll(".theme-opt")];

    const sync = () => {
      const current = read();
      const t = THEMES.find((x) => x.id === current) || THEMES[0];
      btn.innerHTML = `${icon(t.icon)}<span class="theme-label">${t.label}</span>`;
      btn.setAttribute("aria-label", tr("Theme: {name}. Change theme", { name: t.label }));
      btn.title = tr("Theme: {name}", { name: t.label });
      opts.forEach((o) => o.setAttribute("aria-checked", String(o.dataset.themeId === current)));
    };
    const open = (yes) => {
      menu.hidden = !yes;
      btn.setAttribute("aria-expanded", String(yes));
      if (yes) (opts.find((o) => o.getAttribute("aria-checked") === "true") || opts[0]).focus();
    };

    btn.addEventListener("click", () => open(menu.hidden));
    opts.forEach((o, i) => {
      o.addEventListener("click", () => { write(o.dataset.themeId); apply(o.dataset.themeId); sync(); open(false); btn.focus(); });
      o.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          opts[(i + (e.key === "ArrowDown" ? 1 : opts.length - 1)) % opts.length].focus();
        }
      });
    });
    document.addEventListener("click", (e) => { if (!host.contains(e.target)) open(false); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !menu.hidden) { open(false); btn.focus(); } });
    matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => apply(read()));
    sync();
  }

  apply(read());
  document.querySelectorAll("[data-theme-switch]").forEach(mount);
})();

/* Rows that scroll sideways with their scrollbar hidden (the directory's category chips,
   the administrators' tabs on a narrow screen): a touchpad or a finger moves them, but a
   mouse wheel only scrolls up and down, so over such a row it moves the row instead. At
   either end the wheel scrolls the page again. The directory's row also loses its fade at
   the right edge once its last chip is in view. */
(() => {
  const ROWS = ".dir-filter, .adm-tabs";
  const atEnd = (row) => row.scrollLeft >= row.scrollWidth - row.clientWidth - 1;
  document.addEventListener("wheel", (e) => {
    if (e.ctrlKey || e.shiftKey || Math.abs(e.deltaX) >= Math.abs(e.deltaY)) return;
    const row = e.target instanceof Element ? e.target.closest(ROWS) : null;
    if (!row || row.scrollWidth <= row.clientWidth) return;
    if ((e.deltaY < 0 && row.scrollLeft <= 0) || (e.deltaY > 0 && atEnd(row))) return;
    row.scrollLeft += e.deltaY * (e.deltaMode === 1 ? 32 : e.deltaMode === 2 ? row.clientWidth : 1);
    e.preventDefault();
  }, { passive: false });
  document.addEventListener("scroll", (e) => {
    const row = e.target instanceof Element && e.target.matches(ROWS) ? e.target : null;
    if (row) row.classList.toggle("at-end", atEnd(row));
  }, true);
})();
