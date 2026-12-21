'use strict';
window.onerror = function (m, src, line, col) {
  try { window.ipc.postMessage(JSON.stringify({ cmd: 'jserror', message: String(m) + ' @' + src + ':' + line + ':' + col })); } catch (e) {}
};
const $ = (id) => document.getElementById(id);
let S = null;
let view = 'home';
let settingsMounted = false;
let lastAppsSig = '';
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
function modeStop(mode) { return t('mode.' + (mode || 'dry-run') + '.stop'); }
function stateLabel(state) { const k = 'state.' + state; const v = t(k); return v === k ? state : v; }
function phaseLabel(phase) { const k = 'phase.' + phase; const v = t(k); return v === k ? phase : v; }
function surfaceLabel(surface) { const k = 'surface.' + surface; const v = t(k); return v === k ? surface : v; }

/* ---------------- theme ----------------
   `S.settings.theme` is the source of truth: "system" | "light" | "dark".
   System follows the Windows/browser `prefers-color-scheme`. The toggle and
   the Settings select write the real setting through save_settings; the
   localStorage entry is only a cache so the first paint is not light-flash. */
const THEME_MODES = ['system', 'light', 'dark'];
let themeMode = 'system';
function applyTheme() {
  const dark = themeMode === 'dark' || (themeMode === 'system' && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
  const next = dark ? 'dark' : 'light';
  if (document.body.dataset.theme !== next) document.body.dataset.theme = next;
  document.body.dataset.themeMode = themeMode;
  try { if (localStorage.getItem('ff-theme') !== themeMode) localStorage.setItem('ff-theme', themeMode); } catch (e) {}
}
function setThemeMode(mode) { themeMode = THEME_MODES.includes(mode) ? mode : 'system'; applyTheme(); }
function saveTheme(mode) {
  setThemeMode(mode);
  sendIpc({ cmd: 'save_settings', theme: themeMode });
}
function toggleTheme() {
  // Toggle the visible result; a later explicit pick replaces "system".
  saveTheme(document.body.dataset.theme === 'dark' ? 'light' : 'dark');
}
(function initTheme() {
  let t = 'system';
  try { t = localStorage.getItem('ff-theme') || 'system'; } catch (e) {}
  themeMode = THEME_MODES.includes(t) ? t : 'system';
  applyTheme();
  if (window.matchMedia) {
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const onScheme = () => { if (themeMode === 'system') applyTheme(); };
    if (mq.addEventListener) mq.addEventListener('change', onScheme);
    else if (mq.addListener) mq.addListener(onScheme);
  }
})();

/* ---------------- desktop assistant mode (V1.2) ----------------
   Tolerant of an older backend: every key falls back to the documented
   default from the integration contract (§8). */
function desktopSettings() {
  const s = (S && S.settings) || {};
  return {
    idle_visibility: s.idle_visibility === 'icon' ? 'icon' : 'hidden',
    start_in_background: s.start_in_background !== false,
    show_screen_feedback: s.show_screen_feedback !== false,
    auto_hide_result: s.auto_hide_result !== false,
    theme: THEME_MODES.includes(s.theme) ? s.theme : 'system',
    reduced_motion: s.reduced_motion === true,
  };
}
function desktopView() {
  // Preferred: S.desktop. Fallback tolerated: the lead may put the same keys
  // inside S.session instead. If neither exists, present is false and every
  // consumer keeps its pre-V1.2 behaviour.
  const d = (S && (S.desktop || ((S.session && (S.session.mic || S.session.speech || S.session.task_phase || S.session.capabilities)) ? S.session : null))) || null;
  return {
    present: !!d,
    surface: d && typeof d.surface === 'string' ? d.surface : null,
    mic: d && typeof d.mic === 'string' ? d.mic : null,
    speech: d && typeof d.speech === 'string' ? d.speech : null,
    task_phase: d && typeof d.task_phase === 'string' ? d.task_phase : null,
    capabilities: d && d.capabilities && typeof d.capabilities === 'object' ? d.capabilities : null,
  };
}
function capOf(name) {
  const d = desktopView();
  if (!d.capabilities) return false;
  return d.capabilities[name] === true;
}
const CAP_TOOLTIP = 'Not available with the current planner';
const ACTIVE_PHASES = ['planning', 'running', 'waiting', 'needs_approval', 'revising', 'pausing', 'paused', 'recovering', 'cancelling', 'updating'];
const TERMINAL_PHASES = ['completed', 'done', 'failed', 'unknown', 'cancelled', 'stopped'];
function fmtClock(ts) {
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return '0:00';
  const ms = n > 1e12 ? n : n * 1000;
  const s = Math.max(0, Math.floor(ms / 1000));
  return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
}
function disabledControl(attr, label, tooltip) {
  // A disabled button swallows mouse events, so the tooltip lives on a wrapper.
  return `<span class="tip-wrap" title="${esc(tooltip || t('cap.unavailable'))}"><button ${attr} class="pill-btn" disabled>${esc(label)}</button></span>`;
}

function headerStatus() {
  if (!S) return { text: t('status.starting'), cls: 'amber' };
  if (S.brain.state === 'starting') return { text: t('status.startingBrain'), cls: 'amber' };
  if (S.brain.state === 'error') return { text: t('status.brainError'), cls: 'red' };
  // Desktop state (V1.2) when the snapshot carries it; only known words.
  const d = desktopView();
  if (d.mic === 'error') return { text: S.ptt.error || t('status.micError'), cls: 'red' };
  if (d.speech === 'playing') return { text: t('status.speaking'), cls: 'green' };
  if (d.mic === 'listening' || d.mic === 'starting') return { text: d.mic === 'starting' ? t('status.micStarting') : t('status.listening'), cls: 'orange' };
  if (d.task_phase && ACTIVE_PHASES.includes(d.task_phase)) return { text: t('status.task', { phase: phaseLabel(d.task_phase) }), cls: 'orange' };
  if (d.task_phase === 'failed') return { text: t('status.taskFailed'), cls: 'red' };
  if (S.ptt.recording) return { text: t('status.listening'), cls: 'orange' };
  if (S.live.on) return { text: t('status.live'), cls: 'green' };
  if (S.session.phase === 'busy') return { text: t('status.working'), cls: 'orange' };
  if (S.session.phase === 'error') return { text: S.session.detail || 'Error', cls: 'red' };
  return { text: t('status.ready'), cls: 'green' };
}

function render() {
  if (!S) return;
  // Adopt the persisted UI language; "system" follows the OS locale.
  if (S.settings && typeof S.settings.language === 'string') {
    const want = normalizeLanguage(S.settings.language);
    if (want !== uiLanguageSetting || (want === 'system' && (detectSystemLanguage() !== uiLanguage))) {
      setLanguageSetting(want);
    }
  }
  // Adopt the persisted theme only when the backend actually sends the key;
  // an older snapshot without `theme` must not override a local toggle.
  // "system" is re-evaluated on every render so an OS theme switch is picked
  // up even if the WebView never delivers the media-change event.
  const ds = desktopSettings();
  if (S.settings && typeof S.settings.theme === 'string') {
    if (ds.theme !== themeMode) setThemeMode(ds.theme);
    else if (themeMode === 'system') applyTheme();
  } else { applyTheme(); }
  document.body.dataset.reducedMotion = ds.reduced_motion ? 'true' : 'false';
  const st = headerStatus();
  $('dot').className = 'dot ' + st.cls;
  $('statusText').textContent = st.text;
  $('logo').src = S.icon || '';
  $('hotkeyChip').textContent = S.hotkey || 'Ctrl+Alt+Space';

  const onboard = !S.settings.onboarded;
  document.body.classList.toggle('onboarding-mode', onboard);
  $('onboarding').classList.toggle('hidden', !onboard);
  $('workspace').classList.toggle('hidden', onboard);
  renderConsent();
  if (onboard) { renderOnboarding(); return; }
  renderWorkspace();
}
