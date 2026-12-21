// Aivela landing page: scroll reveals, the hero state preview and the re-check demo.
(function () {
  document.documentElement.classList.add('js');

  var reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  // Reveal-on-scroll. Without IO or with reduced motion, show everything at once.
  var reveals = document.querySelectorAll('.reveal');
  if ('IntersectionObserver' in window && !reduceMotion) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) {
          entry.target.classList.add('in');
          io.unobserve(entry.target);
        }
      });
    }, { rootMargin: '0px 0px -8% 0px', threshold: 0.08 });
    reveals.forEach(function (el) { io.observe(el); });
  } else {
    reveals.forEach(function (el) { el.classList.add('in'); });
  }

  /* ---------------- hero product preview ---------------- */
  var stage = document.getElementById('hero-stage');
  var tabs = stage ? Array.prototype.slice.call(stage.querySelectorAll('[data-stage-tab]')) : [];
  if (stage && tabs.length) {
    var order = tabs.map(function (b) { return b.getAttribute('data-stage-tab'); });
    var current = stage.getAttribute('data-stage') || order[0];
    var timer = null;
    var manual = false;

    function showStage(name, focusTab) {
      if (order.indexOf(name) === -1) return;
      current = name;
      stage.setAttribute('data-stage', name);
      tabs.forEach(function (b) {
        var on = b.getAttribute('data-stage-tab') === name;
        b.setAttribute('aria-selected', on ? 'true' : 'false');
        b.tabIndex = on ? 0 : -1;
        if (on && focusTab) b.focus();
      });
    }

    function stopAuto() {
      manual = true;
      if (timer) { window.clearInterval(timer); timer = null; }
    }

    tabs.forEach(function (b) {
      b.addEventListener('click', function () {
        showStage(b.getAttribute('data-stage-tab'), false);
        stopAuto();
      });
    });

    var tablist = stage.querySelector('.stage-tabs');
    if (tablist) {
      tablist.addEventListener('keydown', function (e) {
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
        e.preventDefault();
        var idx = order.indexOf(current);
        idx = (idx + (e.key === 'ArrowRight' ? 1 : order.length - 1)) % order.length;
        showStage(order[idx], true);
        stopAuto();
      });
    }

    // Keep the tab stops in sync with the initial state.
    showStage(current, false);

    // A gentle tour for visitors who just watch. Any interaction stops it for good.
    if (!reduceMotion) {
      var stageVisible = true;
      if ('IntersectionObserver' in window) {
        stageVisible = false;
        var sio = new IntersectionObserver(function (entries) {
          entries.forEach(function (entry) { stageVisible = entry.isIntersecting; });
        }, { threshold: 0.25 });
        sio.observe(stage);
      }
      timer = window.setInterval(function () {
        if (manual || document.hidden || !stageVisible) return;
        var idx = (order.indexOf(current) + 1) % order.length;
        showStage(order[idx], false);
      }, 6500);
      stage.addEventListener('pointerenter', function () {
        if (timer) { window.clearInterval(timer); timer = null; }
      });
      stage.addEventListener('focusin', function () {
        if (timer) { window.clearInterval(timer); timer = null; }
      });
    }
  }

  /* ---------------- re-check demo (sample data only) ---------------- */
  var demo = document.getElementById('reorder-demo');
  var listEl = document.getElementById('demo-list');
  var noteEl = document.getElementById('demo-note');
  if (!demo || !listEl || !noteEl) return;

  var rows = Array.prototype.slice.call(listEl.querySelectorAll('.dl-row'));
  var items = rows.map(function (row) {
    return {
      id: row.getAttribute('data-id') || '',
      name: row.getAttribute('data-name') || (row.querySelector('.dl-name') || {}).textContent || '',
      hit: row.classList.contains('hit')
    };
  });
  var target = items.filter(function (it) { return it.hit; })[0] || items[1] || items[0];
  if (!target) return;

  var note = function (key) { return demo.getAttribute('data-note-' + key) || ''; };
  var reversed = false;
  var busy = false;

  function rowHtml(item) {
    var cls = 'dl-row' + (item.hit ? ' hit' : '');
    return '<div class="' + cls + '" data-id="' + item.id + '" data-name="' + item.name + '">' +
      '<span class="dl-id">' + item.id + '</span>' +
      '<span class="dl-name">' + item.name + '</span></div>';
  }

  function render(list) {
    listEl.innerHTML = list.map(rowHtml).join('');
  }

  function setNote(text) {
    noteEl.textContent = text;
  }

  var shuffleBtn = document.getElementById('demo-shuffle');
  if (shuffleBtn) {
    shuffleBtn.addEventListener('click', function () {
      if (busy) return;
      busy = true;
      listEl.querySelectorAll('.hit').forEach(function (el) { el.classList.remove('hit'); });
      setNote(note('pending'));
      reversed = !reversed;
      var nextReversed = reversed;
      window.setTimeout(function () {
        var list = items.slice();
        if (nextReversed) list.reverse();
        render(list);
        setNote(nextReversed ? note('shuffled') : note('restored'));
        busy = false;
      }, 340);
    });
  }

  var sameBtn = document.getElementById('demo-same-name');
  if (sameBtn) {
    sameBtn.addEventListener('click', function () {
      if (busy) return;
      reversed = false;
      listEl.innerHTML =
        '<div class="dl-row hit" data-id="—" data-name="' + target.name + '"><span class="dl-id">—</span><span class="dl-name">' + target.name + '</span></div>' +
        '<div class="dl-row hit" data-id="—" data-name="' + target.name + '"><span class="dl-id">—</span><span class="dl-name">' + target.name + '</span></div>';
      setNote(note('dup'));
    });
  }
})();
