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

function desktopSettings() {
  const s = (S && S.settings) || {};
  return {
    idle_visibility: (s.idle_visibility === 'icon' || s.idle_visibility === 'tray') ? s.idle_visibility : 'bar',
    start_in_background: s.start_in_background !== false,
    show_screen_feedback: s.show_screen_feedback !== false,
    auto_hide_result: s.auto_hide_result !== false,
    theme: THEME_MODES.includes(s.theme) ? s.theme : 'system',
    reduced_motion: s.reduced_motion === true,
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
}
