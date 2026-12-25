'use strict';
/*
 * Aivie by Aivela v2 floating shell: IME-style input bar, task pill and compact cards.
 *
 * The host (src/floating.rs) drives this file with:
 *   window.__floating.state(snapshot)   contract snapshot + rich UI fields
 *   window.__floating.mode("...")       view hint from the host
 *   window.__floating.quick_closed()    the input pill lost focus / was closed
 *   window.__floating.prefill(text)     pre-fill the input pill ("Use again")
 *
 * Two windows share this document: the primary window (`pillRoot`) renders
 * the idle icon/bar, the running task pill and the cards above it; the
 * focusable quick window (`view-quick`) renders the input pill. Every intent
 * goes out as JSON through window.ipc.postMessage. Nothing here approves a
 * confirmation: only the separate confirm card can.
 */
(function () {
  var HOST = !!(window.ipc && typeof window.ipc.postMessage === 'function');
  var INPUT_WINDOW = window.__floating_initial === 'quick';
  if (INPUT_WINDOW) { try { document.title = 'Aivela Floating Quick'; } catch (e) {} }
  // Early style default so no flash can occur before the first snapshot.
  try {
    var earlyStyle = localStorage.getItem('ff-ui-style');
    if (earlyStyle !== 'google-material' && earlyStyle !== 'apple-glass') earlyStyle = 'google-material';
    document.documentElement.setAttribute('data-ui-style', earlyStyle);
  } catch (e) {
    document.documentElement.setAttribute('data-ui-style', 'google-material');
  }
  var ACTIVE_PHASES = {
    planning: 1, running: 1, waiting: 1, needs_approval: 1, revising: 1,
    pausing: 1, paused: 1, recovering: 1, cancelling: 1, updating: 1
  };
  var FL_TEXT = {
    en: {
      ask: 'Ask Aivie…',
      listening: 'Listening… release to speak',
      live: 'Live', send: 'Send', holdToTalk: 'Hold to talk', listeningShort: 'Listening',
      liveListening: 'Live · listening',
      runningShort: 'Running', captions: 'Live captions',
      roleYou: 'You', roleAssistant: 'Aivie', bargeIn: 'Interrupted',
      fullScreen: 'Full screen',
      app: 'App',
      task: 'Task',
      working: 'Working',
      waiting: 'Waiting for confirmation',
      paused: 'Paused',
      done: 'Done',
      failed: 'Failed',
      stopped: 'Stopped',
      unknown: 'Result unknown',
      currentRun: 'Current run',
      lastRun: 'Last run',
      steps: 'Steps',
      noSteps: 'No steps recorded yet.',
      evidence: 'Evidence',
      verified: '{done} / {total} verified',
      verifiedN: '{done} verified',
      journal: '{n} in journal',
      localChecks: 'Checks stay on this PC',
      pause: 'Pause', resume: 'Resume', stop: 'Stop', close: 'Close', revise: 'Revise…',
      completedEyebrow: 'Completed', errorEyebrow: 'Could not start', errorTask: 'Task failed',
      result: 'Result', engineNotReady: 'The smart engine is not ready',
      viewReceipt: 'View receipt', useAgain: 'Use again', openSettings: 'Open settings', retry: 'Retry',
      dismiss: 'Dismiss', liveOff: 'Live voice is off',
      scopeTitle: 'Target app', modeTitle: 'Mode',
      modes: { 'dry-run': 'Preview only', 'background': 'In-app', 'drive': 'Control PC', 'guide': 'Show me' },
      modeHints: { 'dry-run': 'Plan only', 'background': 'Inside one app', 'drive': 'Real input', 'guide': 'Show, not act' },
      phases: {
        idle: 'Idle', planning: 'Planning', running: 'Working', waiting: 'Waiting', needs_approval: 'Needs approval',
        revising: 'Revising', pausing: 'Pausing', paused: 'Paused', recovering: 'Recovering', cancelling: 'Stopping',
        completed: 'Completed', failed: 'Failed', unknown: 'Result unknown', updating: 'Updating', done: 'Completed',
        cancelled: 'Cancelled', stopped: 'Stopped'
      },
      ops: { act: 'Act', observe: 'Observe', plan: 'Plan', verify: 'Verify', confirm: 'Confirm', recover: 'Recover' },
      statuses: { succeeded: 'succeeded', failed: 'failed', running: 'running', pending: 'pending', awaiting_confirm: 'awaiting confirmation' },
      selectApp: 'Choose app', driveLocked: 'Enable in Settings first',
      sharing: 'Sharing', offline: 'Host not connected', micUnavailable: 'Microphone unavailable',
      liveNotConfigured: 'Live voice is not configured — enable it in Settings'
    },
    'zh-CN': {
      ask: '问问 Aivie…',
      listening: '正在聆听… 松开快捷键结束',
      live: '实时语音', send: '发送', holdToTalk: '按住说话', listeningShort: '聆听中',
      liveListening: '实时语音 · 聆听中',
      runningShort: '运行中', captions: '实时字幕',
      roleYou: '你', roleAssistant: 'Aivie', bargeIn: '已打断',
      fullScreen: '全屏',
      app: '应用',
      task: '任务',
      working: '执行中',
      waiting: '等待确认',
      paused: '已暂停',
      done: '已完成',
      failed: '失败',
      stopped: '已停止',
      unknown: '结果未知',
      currentRun: '正在执行',
      lastRun: '最近任务',
      steps: '执行步骤',
      noSteps: '暂无步骤记录。',
      evidence: '执行证据',
      verified: '{done} / {total} 已验证',
      verifiedN: '已验证 {done} 项',
      journal: '日志 {n} 条',
      localChecks: '校验在本机完成',
      pause: '暂停', resume: '继续', stop: '停止', close: '关闭', revise: '修改…',
      completedEyebrow: '已完成', errorEyebrow: '无法开始', errorTask: '任务失败',
      result: '结果', engineNotReady: '智能引擎未就绪',
      viewReceipt: '查看回执', useAgain: '再次使用', openSettings: '打开设置', retry: '重试',
      dismiss: '关闭', liveOff: '实时语音已关闭',
      scopeTitle: '目标应用', modeTitle: '模式',
      modes: { 'dry-run': '仅预览', 'background': '应用内', 'drive': '控制电脑', 'guide': '演示给我看' },
      modeHints: { 'dry-run': '只规划不操作', 'background': '只在一个应用内', 'drive': '真实鼠标键盘', 'guide': '只讲解不执行' },
      phases: {
        idle: '空闲', planning: '规划中', running: '执行中', waiting: '等待中', needs_approval: '等待确认',
        revising: '调整计划', pausing: '暂停中', paused: '已暂停', recovering: '恢复中', cancelling: '停止中',
        completed: '已完成', failed: '失败', unknown: '结果未知', updating: '更新中', done: '已完成',
        cancelled: '已取消', stopped: '已停止'
      },
      ops: { act: '执行', observe: '观察', plan: '规划', verify: '验证', confirm: '确认', recover: '恢复' },
      statuses: { succeeded: '成功', failed: '失败', running: '执行中', pending: '等待中', awaiting_confirm: '等待确认' },
      selectApp: '选择应用', driveLocked: '请先在设置中启用',
      sharing: '共享中', offline: '未连接到主程序', micUnavailable: '麦克风不可用',
      liveNotConfigured: '实时语音尚未配置——请在设置中开启'
    }
  };
  var snap = {};
  var panelOpen = false;
  var scopeOpen = false;
  var lastSize = { primary: '', input: '' };
  var liveOnLocal = false;

  function send(cmd) {
    if (!HOST) return;
    try { window.ipc.postMessage(JSON.stringify(cmd)); } catch (e) {}
  }
  function str(v) { return typeof v === 'string' ? v : ''; }
  function num(v) { var n = Number(v); return isFinite(n) ? n : 0; }
  function tf(key, vars) {
    var lang = flLang();
    var table = FL_TEXT[lang] || FL_TEXT.en;
    var root = table, fallback = FL_TEXT.en;
    var parts = String(key).split('.');
    for (var i = 0; i < parts.length; i++) {
      root = root && typeof root === 'object' ? root[parts[i]] : undefined;
      fallback = fallback && typeof fallback === 'object' ? fallback[parts[i]] : undefined;
    }
    var out = root != null ? root : (fallback != null ? fallback : key);
    if (typeof out !== 'string') out = String(out);
    if (vars) {
      Object.keys(vars).forEach(function (k) { out = out.split('{' + k + '}').join(String(vars[k])); });
    }
    return out;
  }
  function flLang() {
    var raw = str(snap.language).toLowerCase();
    if (raw.indexOf('zh') === 0) return 'zh-CN';
    if (raw.indexOf('en') === 0) return 'en';
    try { return String(navigator.language || '').toLowerCase().indexOf('zh') === 0 ? 'zh-CN' : 'en'; } catch (e) { return 'en'; }
  }
  function $(id) { return document.getElementById(id); }
  function phaseLabel(p) {
    var v = tf('phases.' + p);
    return v === 'phases.' + p ? str(p) : v;
  }
  function modeLabel(m) {
    var v = tf('modes.' + m);
    return v === 'modes.' + m ? str(m) : v;
  }
  function opLabel(op) {
    var p = str(op).split(':')[0].split('/')[0].toLowerCase();
    var v = tf('ops.' + p);
    return v === 'ops.' + p ? 'Act' : v;
  }
  function applyTheme() {
    document.documentElement.lang = flLang();
    var want = str(snap.theme).toLowerCase();
    var dark;
    try {
      dark = want === 'dark' || (want !== 'light' && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
    } catch (e) { dark = want === 'dark'; }
    document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');
    if (document.body) {
      document.body.classList.toggle('p-dark-mode', dark);
      document.body.classList.toggle('p-light-mode', !dark);
      document.body.setAttribute('data-p-theme', dark ? 'darkmode' : 'lightmode');
    }
    var material = str(snap.material).toLowerCase();
    if (!['acrylic', 'mica', 'tint', 'solid'].includes(material)) material = 'tint';
    document.documentElement.setAttribute('data-material', material);
    var feedback = str(snap.feedback_mode).toLowerCase();
    if (!['quiet', 'collaborative', 'guided'].includes(feedback)) feedback = 'collaborative';
    document.documentElement.setAttribute('data-feedback-mode', feedback);
    var uiStyle = str(snap.ui_style).toLowerCase();
    if (uiStyle !== 'apple-glass' && uiStyle !== 'google-material') {
      try { uiStyle = localStorage.getItem('ff-ui-style') || ''; } catch (e) { uiStyle = ''; }
    }
    if (uiStyle !== 'apple-glass' && uiStyle !== 'google-material') uiStyle = 'google-material';
    document.documentElement.setAttribute('data-ui-style', uiStyle);
    if (str(snap.ui_style)) { try { localStorage.setItem('ff-ui-style', uiStyle); } catch (e) {} }
    if (snap.reduced_motion === true) document.documentElement.setAttribute('data-reduced-motion', '1');
    else document.documentElement.removeAttribute('data-reduced-motion');
  }

  function currentTask() {
    var task = snap.task;
    if (!task || typeof task !== 'object') return null;
    return task;
  }
  function taskActive(task) { return !!(task && ACTIVE_PHASES[str(task.phase).toLowerCase()]); }
  function richRun(id) {
    var run = snap.run;
    if (!run || typeof run !== 'object') return null;
    if (id != null && str(run.id) !== str(id)) return null;
    return run;
  }
  function progressText(task) {
    if (!task) return '';
    var done = task.verified_count, total = task.total;
    if (done == null && total == null) return '';
    if (total == null) return tf('verifiedN', { done: done });
    return tf('verified', { done: num(done), total: num(total) });
  }
  function translateChromeTexts() {
    var tr = $('barText');
    if (tr) tr.textContent = tf('ask');
    var qi = $('q-input');
    if (qi) {
      qi.setAttribute('placeholder', listening ? tf('listening') : tf('ask'));
      qi.setAttribute('aria-label', tf('ask'));
    }
    var form = $('inputForm');
    if (form) form.setAttribute('aria-label', tf('ask'));
    var sendBtn = $('q-send');
    if (sendBtn) sendBtn.setAttribute('aria-label', tf('send'));
    var micBtn = $('q-mic');
    if (micBtn) micBtn.setAttribute('aria-label', tf('holdToTalk'));
    ['tpClose', 'rcClose', 'ecClose'].forEach(function (id) {
      var el = $(id);
      if (el) el.textContent = tf('close');
    });
    var live = $('q-live');
    if (live) live.setAttribute('aria-label', tf('live'));
    var strip = $('subtitleStrip');
    if (strip) strip.setAttribute('aria-label', tf('captions'));
  }

  /* ---------------- V3 live captions ----------------
     Shows the current non-final partial plus the latest final transcript from
     `snap.transcripts` (role-aware), then fades out after a short idle while
     preserving the last final briefly. Empty transcripts hide the strip. */
  var PARTIAL_TTL_MS = 3000;
  var FINAL_TTL_MS = 6000;
  var FADE_MS = 240;
  var subState = {
    partialKey: '', finalKey: '', partial: null, final: null,
    partialAt: 0, finalAt: 0, expireTimer: null, hideTimer: null, shown: false
  };
  function roleInfo(role) {
    var r = str(role).toLowerCase();
    if (r.indexOf('user') >= 0 || r.indexOf('you') >= 0 || r === 'me') return { cls: 'user', label: tf('roleYou') };
    if (r.indexOf('assist') >= 0 || r.indexOf('agent') >= 0 || r.indexOf('aivie') >= 0 || r.indexOf('model') >= 0) {
      return { cls: 'assistant', label: tf('roleAssistant') };
    }
    return { cls: 'assistant', label: tf('roleAssistant') };
  }
  function reducedMotionNow() {
    if (snap.reduced_motion === true) return true;
    try { return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches); } catch (e) { return false; }
  }
  function latestTranscriptLines() {
    var list = Array.isArray(snap.transcripts) ? snap.transcripts : [];
    var lastFinalIdx = -1;
    var finalLine = null;
    for (var i = 0; i < list.length; i++) {
      var it = list[i];
      if (!it || typeof it !== 'object') continue;
      var text = str(it.text).trim();
      if (!text) continue;
      if (it.is_final === true) {
        lastFinalIdx = i;
        finalLine = { idx: i, role: str(it.role), text: text };
      }
    }
    var partialLine = null;
    for (var j = lastFinalIdx + 1; j < list.length; j++) {
      var p = list[j];
      if (!p || typeof p !== 'object') continue;
      var ptext = str(p.text).trim();
      if (!ptext) continue;
      if (p.is_final === true) continue;
      partialLine = { idx: j, role: str(p.role), text: ptext };
    }
    return { partial: partialLine, final: finalLine };
  }
  function setSubtitleLine(id, line) {
    var row = $(id);
    if (!row) return;
    var roleEl = $(id + 'Role');
    var textEl = $(id + 'Text');
    if (!line) { row.classList.add('hidden'); return; }
    var info = roleInfo(line.role);
    row.dataset.role = info.cls;
    row.classList.remove('hidden');
    if (roleEl) roleEl.textContent = info.label;
    if (textEl) textEl.textContent = line.text;
  }
  function renderSubtitles() {
    var strip = $('subtitleStrip');
    if (!strip) return;
    var lines = latestTranscriptLines();
    var now = Date.now();
    var pKey = lines.partial ? (lines.partial.idx + '\u0000' + lines.partial.role + '\u0000' + lines.partial.text) : '';
    var fKey = lines.final ? (lines.final.idx + '\u0000' + lines.final.role + '\u0000' + lines.final.text) : '';
    if (pKey !== subState.partialKey) {
      subState.partialKey = pKey;
      subState.partial = lines.partial;
      subState.partialAt = lines.partial ? now : 0;
    }
    if (fKey !== subState.finalKey) {
      subState.finalKey = fKey;
      subState.final = lines.final;
      subState.finalAt = lines.final ? now : 0;
    }
    var pVisible = !!subState.partial && now - subState.partialAt <= PARTIAL_TTL_MS;
    var fVisible = !!subState.final && now - subState.finalAt <= FINAL_TTL_MS;
    // Expired lines stay null until a new transcript arrives (the same entry
    // does not re-arm its timer on every 15 Hz mic-level render).
    var shownPartial = pVisible ? subState.partial : null;
    var shownFinal = fVisible ? subState.final : null;
    var anyVisible = !!(shownPartial || shownFinal);
    if (subState.expireTimer) { clearTimeout(subState.expireTimer); subState.expireTimer = null; }
    if (anyVisible) {
      if (subState.hideTimer) { clearTimeout(subState.hideTimer); subState.hideTimer = null; }
      var wasHidden = strip.classList.contains('hidden');
      strip.classList.remove('hidden');
      strip.classList.remove('fading');
      setSubtitleLine('subtitleFinal', shownFinal);
      setSubtitleLine('subtitlePartial', shownPartial);
      // Schedule the next expiry check.
      var pLeft = pVisible ? (subState.partialAt + PARTIAL_TTL_MS - now) : null;
      var fLeft = fVisible ? (subState.finalAt + FINAL_TTL_MS - now) : null;
      var next = null;
      if (pLeft != null) next = pLeft;
      if (fLeft != null && (next == null || fLeft < next)) next = fLeft;
      if (next != null) {
        subState.expireTimer = setTimeout(function () { renderSubtitles(); }, Math.max(20, Math.ceil(next) + 15));
      }
      if (!subState.shown || wasHidden) { subState.shown = true; requestAnimationFrame(syncSize); }
    } else {
      if (!strip.classList.contains('hidden') && !strip.classList.contains('fading')) {
        if (reducedMotionNow()) {
          strip.classList.add('hidden');
          setSubtitleLine('subtitleFinal', null);
          setSubtitleLine('subtitlePartial', null);
          subState.shown = false;
          requestAnimationFrame(syncSize);
        } else {
          strip.classList.add('fading');
          subState.hideTimer = setTimeout(function () {
            subState.hideTimer = null;
            var stillEmpty = !(subState.partial && Date.now() - subState.partialAt <= PARTIAL_TTL_MS) &&
              !(subState.final && Date.now() - subState.finalAt <= FINAL_TTL_MS);
            if (!stillEmpty) { strip.classList.remove('fading'); return; }
            strip.classList.add('hidden');
            strip.classList.remove('fading');
            setSubtitleLine('subtitleFinal', null);
            setSubtitleLine('subtitlePartial', null);
            subState.shown = false;
            requestAnimationFrame(syncSize);
          }, FADE_MS);
        }
      }
    }
  }

  /* ---------------- input window ---------------- */
  var listening = false;

  function renderScopePop() {
    var pop = $('scopePop');
    if (!pop) return;
    while (pop.firstChild) pop.removeChild(pop.firstChild);
    if (!scopeOpen) { pop.classList.add('hidden'); return; }
    pop.classList.remove('hidden');
    var apps = Array.isArray(snap.apps) ? snap.apps : [];
    var currentApp = str(snap.private_app);
    var title = document.createElement('div');
    title.className = 'sp-title p-menu__header';
    title.textContent = tf('app');
    pop.appendChild(title);
    var full = document.createElement('button');
    full.type = 'button';
    full.className = 'sp-item p-menu__item' + (currentApp === '' ? ' on is-selected' : '');
    full.textContent = tf('fullScreen');
    full.addEventListener('click', function () {
      send({ cmd: 'set_private', app: '' });
      closeScope();
    });
    pop.appendChild(full);
    apps.slice(0, 6).forEach(function (a) {
      var exe = str(a.exe), ttl = str(a.title);
      if (!exe) return;
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'sp-item p-menu__item' + (currentApp.toLowerCase() === exe.toLowerCase() ? ' on is-selected' : '');
      b.textContent = exe;
      if (ttl && ttl.toLowerCase() !== exe.toLowerCase()) {
        var small = document.createElement('small');
        small.textContent = ttl.slice(0, 22);
        b.appendChild(small);
      }
      b.addEventListener('click', function () {
        send({ cmd: 'set_private', app: exe });
        closeScope();
      });
      pop.appendChild(b);
    });
    if (!apps.length) {
      var none = document.createElement('div');
      none.className = 'sp-title p-menu__header';
      none.textContent = tf('selectApp');
      pop.appendChild(none);
    }
    var sep = document.createElement('div');
    sep.className = 'sp-sep p-menu__separator';
    pop.appendChild(sep);
    var mt = document.createElement('div');
    mt.className = 'sp-title p-menu__header';
    mt.textContent = tf('modeTitle');
    pop.appendChild(mt);
    var currentMode = str(snap.mode) || 'dry-run';
    ['dry-run', 'background', 'drive', 'guide'].forEach(function (m) {
      var enabled = m !== 'drive' || snap.drive_consent === true;
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'sp-item p-menu__item' + (currentMode === m ? ' on is-selected' : '');
      b.disabled = !enabled;
      if (!enabled) b.title = tf('driveLocked');
      b.textContent = modeLabel(m);
      var small = document.createElement('small');
      small.textContent = enabled ? tf('modeHints.' + m) : tf('driveLocked');
      b.appendChild(small);
      b.addEventListener('click', function () {
        if (!enabled) return;
        send({ cmd: 'set_mode', mode: m });
        closeScope();
      });
      pop.appendChild(b);
    });
  }
  function closeScope() {
    if (!scopeOpen) return;
    scopeOpen = false;
    renderScopePop();
    syncSize();
  }
  function openScope() {
    scopeOpen = true;
    renderScopePop();
    requestAnimationFrame(syncSize);
  }

  function renderInput() {
    var root = $('view-quick');
    root.classList.remove('hidden');
    var pill = $('inputForm');
    var input = $('q-input');
    var live = $('q-live');
    if (listening) {
      pill.classList.add('listening');
      input.disabled = false;
      input.placeholder = tf('listening');
      input.value = input.value || '';
    } else {
      pill.classList.remove('listening');
      input.placeholder = tf('ask');
    }
    var label = str(snap.private_app) || tf('fullScreen');
    var chip = $('scopeChipLabel');
    if (chip) chip.textContent = label;
    var capture = snap.screen && snap.screen.state === 'streaming';
    var qc = $('q-capture');
    if (qc) qc.classList.toggle('hidden', !capture);
    var canLive = snap.live_available === true || snap.live_enabled === true;
    var liveNow = snap.live_enabled === true || liveOnLocal;
    if (live) {
      live.classList.toggle('hidden', !canLive);
      live.setAttribute('aria-pressed', liveNow ? 'true' : 'false');
      var mic = str(snap.mic).toLowerCase();
      live.disabled = mic === 'unavailable' || mic === 'error' || (snap.live_available === false && !snap.live_enabled);
      live.title = snap.live_available === false && !snap.live_enabled ? tf('liveNotConfigured') : tf('live');
    }
    var sendBtn = $('q-send');
    if (sendBtn) sendBtn.disabled = input.value.trim().length === 0;
    renderScopePop();
    requestAnimationFrame(syncSize);
  }

  function prefill(text) {
    var input = $('q-input');
    if (!input) return;
    input.value = str(text);
    try { input.focus(); input.setSelectionRange(input.value.length, input.value.length); } catch (e) {}
    renderInput();
  }

  /* ---------------- primary window ---------------- */
  function clearChildren(el) { while (el && el.firstChild) el.removeChild(el.firstChild); }
  function chip(text, cls) {
    var s = document.createElement('span');
    s.className = 'chip' + (cls ? ' ' + cls : '');
    s.textContent = text;
    return s;
  }
  function checkSvg() {
    var ns = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '3');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    var p = document.createElementNS(ns, 'path');
    p.setAttribute('d', 'm5 12 5 5L20 7');
    svg.appendChild(p);
    return svg;
  }
  function stepKind(status) {
    var s = str(status).toLowerCase();
    if (['succeeded', 'success', 'ok', 'done', 'completed', 'verified'].indexOf(s) >= 0) return 'ok';
    if (['failed', 'error', 'denied', 'rejected', 'timeout'].indexOf(s) >= 0) return 'err';
    if (['pending', 'running', 'in_progress', 'queued'].indexOf(s) >= 0) return 'run';
    if (['awaiting_confirm', 'needs_approval', 'waiting'].indexOf(s) >= 0) return 'run';
    return 'idle';
  }
  function evidenceText(ev) {
    if (ev == null) return '';
    if (typeof ev === 'string') return ev.slice(0, 80);
    if (Array.isArray(ev)) return ev.length ? ev.length + ' items' : '';
    if (typeof ev !== 'object') return String(ev);
    var bits = [];
    Object.keys(ev).slice(0, 3).forEach(function (k) {
      var v = ev[k];
      if (v == null) return;
      bits.push(k + ': ' + (typeof v === 'object' ? (Array.isArray(v) ? v.length + ' items' : '{…}') : String(v).slice(0, 32)));
    });
    return bits.join(' · ');
  }
  function renderTaskPanel(task, run) {
    var panel = $('taskPanel');
    panel.classList.toggle('hidden', !panelOpen);
    if (!panelOpen) return;
    $('tpEyebrow').textContent = tf('currentRun');
    $('tpTitle').textContent = str(task.title) || tf('task');
    var meta = $('tpMeta');
    clearChildren(meta);
    meta.appendChild(chip(str((run && run.app) || snap.private_app) || tf('fullScreen')));
    var mode = str((run && run.mode) || snap.mode);
    if (mode) meta.appendChild(chip(modeLabel(mode), 'mode'));
    var phase = str(task.phase) || 'running';
    var ph = document.createElement('span');
    ph.className = 'phase running';
    var dot = document.createElement('span');
    dot.className = 'dot';
    ph.appendChild(dot);
    ph.appendChild(document.createTextNode(phaseLabel(phase)));
    meta.appendChild(ph);
    if (run && run.started_at) {
      var elapsed = Math.max(0, Math.floor(Date.now() / 1000 - num(run.started_at)));
      meta.appendChild(chip(Math.floor(elapsed / 60) + ':' + String(elapsed % 60).padStart(2, '0')));
    }
    var tl = $('tpTimeline');
    clearChildren(tl);
    var steps = run && Array.isArray(run.steps) ? run.steps : [];
    if (!steps.length) {
      var ph2 = document.createElement('div');
      ph2.className = 'tstep run';
      var m0 = document.createElement('span'); m0.className = 'mark'; m0.appendChild(document.createTextNode('●'));
      var tx0 = document.createElement('div'); tx0.className = 'txt'; tx0.textContent = tf('noSteps');
      ph2.appendChild(m0); ph2.appendChild(tx0); tl.appendChild(ph2);
    } else {
      steps.slice(-20).forEach(function (s) {
        var kind = stepKind(s.status);
        var row = document.createElement('div');
        row.className = 'tstep ' + kind;
        var mark = document.createElement('span');
        mark.className = 'mark';
        if (kind === 'ok') mark.appendChild(checkSvg());
        else mark.appendChild(document.createTextNode(kind === 'err' ? '✕' : '●'));
        var txt = document.createElement('div');
        txt.className = 'txt';
        var b = document.createElement('b');
        b.textContent = opLabel(s.operation);
        txt.appendChild(b);
        var detail = evidenceText(s.evidence);
        if (detail) txt.appendChild(document.createTextNode(' · ' + detail));
        var small = document.createElement('small');
        var st = tf('statuses.' + str(s.status).toLowerCase());
        small.textContent = st === 'statuses.' + str(s.status).toLowerCase() ? str(s.status) : st;
        txt.appendChild(small);
        row.appendChild(mark); row.appendChild(txt); tl.appendChild(row);
      });
    }
    var ev = $('tpEvidence');
    clearChildren(ev);
    var verified = task.verified_count, total = task.total;
    if (verified != null || total != null) {
      var e1 = document.createElement('span'); e1.className = 'chip';
      var strong = document.createElement('strong');
      strong.textContent = (verified != null ? verified : 0) + (total != null ? ' / ' + total : '');
      e1.appendChild(strong);
      e1.appendChild(document.createTextNode(total != null ? ' ' + tf('verified').split('{done} / {total} ')[1] : ' ' + tf('verifiedN').replace('{done} verified', '').replace('已验证 {done} 项', '')));
      if (total != null) e1.textContent = tf('verified', { done: verified != null ? verified : 0, total: total });
      else e1.textContent = tf('verifiedN', { done: verified != null ? verified : 0 });
      ev.appendChild(e1);
    }
    if (steps.length) {
      var e2 = document.createElement('span'); e2.className = 'chip';
      e2.textContent = tf('journal', { n: steps.length });
      ev.appendChild(e2);
    }
    if (ev.children.length) {
      var note = document.createElement('span'); note.className = 'chip'; note.textContent = tf('localChecks');
      ev.appendChild(note);
    }
    var paused = phase === 'paused';
    var tp = $('tpPause');
    tp.textContent = paused ? tf('resume') : tf('pause');
    tp.setAttribute('data-mode', paused ? 'resume' : 'pause');
    $('tpStop').textContent = tf('stop');
    $('tpClose').textContent = tf('close');
  }

  function renderResult(task, notice, run) {
    var card = $('resultCard');
    card.classList.remove('hidden');
    $('rcEyebrow').textContent = tf('completedEyebrow');
    var title = str((run && run.title) || (task && task.title)) || tf('task');
    $('rcTitle').textContent = title;
    $('rcPhase').textContent = tf('done');
    var summary = str(run && run.result_summary) || str(notice && notice.text) || tf('done');
    $('rcText').textContent = summary;
    $('rcDetails').textContent = tf('viewReceipt');
    $('rcAgain').textContent = tf('useAgain');
    $('rcClose').textContent = tf('close');
    card.dataset.title = title;
  }
  function renderError(notice, run) {
    var card = $('errorCard');
    card.classList.remove('hidden');
    var brain = str(snap.brain_error);
    var title = brain ? tf('engineNotReady') : tf('errorTask');
    $('ecEyebrow').textContent = tf('errorEyebrow');
    $('ecTitle').textContent = title;
    $('ecPhase').textContent = tf('failed');
    var detail = run && str(run.last_error);
    var text = brain || detail || str(notice && notice.text) || tf('errorTask');
    $('ecText').textContent = text;
    $('ecSettings').textContent = tf('openSettings');
    $('ecRetry').textContent = tf('retry');
    $('ecClose').textContent = tf('close');
  }

  /* ---------------- V3 running + listening / barge-in status ---------------- */
  function interruptedNow() {
    if (str(snap.speech).toLowerCase() === 'interrupting') return true;
    var evs = Array.isArray(snap.events) ? snap.events : [];
    for (var i = evs.length - 1; i >= 0; i--) {
      var e = evs[i];
      if (!e || typeof e !== 'object') continue;
      var kind = str(e.kind);
      if (kind.indexOf('speech.') !== 0) continue;
      var p = e.payload && typeof e.payload === 'object' ? e.payload : {};
      return p.interrupted === true || p.barge_in === true || p.bargeIn === true ||
        str(p.outcome).toLowerCase() === 'interrupted';
    }
    return false;
  }
  function setChip(id, text) {
    var el = $(id);
    if (!el) return;
    if (text) {
      el.textContent = text;
      el.classList.remove('hidden');
    } else {
      el.textContent = '';
      el.classList.add('hidden');
    }
  }
  function renderVoiceStatus(active, task, micListening, liveNow) {
    var interrupted = interruptedNow();
    var row = $('taskStatusRow');
    if (active) {
      var phase = str(task && task.phase) || 'running';
      var base = (phase === 'running' || phase === 'planning' || phase === 'updating')
        ? tf('runningShort') : phaseLabel(phase);
      var listening = micListening || liveNow;
      setChip('taskStatusChip', listening ? base + ' · ' + tf('listeningShort') : '');
      setChip('taskBargeChip', interrupted ? tf('bargeIn') : '');
      setChip('barStatusChip', '');
      setChip('barBargeChip', '');
      if (row) row.classList.toggle('hidden', !(listening || interrupted));
    } else {
      setChip('taskStatusChip', '');
      setChip('taskBargeChip', '');
      setChip('barStatusChip', '');
      setChip('barBargeChip', interrupted ? tf('bargeIn') : '');
      if (row) row.classList.add('hidden');
    }
  }

  function renderPrimary() {
    var root = $('pillRoot');
    root.classList.remove('hidden');
    $('iconBtn').classList.add('hidden');
    $('barPill').classList.add('hidden');
    $('taskPill').classList.add('hidden');
    $('taskPanel').classList.add('hidden');
    $('resultCard').classList.add('hidden');
    $('errorCard').classList.add('hidden');

    var task = currentTask();
    var active = taskActive(task);
    var notice = snap.notice && typeof snap.notice === 'object' ? snap.notice : null;
    var run = richRun(task ? task.id : null) || (snap.run && typeof snap.run === 'object' ? snap.run : null);
    var mic = str(snap.mic).toLowerCase();
    var micListening = mic === 'listening' || mic === 'starting';
    var liveNow = snap.live_enabled === true;
    var capture = snap.screen && snap.screen.state === 'streaming';

    if (!active) panelOpen = false;

    if (active) {
      $('taskPill').classList.remove('hidden');
      var phase = str(task.phase) || 'running';
      var paused = phase === 'paused';
      var pill = $('taskPill');
      pill.classList.toggle('paused', paused);
      pill.classList.toggle('waiting', phase === 'needs_approval' || snap.confirmation_pending === true);
      pill.classList.toggle('failed', phase === 'failed');
      $('taskTitle').textContent = str(task.title) || tf('task');
      var sub = phaseLabel(phase);
      if (phase === 'needs_approval' || snap.confirmation_pending === true) sub = tf('waiting');
      if (micListening) sub = tf('listeningShort') + ' · ' + sub;
      else if (liveNow) sub = tf('live') + ' · ' + sub;
      var prog = progressText(task);
      if (prog) sub += ' · ' + prog;
      $('taskSubText').textContent = sub;
      var orb = $('taskOrb');
      orb.classList.toggle('spin', !paused);
      var orbPath = $('taskOrbIcon').querySelector('path');
      if (orbPath) orbPath.setAttribute('d', paused ? 'M8 5v14M16 5v14' : 'M12 3a9 9 0 1 0 9 9');
      var caps = snap.capabilities && typeof snap.capabilities === 'object' ? snap.capabilities : {};
      var pauseBtn = $('taskPause');
      var canPause = paused ? caps.resume === true : caps.pause === true;
      pauseBtn.disabled = !canPause;
      pauseBtn.setAttribute('aria-label', paused ? tf('resume') : tf('pause'));
      pauseBtn.title = paused ? tf('resume') : tf('pause');
      var stopBtn = $('taskStop');
      stopBtn.disabled = caps.cancel !== true;
      stopBtn.setAttribute('aria-label', tf('stop'));
      stopBtn.title = tf('stop');
      renderTaskPanel(task, run);
    } else {
      if (notice && notice.kind === 'error') {
        $('barPill').classList.remove('hidden');
        renderError(notice, run);
      } else if (notice && notice.kind === 'result') {
        $('barPill').classList.remove('hidden');
        renderResult(task, notice, run);
      } else if (micListening || liveNow) {
        $('barPill').classList.remove('hidden');
      } else {
        var style = str(snap.entry_style) || 'bar';
        if (style === 'icon') $('iconBtn').classList.remove('hidden');
        else $('barPill').classList.remove('hidden');
      }
    }

    var bar = $('barPill');
    bar.classList.toggle('listening', !active && (micListening || liveNow));
    $('barText').textContent = !active && micListening ? tf('listening')
      : (!active && liveNow ? tf('liveListening') : tf('ask'));
    var cap = $('cap-screen');
    if (cap) cap.classList.toggle('hidden', !capture);
    var icon = $('iconBtn');
    icon.classList.toggle('busy', active || micListening);
    icon.setAttribute('aria-label', tf('ask'));
    bar.setAttribute('aria-label', tf('ask'));
    var dot = $('iconDot');
    if (dot) dot.style.background = liveNow ? 'var(--accent-2)' : '';

    renderVoiceStatus(active, task, micListening, liveNow);
    renderSubtitles();
    requestAnimationFrame(syncSize);
  }

  /* ---------------- window sizing ---------------- */
  function contentWidth() {
    if (INPUT_WINDOW) {
      return Math.min(536, Math.max(340, $('inputWrap') ? Math.ceil($('inputWrap').getBoundingClientRect().width) + 16 : 536));
    }
    var taskVisible = !$('taskPill').classList.contains('hidden');
    var cardVisible = !$('taskPanel').classList.contains('hidden') ||
      !$('resultCard').classList.contains('hidden') || !$('errorCard').classList.contains('hidden');
    var strip = $('subtitleStrip');
    var subtitleVisible = !!strip && !strip.classList.contains('hidden');
    var stack = $('popStack');
    if (stack) stack.classList.toggle('hidden', !cardVisible);
    if (cardVisible || taskVisible || subtitleVisible) return 396;
    if (!$('iconBtn').classList.contains('hidden')) return 60;
    return 252;
  }
  /* Visible rounded rectangles for the native window region. Native DWM
     acrylic/mica paints the whole window rectangle; clipping the HWND to the
     visible pill/card shapes keeps the transparent padding (and the gaps
     between cards) genuinely transparent instead of a fog slab. Coordinates
     are CSS px relative to the viewport, scaled to physical px in Rust. */
  function shapeOf(el) {
    var r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return null;
    var cs = null;
    try { cs = getComputedStyle(el); } catch (e) {}
    var rad = cs ? parseFloat(cs.borderTopLeftRadius) : 0;
    if (!isFinite(rad) || rad < 0) rad = 0;
    return {
      x: Math.round(r.left * 100) / 100,
      y: Math.round(r.top * 100) / 100,
      w: Math.round(r.width * 100) / 100,
      h: Math.round(r.height * 100) / 100,
      r: Math.round(rad * 100) / 100
    };
  }
  function isShown(el) {
    if (!el) return false;
    if (el.classList.contains('hidden')) return false;
    if (el.closest && el.closest('.hidden')) return false;
    var cs = null;
    try { cs = getComputedStyle(el); } catch (e) {}
    return !cs || (cs.display !== 'none' && cs.visibility !== 'hidden');
  }
  function collectShapes() {
    var out = [];
    var ids = INPUT_WINDOW
      ? ['scopePop', 'inputForm']
      : ['subtitleStrip', 'iconBtn', 'barPill', 'taskPill', 'taskPanel', 'resultCard', 'errorCard'];
    for (var i = 0; i < ids.length; i++) {
      var el = $(ids[i]);
      if (!isShown(el)) continue;
      var shape = shapeOf(el);
      if (shape) out.push(shape);
    }
    return out;
  }
  function syncSize() {
    if (!HOST) return;
    var root = INPUT_WINDOW ? $('view-quick') : $('pillRoot');
    if (!root) return;
    var w = contentWidth();
    root.style.width = w + 'px';
    var h = Math.ceil(root.offsetHeight || 0);
    if (w < 40 || h < 40) return;
    var scope = INPUT_WINDOW ? 'input' : 'primary';
    var regions = collectShapes();
    var key = w + 'x' + h + '|' + JSON.stringify(regions);
    if (lastSize[scope] === key) return;
    lastSize[scope] = key;
    send({ cmd: 'resize_pill', scope: scope, w: w, h: h, regions: regions });
  }

  function taskControl(kind) {
    var task = currentTask();
    if (!task || task.revision == null) return;
    var caps = snap.capabilities && typeof snap.capabilities === 'object' ? snap.capabilities : {};
    if (kind !== 'cancel' && caps[kind] !== true) return;
    if (kind === 'cancel' && caps.cancel !== true) return;
    send({ cmd: kind, task_id: str(task.id), revision: num(task.revision) });
  }

  function render() {
    applyTheme();
    translateChromeTexts();
    if (INPUT_WINDOW) renderInput();
    else renderPrimary();
  }

  /* ---------------- wiring ---------------- */
  var lastDragAt = 0;
  function wireDrag(el) {
    if (!el) return;
    var start = null, sent = false;
    el.addEventListener('pointerdown', function (ev) {
      if (ev.button !== 0) return;
      if (ev.target && ev.target.closest && ev.target.closest('#barMic, .round-btn')) return;
      start = { id: ev.pointerId, x: ev.clientX, y: ev.clientY };
      sent = false;
    });
    el.addEventListener('pointermove', function (ev) {
      if (!start || sent || ev.pointerId !== start.id) return;
      if (Math.abs(ev.clientX - start.x) + Math.abs(ev.clientY - start.y) >= 6) {
        sent = true;
        start = null;
        lastDragAt = Date.now();
        send({ cmd: 'drag' });
      }
    });
    ['pointerup', 'pointercancel', 'pointerleave'].forEach(function (name) {
      el.addEventListener(name, function () { start = null; });
    });
  }
  function wirePrimary() {
    if (INPUT_WINDOW) return;
    wireDrag($('iconBtn'));
    wireDrag($('barPill'));
    $('iconBtn').addEventListener('click', function () {
      if (Date.now() - lastDragAt < 500) return;
      send({ cmd: 'open_quick' });
    });
    $('barPill').addEventListener('click', function () {
      if (Date.now() - lastDragAt < 500) return;
      send({ cmd: 'open_quick' });
    });
    var barMic = $('barMic');
    if (barMic) {
      barMic.addEventListener('pointerdown', function (ev) {
        ev.preventDefault(); ev.stopPropagation();
        send({ cmd: 'ptt_start' });
      });
      ['pointerup', 'pointerleave', 'pointercancel'].forEach(function (name) {
        barMic.addEventListener(name, function (ev) { ev.stopPropagation(); send({ cmd: 'ptt_stop' }); });
      });
    }
    $('taskCopy').addEventListener('click', function () {
      panelOpen = !panelOpen;
      renderPrimary();
    });
    $('taskPause').addEventListener('click', function (ev) {
      ev.stopPropagation();
      var task = currentTask();
      if (!task) return;
      taskControl(str(task.phase).toLowerCase() === 'paused' ? 'resume' : 'pause');
    });
    $('taskStop').addEventListener('click', function (ev) { ev.stopPropagation(); taskControl('cancel'); });
    $('tpPause').addEventListener('click', function () {
      var task = currentTask();
      if (!task) return;
      taskControl(str(task.phase).toLowerCase() === 'paused' ? 'resume' : 'pause');
    });
    $('tpStop').addEventListener('click', function () { taskControl('cancel'); });
    $('tpClose').addEventListener('click', function () { panelOpen = false; renderPrimary(); });
    $('rcDetails').addEventListener('click', function () { send({ cmd: 'open_history' }); });
    $('rcAgain').addEventListener('click', function () {
      send({ cmd: 'prefill_input', text: str($('resultCard').dataset.title) });
    });
    $('rcClose').addEventListener('click', function () { send({ cmd: 'dismiss_notice' }); });
    $('ecSettings').addEventListener('click', function () { send({ cmd: 'open_settings' }); });
    $('ecRetry').addEventListener('click', function () {
      var t = str((snap.run && snap.run.title) || '');
      if (t) send({ cmd: 'prefill_input', text: t });
      else send({ cmd: 'open_quick' });
    });
    $('ecClose').addEventListener('click', function () { send({ cmd: 'dismiss_notice' }); });
    // Esc still closes the expanded task panel; Stop remains reachable in the
    // pill next to the captions. (Quick input handles its own Esc above.)
    document.addEventListener('keydown', function (ev) {
      if (ev.key !== 'Escape') return;
      if (panelOpen) {
        panelOpen = false;
        renderPrimary();
      }
    });
  }

  function wireInput() {
    if (!INPUT_WINDOW) return;
    var form = $('inputForm');
    var input = $('q-input');
    input.addEventListener('input', function () {
      $('q-send').disabled = input.value.trim().length === 0;
    });
    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      var text = input.value.trim();
      if (!text) return;
      input.value = '';
      $('q-send').disabled = true;
      send({ cmd: 'submit', text: text });
    });
    input.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') {
        ev.preventDefault();
        if (scopeOpen) closeScope();
        else send({ cmd: 'hide_quick' });
      }
    });
    $('scopeChip').addEventListener('click', function (ev) {
      ev.stopPropagation();
      if (scopeOpen) closeScope(); else openScope();
    });
    document.addEventListener('click', function (ev) {
      if (!scopeOpen) return;
      var pop = $('scopePop');
      if (pop && pop.contains(ev.target)) return;
      closeScope();
    });
    var mic = $('q-mic');
    mic.addEventListener('pointerdown', function (ev) {
      ev.preventDefault();
      listening = true;
      renderInput();
      send({ cmd: 'ptt_start' });
    });
    ['pointerup', 'pointerleave', 'pointercancel'].forEach(function (name) {
      mic.addEventListener(name, function () {
        if (!listening) return;
        listening = false;
        send({ cmd: 'ptt_stop' });
        renderInput();
      });
    });
    var live = $('q-live');
    live.addEventListener('click', function () {
      var next = live.getAttribute('aria-pressed') !== 'true';
      liveOnLocal = next;
      send({ cmd: 'live', on: next });
      renderInput();
    });
    $('q-send').disabled = true;
  }

  window.__floating = {
    state: function (s) {
      snap = s && typeof s === 'object' ? s : {};
      if (snap.live_enabled === true) liveOnLocal = true;
      if (snap.live_enabled === false && liveOnLocal && !HOST) liveOnLocal = false;
      render();
    },
    mode: function () {
      render();
    },
    quick_closed: function () {
      listening = false;
      scopeOpen = false;
      var input = $('q-input');
      if (input) {
        input.value = '';
        try { input.blur(); } catch (e) {}
      }
      var form = $('inputForm');
      if (form) form.classList.remove('listening');
    },
    prefill: function (text) {
      prefill(text);
    }
  };

  wirePrimary();
  wireInput();
  translateChromeTexts();

  if (!HOST) {
    var off = $('offline');
    if (off) { off.hidden = false; off.textContent = tf('offline'); }
    snap = { language: 'en', entry_style: 'bar', theme: 'light', ui_style: 'google-material', mic: 'off', screen: { state: 'off' }, capabilities: {} };
    render();
  } else {
    if (INPUT_WINDOW) renderInput();
    else renderPrimary();
    send({ cmd: 'floating_ready' });
  }
})();
