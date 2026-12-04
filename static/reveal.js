"use strict";

/* Headings that rise into place word by word, and blocks that come up as they
   scroll into view (finish.css draws both). A heading marked data-reveal has
   its words wrapped, each in a clipping box, and they slide up one after
   another; anything marked .reveal fades up once it is on screen. The text a
   heading says, and what a screen reader reads, stay the same. Nothing moves
   under prefers-reduced-motion; without this script everything simply shows. */

(() => {
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;

  function split(el) {
    if (el.dataset.split) return;
    el.dataset.split = "1";
    const words = el.textContent.trim().split(/\s+/);
    el.setAttribute("aria-label", el.textContent.trim());
    el.innerHTML = words.map((w, i) =>
      `<span class="rw" aria-hidden="true"><span style="--i:${i}">${w.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`)}</span></span>`)
      .join(" ");
  }

  function headings(root = document) {
    root.querySelectorAll("[data-reveal]").forEach(split);
  }

  const seen = "IntersectionObserver" in window && !still
    ? new IntersectionObserver((entries) => entries.forEach((e) => {
      if (!e.isIntersecting) return;
      e.target.classList.add("in");
      seen.unobserve(e.target);
    }), { rootMargin: "0px 0px -8% 0px", threshold: 0.08 })
    : null;

  // blocks drawn later (the events list, the news) are watched as they arrive
  function watch(root = document) {
    root.querySelectorAll(".reveal:not(.in)").forEach((el, i) => {
      if (!seen) { el.classList.add("in"); return; }
      el.style.setProperty("--d", `${Math.min(i, 8) * 50}ms`);
      seen.observe(el);
    });
  }

  if (!still) document.documentElement.classList.add("reveals");
  headings();
  watch();
  new MutationObserver(() => { headings(); watch(); })
    .observe(document.body, { childList: true, subtree: true });
})();
