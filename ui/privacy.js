/*
 * Cairn privacy & security page wiring: scroll reveals only.
 * No network calls, no storage, no HTML injection.
 */
(function () {
  "use strict";

  document.documentElement.classList.add("js");

  function setupReveal() {
    var nodes = Array.prototype.slice.call(
      document.querySelectorAll("[data-reveal]")
    );
    if (!nodes.length) return;
    var reduced = !!(
      window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    );
    if (reduced || !window.IntersectionObserver) {
      nodes.forEach(function (node) {
        node.classList.add("in");
      });
      return;
    }
    var observer = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          if (!entry.isIntersecting) return;
          entry.target.classList.add("in");
          observer.unobserve(entry.target);
        });
      },
      { threshold: 0.12, rootMargin: "0px 0px -6% 0px" }
    );
    nodes.forEach(function (node) {
      observer.observe(node);
    });
  }

  function init() {
    setupReveal();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
