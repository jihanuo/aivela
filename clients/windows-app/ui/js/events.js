/* ---------------- events ---------------- */
document.addEventListener('click', (e) => {
  const t = e.target.closest('[data-act], [data-onb-provider]');
  if (!t) return;
  if (t.dataset.onbProvider) {
    onbProvider = t.dataset.onbProvider;
    const p = S.providers.find((x) => x.id === onbProvider);
    $('onbModel').value = p.scripted ? 'demo' : p.default_model;
    $('onbKey').value = '';
    $('onbErr').textContent = '';
    updateOnbProviderUI();
    return;
  }
  const act = t.dataset.act;
  if (act === 'quick') {
    $('cmdInput').value = t.dataset.text;
    sendCommand();
  } else if (act === 'mode') {
    const mode = t.dataset.mode;
    if (!S) return;
    if (mode === 'drive' && !S.settings.drive_consent) { openDriveModal('drive'); return; }
    if (mode === 'background' && !S.settings.private_app) { openDriveModal('background'); return; }
    sendIpc({ cmd: 'set_mode', mode });
  } else if (act === 'confirm') {
    sendIpc({ cmd: 'confirm_answer', id: t.dataset.id, approved: t.dataset.ok === '1' });
  } else if (act === 'consent-accept') {
    sendIpc({ cmd: 'consent_accept' });
  } else if (act === 'consent-decline') {
    sendIpc({ cmd: 'consent_decline' });
  } else if (act === 'drive-cancel') {
    closeDriveModal();
  } else if (act === 'drive-enable') {
    const what = modalDriveMode;
    closeDriveModal();
    if (what === 'drive') {
      sendIpc({ cmd: 'set_drive_consent', value: true });
      sendIpc({ cmd: 'set_mode', mode: 'drive' });
    } else if (what === 'background') {
      sendIpc({ cmd: 'list_apps' });
      $('appSelect').focus();
    }
  } else if (act === 'settings-clear-key') {
    sendIpc({ cmd: 'clear_key', env: t.dataset.env });
  } else if (act === 'open-quick') {
    sendIpc({ cmd: 'open_quick' });
  } else if (act === 'task-cancel') {
    sendTaskControl('cancel');
  } else if (act === 'task-pause') {
    sendTaskControl('pause');
  } else if (act === 'task-resume') {
    sendTaskControl('resume');
  } else if (act === 'task-revise') {
    openReviseModal();
  } else if (act === 'run-again') {
    const el = $('cmdInput');
    el.value = t.dataset.title || '';
    view = 'home';
    el.focus();
  } else if (act === 'run-dismiss') {
    const r = runView();
    if (r) dismissedRunKey = r.id + ':' + (r.phase || '') + ':' + (r.finished_at || r.updated_at || '');
    renderHome();
  } else if (act === 'open-history') {
    view = 'history';
    renderWorkspace();
  } else if (act === 'revise-cancel') {
    closeReviseModal();
  } else if (act === 'revise-send') {
    sendRevise();
  }
});

$('titlebar').addEventListener('mousedown', (e) => {
  if (e.button === 0 && !e.target.closest('button, input, select, a')) sendIpc({ cmd: 'drag' });
});
$('btnMin').addEventListener('click', () => sendIpc({ cmd: 'minimize' }));
$('btnClose').addEventListener('click', () => sendIpc({ cmd: 'hide' }));
$('themeBtn').addEventListener('click', toggleTheme);
$('navHome').addEventListener('click', () => { view = 'home'; renderWorkspace(); });
$('navHistory').addEventListener('click', () => { view = 'history'; renderWorkspace(); });
$('navSettings').addEventListener('click', () => { if (S && S.settings.onboarded) { openSettings(); } });

$('sendBtn').addEventListener('click', sendCommand);
$('cmdInput').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); sendCommand(); } });
function sendCommand() {
  if (!S || !S.settings.onboarded) return;
  const el = $('cmdInput');
  const text = el.value.trim();
  if (!text) return;
  el.value = '';
  view = 'home';
  sendIpc({ cmd: 'submit', text });
}

const micBtn = $('micBtn');
micBtn.addEventListener('pointerdown', (e) => { e.preventDefault(); sendIpc({ cmd: 'ptt_start' }); });
['pointerup', 'pointerleave', 'pointercancel', 'blur'].forEach((ev) => micBtn.addEventListener(ev, () => sendIpc({ cmd: 'ptt_stop' })));

$('stopBtn').addEventListener('click', () => sendIpc({ cmd: 'stop' }));
$('liveBtn').addEventListener('click', () => { if (S) sendIpc({ cmd: 'live', on: !S.live.on }); });
$('refreshApps').addEventListener('click', () => sendIpc({ cmd: 'list_apps' }));
$('appSelect').addEventListener('change', () => {
  const val = $('appSelect').value;
  // Full screen is only offered for modes that do not need a single-app scope.
  if (!val && S && S.settings.mode === 'background') {
    $('appSelect').value = S.settings.private_app || '';
    openDriveModal('background');
    return;
  }
  sendIpc({ cmd: 'set_private', app: val });
});
$('appSelect').addEventListener('focus', () => { if (S && !S.apps_loaded) sendIpc({ cmd: 'list_apps' }); });

$('onbNext1').addEventListener('click', () => { onbStep = 2; renderOnboarding(); });
$('onbBack2').addEventListener('click', () => { onbStep = 1; renderOnboarding(); });
$('onbNext2').addEventListener('click', () => {
  const p = S.providers.find((x) => x.id === onbProvider);
  const key = $('onbKey').value.trim();
  if (p.key_env && !p.key_saved && !key) { $('onbErr').textContent = 'Enter an API key, or pick Demo to try offline.'; return; }
  const model = $('onbModel').value.trim();
  if (!model) { $('onbErr').textContent = 'Enter a model name.'; return; }
  $('onbErr').textContent = '';
  onbStep = 3;
  renderOnboarding();
});
$('onbBack3').addEventListener('click', () => { onbStep = 2; renderOnboarding(); });
$('onbFinish').addEventListener('click', () => {
  if (!$('onbAgree').checked) { $('onbErr3').textContent = 'Please confirm that you agree before starting.'; return; }
  sendIpc({
    cmd: 'save_settings',
    provider: onbProvider,
    model: $('onbModel').value,
    api_key: $('onbKey').value,
    stt: onbProvider === 'openai' ? 'openai' : (onbProvider === 'deepseek' ? 'deepseek' : 'off'),
    finish_onboarding: true,
  });
});

sendIpc({ cmd: 'ready' });
