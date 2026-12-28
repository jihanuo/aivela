/* Cross-origin fixture page: keeps its own storage namespace only. */
(function () {
  "use strict";
  document.addEventListener("DOMContentLoaded", function () {
    try { localStorage.setItem("cross_marker", "C1"); } catch (err) {}
    var keys = [];
    try {
      for (var i = 0; i < localStorage.length; i += 1) { keys.push(localStorage.key(i)); }
    } catch (err) {}
    keys.sort();
    var origin = document.getElementById("cross-origin");
    if (origin) { origin.textContent = location.origin; }
    var el = document.getElementById("cross-storage-keys");
    if (el) { el.textContent = JSON.stringify(keys); }
    var st = document.getElementById("cross-status");
    if (st) { st.textContent = "cross-ready"; }
    window.__crossState = {origin: location.origin, storageKeys: keys, ready: true};
  });
})();