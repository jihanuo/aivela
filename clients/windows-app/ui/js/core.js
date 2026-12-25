'use strict';
window.onerror = function (m, src, line, col) {
  try { window.ipc.postMessage(JSON.stringify({ cmd: 'jserror', message: String(m) + ' @' + src + ':' + line + ':' + col })); } catch (e) {}
};
const $ = (id) => document.getElementById(id);
let S = null;
let settingsMounted = false;
let lastManagerTab = '';
let onbInit = false;
let onbStep = 1;
let onbProvider = 'deepseek';
let modalDriveMode = null;

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function sendIpc(o) { window.ipc.postMessage(JSON.stringify(o)); }

window.__ff = { state(s) { S = s; render(); } };

function modeLabel(mode) { return t('mode.' + (mode || 'dry-run')); }
function modeDesc(mode) { return t('mode.' + (mode || 'dry-run') + '.desc'); }
function phaseLabel(phase) { const k = 'phase.' + phase; const v = t(k); return v === k ? phase : v; }
function stateLabel(state) { const k = 'state.' + state; const v = t(k); return v === k ? state : v; }

function desktopTask() {
  const d = (S && (S.desktop || ((S.session && S.session.task) ? S.session : null))) || null;
  const task = d && d.task;
  if (!task || typeof task !== 'object') return null;
  const id = task.id == null ? '' : String(task.id);
  if (!id) return null;
  const rev = Number.isFinite(Number(task.revision)) ? Number(task.revision) : null;
  return { id, revision: rev, phase: typeof task.phase === 'string' ? task.phase : null };
}

/* ---------------- theme ----------------
   `S.settings.theme` is the source of truth: "system" | "light" | "dark". */
const THEME_MODES = ['system', 'light', 'dark'];
let themeMode = 'system';
function applyTheme() {
  const dark = themeMode === 'dark' || (themeMode === 'system' && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
  const next = dark ? 'dark' : 'light';
  if (document.body.dataset.theme !== next) document.body.dataset.theme = next;
  document.body.dataset.themeMode = themeMode;
  // Puppertino appearance scope (Apple Glass): drive the library's own dark tokens.
  document.body.classList.toggle('p-dark-mode', next === 'dark');
  document.body.classList.toggle('p-light-mode', next !== 'dark');
  document.body.setAttribute('data-p-theme', next === 'dark' ? 'darkmode' : 'lightmode');
  try { if (localStorage.getItem('ff-theme') !== themeMode) localStorage.setItem('ff-theme', themeMode); } catch (e) {}
}
function setThemeMode(mode) { themeMode = THEME_MODES.includes(mode) ? mode : 'system'; applyTheme(); }
function saveTheme(mode) {
  setThemeMode(mode);
  sendIpc({ cmd: 'save_settings', theme: themeMode });
}
(function initTheme() {
  let saved = 'system';
  try { saved = localStorage.getItem('ff-theme') || 'system'; } catch (e) {}
  themeMode = THEME_MODES.includes(saved) ? saved : 'system';
  applyTheme();
  if (window.matchMedia) {
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const onScheme = () => { if (themeMode === 'system') applyTheme(); };
    if (mq.addEventListener) mq.addEventListener('change', onScheme);
    else if (mq.addListener) mq.addListener(onScheme);
  }
})();

/* ---------------- interface style ----------------
   `S.settings.ui_style` is the source of truth: "google-material" (default,
   strict Material 3) or "apple-glass" (opt-in). The same root attribute drives
   theme.css/material.css and is read by the floating/confirmation windows
   through their own snapshots. */
const UI_STYLES = ['google-material', 'apple-glass'];
let uiStyle = 'google-material';
function normalizeUiStyle(raw) {
  return raw === 'apple-glass' ? 'apple-glass' : 'google-material';
}
function applyUiStyle(style) {
  uiStyle = normalizeUiStyle(style);
  document.documentElement.setAttribute('data-ui-style', uiStyle);
  try { if (localStorage.getItem('ff-ui-style') !== uiStyle) localStorage.setItem('ff-ui-style', uiStyle); } catch (e) {}
}
function setUiStyle(style) { applyUiStyle(style); }
(function initUiStyle() {
  let saved = 'google-material';
  try { saved = localStorage.getItem('ff-ui-style') || 'google-material'; } catch (e) {}
  applyUiStyle(normalizeUiStyle(saved));
})();

function desktopSettings() {
  const s = (S && S.settings) || {};
  return {
    idle_visibility: (s.idle_visibility === 'icon' || s.idle_visibility === 'tray') ? s.idle_visibility : 'bar',
    start_in_background: s.start_in_background !== false,
    show_screen_feedback: s.show_screen_feedback !== false,
    auto_hide_result: s.auto_hide_result !== false,
    theme: THEME_MODES.includes(s.theme) ? s.theme : 'system',
    reduced_motion: s.reduced_motion === true,
    material: (s.material === 'acrylic' || s.material === 'mica' || s.material === 'tint' || s.material === 'solid') ? s.material : 'auto',
    feedback_mode: (s.feedback_mode === 'quiet' || s.feedback_mode === 'guided') ? s.feedback_mode : 'collaborative',
    auto_quiet_fullscreen: s.auto_quiet_fullscreen !== false,
    ui_style: UI_STYLES.includes(s.ui_style) ? s.ui_style : 'google-material',
  };
}

function headerStatus() {
  if (!S) return { text: t('status.starting'), cls: 'amber' };
  if (S.brain.state === 'starting') return { text: t('status.startingBrain'), cls: 'amber' };
  if (S.brain.state === 'error') return { text: t('status.brainError'), cls: 'red' };
  if (S.live && S.live.error) return { text: t('status.brainError'), cls: 'red' };
  if (S.session.phase === 'busy') return { text: t('status.working'), cls: 'orange' };
  if (S.session.phase === 'error') return { text: S.session.detail || t('status.brainError'), cls: 'red' };
  return { text: t('status.ready'), cls: 'green' };
}

function render() {
  if (!S) return;
  if (S.settings && typeof S.settings.language === 'string') {
    const want = normalizeLanguage(S.settings.language);
    if (want !== uiLanguageSetting || (want === 'system' && (detectSystemLanguage() !== uiLanguage))) {
      setLanguageSetting(want);
    }
  }
  const ds = desktopSettings();
  if (S.settings && typeof S.settings.theme === 'string') {
    if (ds.theme !== themeMode) setThemeMode(ds.theme);
    else if (themeMode === 'system') applyTheme();
  } else { applyTheme(); }
  if (S.settings && typeof S.settings.ui_style === 'string') {
    if (normalizeUiStyle(S.settings.ui_style) !== uiStyle) applyUiStyle(S.settings.ui_style);
    else applyUiStyle(uiStyle);
  } else { applyUiStyle(uiStyle); }
  document.body.dataset.reducedMotion = ds.reduced_motion ? 'true' : 'false';
  const st = headerStatus();
  const dot = $('dot');
  if (dot) dot.className = 'dot ' + st.cls;
  const stText = $('statusText');
  if (stText) stText.textContent = st.text;
  const hs = $('hotkeyChip');
  if (hs) hs.textContent = S.hotkey || 'Alt+Shift+Space';

  const onboard = !S.settings.onboarded;
  document.body.classList.toggle('onboarding-mode', onboard);
  $('onboarding').classList.toggle('hidden', !onboard);
  $('workspace').classList.toggle('hidden', onboard);
  renderConsent();
  if (onboard) { renderOnboarding(); return; }
  renderWorkspace();
}

let toastTimer = null;
function toast(text) {
  const el = $('managerToast');
  if (!el) return;
  el.textContent = text;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 1600);
}

function renderWorkspace() {
  applyI18nDom();
  const wantTab = S && typeof S.manager_tab === 'string' && S.manager_tab === 'history' ? 'history' : 'settings';
  if (wantTab !== lastManagerTab) {
    lastManagerTab = wantTab;
    if (typeof switchManagerTab === 'function') switchManagerTab(wantTab === 'history' ? 'history' : 'general');
  }
  if (typeof renderManager === 'function') renderManager();
  renderLiveDock();
}

/* ---------------- V3 live captions + unified event activity ----------------
   A compact Manager/Run-view dock rendered above the active pane. Both
   sections read only additive snapshot fields: `transcripts` (brain Live
   captions) and the bridge's sanitized `events` tail. Every value is inserted
   with esc(); only an allowlist of payload fields is ever displayed so a
   secret that somehow reached the snapshot still never renders. */
function liveRoleInfo(role) {
  const r = String(role == null ? '' : role).toLowerCase();
  if (r.indexOf('user') >= 0 || r.indexOf('you') >= 0 || r === 'me') {
    return { cls: 'user', label: t('live.roleYou') };
  }
  if (r.indexOf('assist') >= 0 || r.indexOf('agent') >= 0 || r.indexOf('aivie') >= 0 || r.indexOf('model') >= 0) {
    return { cls: 'assistant', label: t('live.roleAssistant') };
  }
  return { cls: 'other', label: t('live.roleOther') };
}

function liveSafeText(v, max) {
  let s = String(v == null ? '' : v).replace(/[\u0000-\u001f\u007f]/g, ' ').trim();
  if (!s) return '';
  if (/(^|[\s:="'(])sk-[A-Za-z0-9]/i.test(s) || /\bbearer\s/i.test(s) ||
      /\bapi[_-]?key\s*[:=]/i.test(s) || /\btoken\s*[:=]/i.test(s) ||
      /\bsecret\s*[:=]/i.test(s) || /\bpassword\s*[:=]/i.test(s) ||
      /[A-Za-z]:[\\/]/.test(s) || s.indexOf('\\') >= 0 || s.indexOf('/home/') >= 0 || s.indexOf('/Users/') >= 0) {
    return '[redacted]';
  }
  return s.slice(0, max);
}

function liveEventPayload(ev) {
  return ev && ev.payload && typeof ev.payload === 'object' ? ev.payload : {};
}

function liveEventStatus(ev) {
  const p = liveEventPayload(ev);
  for (const k of ['outcome', 'status', 'phase', 'result', 'reason']) {
    if (!Object.prototype.hasOwnProperty.call(p, k)) continue;
    const v = p[k];
    if (typeof v === 'string' || typeof v === 'number') {
      const s = liveSafeText(v, 32);
      if (s) return s;
    }
  }
  return '';
}

function liveEventDetail(ev) {
  const p = liveEventPayload(ev);
  for (const k of ['label', 'action', 'text']) {
    if (!Object.prototype.hasOwnProperty.call(p, k)) continue;
    const v = p[k];
    if (typeof v === 'string') {
      const s = liveSafeText(v, 80);
      if (s) return s;
    }
  }
  return '';
}

function liveEventTask(ev) {
  const id = liveSafeText(ev && ev.task_id != null ? ev.task_id : '', 24);
  return id ? t('live.task', { id }) : '';
}

function liveEventAttempt(ev) {
  const raw = ev && ev.attempt_id != null ? String(ev.attempt_id) : '';
  if (!raw) return '';
  const suffix = raw.length > 6 ? raw.slice(-6) : raw;
  return t('live.attempt', { id: suffix });
}

function liveTaskActive() {
  const active = ['planning', 'running', 'waiting', 'needs_approval', 'revising', 'pausing', 'paused',
    'recovering', 'cancelling', 'updating', 'active', 'queued'];
  const run = S && S.run && typeof S.run === 'object' ? S.run : null;
  if (run && active.includes(String(run.phase || '').toLowerCase())) return true;
  const deskTask = S && S.desktop && S.desktop.task && typeof S.desktop.task === 'object' ? S.desktop.task : null;
  if (deskTask && active.includes(String(deskTask.phase || '').toLowerCase())) return true;
  const phase = S && S.session && typeof S.session.phase === 'string' ? S.session.phase : '';
  return phase === 'busy';
}

function renderLiveDock() {
  const dock = $('liveDock');
  if (!dock || !S) return;
  const onboard = !S.settings || !S.settings.onboarded;
  const transcripts = Array.isArray(S.transcripts)
    ? S.transcripts.filter((x) => x && typeof x === 'object' && String(x.text || '').trim())
    : [];
  const events = Array.isArray(S.events) ? S.events.filter((x) => x && typeof x === 'object') : [];
  if (onboard || (!transcripts.length && !events.length && !liveTaskActive())) {
    dock.classList.add('hidden');
    return;
  }
  dock.classList.remove('hidden');
  dock.setAttribute('aria-label', t('live.dock'));

  const tBlock = $('liveTranscript');
  const tList = $('liveTranscriptList');
  const tMeta = $('liveTranscriptMeta');
  if (tBlock && tList) {
    tBlock.classList.toggle('hidden', !transcripts.length);
    if (transcripts.length) {
      const rows = transcripts.slice(-6).map((it) => {
        const info = liveRoleInfo(it.role);
        const final = it.is_final === true;
        const cls = 'live-line ' + info.cls + (final ? ' final' : ' partial');
        return `<div class="${cls}" data-role="${esc(info.cls)}" data-final="${final ? 'true' : 'false'}">` +
          `<span class="live-role">${esc(info.label)}</span>` +
          `<span class="live-text">${esc(liveSafeText(it.text, 400))}</span></div>`;
      }).join('');
      tList.innerHTML = rows;
      if (tMeta) tMeta.textContent = String(transcripts.length);
    }
  }

  const aBlock = $('liveActivity');
  const aList = $('liveActivityList');
  const aMeta = $('liveActivityMeta');
  if (aList) {
    aBlock.classList.remove('hidden');
    const resyncs = Number.isFinite(Number(S.events_resync_count)) ? Number(S.events_resync_count) : 0;
    if (aMeta) {
      aMeta.textContent = events.length
        ? t('live.eventsCount', { n: events.length }) + (resyncs > 0 ? ' · ' + t('live.resyncCount', { n: resyncs }) : '')
        : '';
    }
    if (!events.length) {
      aList.innerHTML = `<div class="live-empty">${esc(t('live.activityEmpty'))}</div>`;
    } else {
      const rows = events.slice(-24).reverse().map((ev) => {
        const kind = liveSafeText(ev.kind, 80) || 'event';
        const status = liveEventStatus(ev);
        const attempt = liveEventAttempt(ev);
        const task = liveEventTask(ev);
        const detail = liveEventDetail(ev);
        return `<div class="live-event" data-kind="${esc(kind)}">` +
          `<span class="live-ev-kind">${esc(kind)}</span>` +
          (status ? `<span class="live-ev-status">${esc(status)}</span>` : '') +
          (attempt ? `<span class="live-ev-attempt">${esc(attempt)}</span>` : '') +
          (task ? `<span class="live-ev-task">${esc(task)}</span>` : '') +
          (detail ? `<span class="live-ev-detail">${esc(detail)}</span>` : '') +
          `</div>`;
      }).join('');
      aList.innerHTML = rows;
    }
  }
}
