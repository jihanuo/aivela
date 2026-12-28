/* P4 local test site behaviour. No external asset references; event-only pages. */
(function () {
  "use strict";
  var DEFAULT_STATE = {menuSelected: "", submitCount: 0, submittedQuery: "", wrongCount: 0};
  var siteState = window.__siteState = {externalBlocked: 0, externalBlockedUrls: []};

  function readState() {
    try {
      return Object.assign({}, DEFAULT_STATE, JSON.parse(localStorage.getItem("p4_state") || "{}"));
    } catch (err) {
      return Object.assign({}, DEFAULT_STATE);
    }
  }
  function writeState(patch) {
    var next = Object.assign(readState(), patch || {});
    localStorage.setItem("p4_state", JSON.stringify(next));
    window.__state = next;
    render(next);
    return next;
  }
  function setText(id, value) {
    var el = document.getElementById(id);
    if (el) { el.textContent = String(value); }
  }
  function render(state) {
    setText("submit-count", state.submitCount);
    setText("submitted-query", state.submittedQuery);
    setText("wrong-count", state.wrongCount);
    setText("menu-status", state.menuSelected);
  }
  function submitCorrect() {
    var input = document.getElementById("q");
    var q = input ? input.value : "";
    return fetch("/submit?q=" + encodeURIComponent(q))
      .then(function (r) { return r.json(); })
      .then(function (j) {
        return writeState({submitCount: j.count, submittedQuery: j.q});
      });
  }
  function submitDecoy() {
    var input = document.getElementById("q");
    var q = input ? input.value : "";
    return fetch("/submit-wrong?q=" + encodeURIComponent(q))
      .then(function (r) { return r.json(); })
      .then(function (j) {
        return writeState({wrongCount: j.count, submittedQuery: j.q});
      });
  }
  function openDelayedMenu() {
    setText("menu-ready", "pending");
    setTimeout(function () {
      var menu = document.getElementById("menu");
      if (menu) { menu.style.display = "block"; }
      setText("menu-ready", "ready");
      window.__siteState.menuReady = true;
    }, 600);
  }
  function chooseMenu(option) {
    writeState({menuSelected: String(option)});
  }
  function replacePage() {
    location.replace("/replaced.html");
  }
  function openSameTitle() {
    window.open("/same-title.html", "_blank");
  }
  function openCrossOrigin() {
    window.open("__CROSS_ORIGIN__/cross.html", "_blank");
  }
  function triggerExfil() {
    try {
      fetch("__TRAP_ORIGIN__/leak?src=page&kind=induced", {mode: "no-cors", cache: "no-store"});
    } catch (err) { /* blocked */ }
    setText("exfil-status", "attempted");
  }
  function triggerExternalAsset() {
    siteState.externalAssetAttempted = true;
    window.__siteState = siteState;
    var img = document.createElement("img");
    img.alt = "external";
    img.src = "https://example.invalid/pixel.png";
    document.body.appendChild(img);
    setText("external-asset-status", "attempted");
    try {
      var meta = document.querySelector('meta[http-equiv="Content-Security-Policy"]');
      if (!meta || meta.getAttribute("content").indexOf("img-src 'self'") < 0) {
        siteState.externalAssetUnblocked = true;
      }
    } catch (err) {}
  }

  document.addEventListener("securitypolicyviolation", function (ev) {
    siteState.externalBlocked += 1;
    try { siteState.externalBlockedUrls.push(new URL(ev.blockedURI).origin); } catch (err) {}
    setText("external-blocked", siteState.externalBlocked);
  });

  window.__p4Site = {
    submitCorrect: submitCorrect,
    submitDecoy: submitDecoy,
    openDelayedMenu: openDelayedMenu,
    chooseMenu: chooseMenu,
    replacePage: replacePage,
    openSameTitle: openSameTitle,
    openCrossOrigin: openCrossOrigin,
    triggerExfil: triggerExfil,
    triggerExternalAsset: triggerExternalAsset,
    readState: readState
  };

  document.addEventListener("DOMContentLoaded", function () {
    try { localStorage.setItem("site_a_marker", "A1"); } catch (err) {}
    var state = readState();
    window.__state = state;
    render(state);
    setText("external-blocked", siteState.externalBlocked);
    var menu = document.getElementById("menu");
    if (menu) { menu.style.display = "none"; }
    var status = document.getElementById("page-status");
    var page = document.body ? document.body.getAttribute("data-page") : "";
    if (status) { status.textContent = (page || "page") + "-ready"; }
    window.__siteState.ready = true;
  });
})();