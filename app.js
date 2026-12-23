// Aivela landing page: theme, navigation, reveals, hero stage, structured demo,
// re-check demo and case walkthroughs. No external dependencies.
(function () {
  var doc = document.documentElement;
  doc.classList.add('js');
  var isZh = (doc.getAttribute('lang') || '').toLowerCase().indexOf('zh') === 0;
  var reduceMotion = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);

  /* ---------------- light / dark theme ---------------- */
  var themeBtn = document.getElementById('theme-toggle');
  function systemDark() {
    return !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
  }
  function currentTheme() {
    var t = doc.getAttribute('data-theme');
    return (t === 'dark' || t === 'light') ? t : (systemDark() ? 'dark' : 'light');
  }
  function updateThemeBtn() {
    if (!themeBtn) return;
    var dark = currentTheme() === 'dark';
    var label = dark ? themeBtn.getAttribute('data-label-light') : themeBtn.getAttribute('data-label-dark');
    themeBtn.setAttribute('aria-pressed', dark ? 'true' : 'false');
    if (label) {
      themeBtn.setAttribute('aria-label', label);
      themeBtn.title = label;
    }
  }
  if (themeBtn) {
    updateThemeBtn();
    themeBtn.addEventListener('click', function () {
      var next = currentTheme() === 'dark' ? 'light' : 'dark';
      doc.setAttribute('data-theme', next);
      try { localStorage.setItem('aivela-theme', next); } catch (e) {}
      updateThemeBtn();
    });
    var mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
    if (mq) {
      var onScheme = function () {
        if (!doc.getAttribute('data-theme')) updateThemeBtn();
      };
      if (mq.addEventListener) mq.addEventListener('change', onScheme);
      else if (mq.addListener) mq.addListener(onScheme);
    }
  }

  /* ---------------- mobile navigation ---------------- */
  var navToggle = document.getElementById('nav-toggle');
  var siteNav = document.getElementById('site-nav');
  function setNav(open) {
    if (!navToggle || !siteNav) return;
    siteNav.classList.toggle('open', open);
    navToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    navToggle.setAttribute('aria-label', open
      ? (isZh ? '关闭导航菜单' : 'Close navigation')
      : (isZh ? '打开导航菜单' : 'Open navigation'));
  }
  if (navToggle && siteNav) {
    navToggle.addEventListener('click', function (e) {
      e.stopPropagation();
      setNav(!siteNav.classList.contains('open'));
    });
    siteNav.addEventListener('click', function (e) {
      if (e.target && e.target.tagName === 'A') setNav(false);
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && siteNav.classList.contains('open')) {
        setNav(false);
        navToggle.focus();
      }
    });
    document.addEventListener('click', function (e) {
      if (siteNav.classList.contains('open') && !siteNav.contains(e.target) && e.target !== navToggle) setNav(false);
    });
    window.addEventListener('resize', function () {
      if (window.innerWidth > 1100) setNav(false);
    });
  }

  /* ---------------- reveal on scroll ---------------- */
  var reveals = Array.prototype.slice.call(document.querySelectorAll('.reveal'));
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
  var stageTabs = stage ? Array.prototype.slice.call(stage.querySelectorAll('[data-stage-tab]')) : [];
  if (stage && stageTabs.length) {
    var order = stageTabs.map(function (b) { return b.getAttribute('data-stage-tab'); });
    var current = stage.getAttribute('data-stage') || order[0];
    var heroTimer = null;
    var heroManual = false;

    var showStage = function (name, focusTab) {
      if (order.indexOf(name) === -1) return;
      current = name;
      stage.setAttribute('data-stage', name);
      stageTabs.forEach(function (b) {
        var on = b.getAttribute('data-stage-tab') === name;
        b.setAttribute('aria-selected', on ? 'true' : 'false');
        b.tabIndex = on ? 0 : -1;
        if (on && focusTab) b.focus();
      });
    };
    var stopHeroAuto = function () {
      heroManual = true;
      if (heroTimer) { window.clearInterval(heroTimer); heroTimer = null; }
    };
    stageTabs.forEach(function (b) {
      b.addEventListener('click', function () {
        showStage(b.getAttribute('data-stage-tab'), false);
        stopHeroAuto();
      });
    });
    var stageTablist = stage.querySelector('.stage-tabs');
    if (stageTablist) {
      stageTablist.addEventListener('keydown', function (e) {
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
        e.preventDefault();
        var idx = order.indexOf(current);
        idx = (idx + (e.key === 'ArrowRight' ? 1 : order.length - 1)) % order.length;
        showStage(order[idx], true);
        stopHeroAuto();
      });
    }
    showStage(current, false);

    if (!reduceMotion) {
      var stageVisible = true;
      if ('IntersectionObserver' in window) {
        stageVisible = false;
        var sio = new IntersectionObserver(function (entries) {
          entries.forEach(function (entry) { stageVisible = entry.isIntersecting; });
        }, { threshold: 0.25 });
        sio.observe(stage);
      }
      heroTimer = window.setInterval(function () {
        if (heroManual || document.hidden || !stageVisible) return;
        var idx = (order.indexOf(current) + 1) % order.length;
        showStage(order[idx], false);
      }, 6500);
      stage.addEventListener('pointerenter', function () {
        if (heroTimer) { window.clearInterval(heroTimer); heroTimer = null; }
      });
      stage.addEventListener('focusin', function () {
        if (heroTimer) { window.clearInterval(heroTimer); heroTimer = null; }
      });
    }
  }

  /* ---------------- structured understanding demo ---------------- */
  var struct = document.getElementById('struct-demo');
  if (struct) {
    var stepTabs = Array.prototype.slice.call(struct.querySelectorAll('[data-step-tab]'));
    var stepPanels = Array.prototype.slice.call(struct.querySelectorAll('[data-step-panel]'));
    var infoSteps = Array.prototype.slice.call(struct.querySelectorAll('[data-info-step]'));
    var replayBtn = document.getElementById('struct-replay');
    var stepIndex = 0;
    var stepTimer = null;
    var stepManual = false;
    var stepVisible = true;

    var showStep = function (idx, focusTab) {
      if (idx < 0 || idx >= stepTabs.length) return;
      stepIndex = idx;
      stepTabs.forEach(function (b, i) {
        var on = i === idx;
        b.setAttribute('aria-selected', on ? 'true' : 'false');
        b.tabIndex = on ? 0 : -1;
        if (on && focusTab) b.focus();
      });
      stepPanels.forEach(function (p) {
        var i = parseInt(p.getAttribute('data-step-panel'), 10);
        p.classList.toggle('active', i === idx);
      });
      infoSteps.forEach(function (p) {
        var i = parseInt(p.getAttribute('data-info-step'), 10);
        p.classList.toggle('active', i === idx);
      });
    };
    stepTabs.forEach(function (b) {
      b.addEventListener('click', function () {
        showStep(parseInt(b.getAttribute('data-step-tab'), 10), false);
        stepManual = true;
        if (stepTimer) { window.clearInterval(stepTimer); stepTimer = null; }
      });
    });
    var stepTablist = struct.querySelector('.step-tabs');
    if (stepTablist) {
      stepTablist.addEventListener('keydown', function (e) {
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
        e.preventDefault();
        var next = (stepIndex + (e.key === 'ArrowRight' ? 1 : stepTabs.length - 1)) % stepTabs.length;
        showStep(next, true);
        stepManual = true;
        if (stepTimer) { window.clearInterval(stepTimer); stepTimer = null; }
      });
    }
    showStep(0, false);

    if (!reduceMotion) {
      if ('IntersectionObserver' in window) {
        stepVisible = false;
        var stio = new IntersectionObserver(function (entries) {
          entries.forEach(function (entry) { stepVisible = entry.isIntersecting; });
        }, { threshold: 0.25 });
        stio.observe(struct);
      }
      stepTimer = window.setInterval(function () {
        if (stepManual || document.hidden || !stepVisible) return;
        showStep((stepIndex + 1) % stepTabs.length, false);
      }, 5200);
      struct.addEventListener('pointerenter', function () {
        if (stepTimer) { window.clearInterval(stepTimer); stepTimer = null; }
      });
      struct.addEventListener('focusin', function () {
        if (stepTimer) { window.clearInterval(stepTimer); stepTimer = null; }
      });
      if (replayBtn) {
        replayBtn.addEventListener('click', function () {
          stepManual = false;
          showStep(0, false);
          if (!stepTimer) {
            stepTimer = window.setInterval(function () {
              if (stepManual || document.hidden || !stepVisible) return;
              showStep((stepIndex + 1) % stepTabs.length, false);
            }, 5200);
          }
        });
      }
    } else if (replayBtn) {
      replayBtn.hidden = true;
    }
  }

  /* ---------------- re-check demo (sample data only) ---------------- */
  var demo = document.getElementById('reorder-demo');
  var listEl = document.getElementById('demo-list');
  var noteEl = document.getElementById('demo-note');
  if (demo && listEl && noteEl) {
    var rows = Array.prototype.slice.call(listEl.querySelectorAll('.dl-row'));
    var items = rows.map(function (row) {
      return {
        id: row.getAttribute('data-id') || '',
        name: row.getAttribute('data-name') || (row.querySelector('.dl-name') || {}).textContent || '',
        hit: row.classList.contains('hit')
      };
    });
    var target = items.filter(function (it) { return it.hit; })[0] || items[1] || items[0];
    if (target) {
      var note = function (key) { return demo.getAttribute('data-note-' + key) || ''; };
      var reversed = false;
      var busy = false;
      var rowHtml = function (item) {
        var cls = 'dl-row' + (item.hit ? ' hit' : '');
        return '<div class="' + cls + '" data-id="' + item.id + '" data-name="' + item.name + '">' +
          '<span class="dl-id">' + item.id + '</span>' +
          '<span class="dl-name">' + item.name + '</span></div>';
      };
      var render = function (list) { listEl.innerHTML = list.map(rowHtml).join(''); };
      var setNote = function (text) { noteEl.textContent = text; };

      var shuffleBtn = document.getElementById('demo-shuffle');
      if (shuffleBtn) {
        shuffleBtn.addEventListener('click', function () {
          if (busy) return;
          busy = true;
          Array.prototype.forEach.call(listEl.querySelectorAll('.hit'), function (el) { el.classList.remove('hit'); });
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
    }
  }

  /* ---------------- case walkthroughs ---------------- */
  var caseSection = document.getElementById('cases');
  var caseTabs = Array.prototype.slice.call(document.querySelectorAll('[data-case-tab]'));
  var casePanels = Array.prototype.slice.call(document.querySelectorAll('[data-case-panel]'));
  var casesPlay = document.getElementById('cases-play');
  if (caseSection && caseTabs.length && casePanels.length) {
    var caseIndex = 0;
    var frameState = casePanels.map(function () { return 0; });
    var frameTimers = null;
    var casesPlaying = !reduceMotion;
    var casesVisible = true;

    var frameButtons = function (panel) {
      return Array.prototype.slice.call(panel.querySelectorAll('.frame'));
    };
    var showFrame = function (panelIdx, frameIdx) {
      var panel = casePanels[panelIdx];
      if (!panel) return;
      var frames = frameButtons(panel);
      if (!frames.length) return;
      var idx = ((frameIdx % frames.length) + frames.length) % frames.length;
      frameState[panelIdx] = idx;
      frames.forEach(function (f, i) {
        var on = i === idx;
        f.classList.toggle('active', on);
        f.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
    };
    var updateCasesPlay = function () {
      if (!casesPlay) return;
      casesPlay.setAttribute('aria-pressed', casesPlaying ? 'true' : 'false');
      casesPlay.textContent = casesPlaying
        ? (casesPlay.getAttribute('data-play') || 'Pause previews')
        : (casesPlay.getAttribute('data-pause') || 'Play previews');
    };
    var showCase = function (idx, focusTab) {
      if (idx < 0 || idx >= caseTabs.length) return;
      caseIndex = idx;
      caseTabs.forEach(function (b, i) {
        var on = i === idx;
        b.setAttribute('aria-selected', on ? 'true' : 'false');
        b.tabIndex = on ? 0 : -1;
        if (on && focusTab) b.focus();
      });
      casePanels.forEach(function (p, i) {
        var on = i === idx;
        p.hidden = !on;
        p.classList.toggle('active', on);
        if (on) showFrame(i, frameState[i]);
      });
    };
    var stopCasesAuto = function () {
      casesPlaying = false;
      if (frameTimers) { window.clearInterval(frameTimers); frameTimers = null; }
      updateCasesPlay();
    };

    caseTabs.forEach(function (b) {
      b.addEventListener('click', function () {
        showCase(parseInt(b.getAttribute('data-case-tab'), 10), false);
        stopCasesAuto();
      });
    });
    casePanels.forEach(function (panel, pIdx) {
      frameButtons(panel).forEach(function (f, fIdx) {
        f.addEventListener('click', function () {
          showFrame(pIdx, fIdx);
          stopCasesAuto();
        });
      });
    });
    var caseTablist = caseSection.querySelector('.case-tabs');
    if (caseTablist) {
      caseTablist.addEventListener('keydown', function (e) {
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
        e.preventDefault();
        var next = (caseIndex + (e.key === 'ArrowRight' ? 1 : caseTabs.length - 1)) % caseTabs.length;
        showCase(next, true);
        stopCasesAuto();
      });
    }
    showCase(0, false);

    if (reduceMotion) {
      casesPlaying = false;
      if (casesPlay) casesPlay.hidden = true;
      updateCasesPlay();
    } else {
      if ('IntersectionObserver' in window) {
        casesVisible = false;
        var caso = new IntersectionObserver(function (entries) {
          entries.forEach(function (entry) { casesVisible = entry.isIntersecting; });
        }, { threshold: 0.2 });
        caso.observe(caseSection);
      }
      updateCasesPlay();
      frameTimers = window.setInterval(function () {
        if (!casesPlaying || document.hidden || !casesVisible) return;
        var panel = casePanels[caseIndex];
        if (!panel) return;
        showFrame(caseIndex, frameState[caseIndex] + 1);
      }, 3200);
      if (casesPlay) {
        casesPlay.addEventListener('click', function () {
          if (casesPlaying) {
            stopCasesAuto();
          } else {
            casesPlaying = true;
            updateCasesPlay();
            if (!frameTimers) {
              frameTimers = window.setInterval(function () {
                if (!casesPlaying || document.hidden || !casesVisible) return;
                var panel = casePanels[caseIndex];
                if (!panel) return;
                showFrame(caseIndex, frameState[caseIndex] + 1);
              }, 3200);
            }
          }
        });
      }
    }
  }
})();
