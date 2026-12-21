/* ---------------- events ---------------- */
document.addEventListener('click', (e) => {
  const scene = e.target.closest('[data-scene]');
  if (scene) {
    document.querySelectorAll('#onbScenarios .scenario').forEach((x) => x.classList.toggle('on', x === scene));
    return;
  }
  const prov = e.target.closest('[data-onb-provider]');
  if (prov) {
    onbProvider = prov.dataset.onbProvider;
    const p = S.providers.find((x) => x.id === onbProvider);
    if (p) {
      $('onbModel').value = p.scripted ? 'demo' : p.default_model;
      $('onbKey').value = '';
      $('onbErr').textContent = '';
      updateOnbProviderUI();
    }
    return;
  }
  const tEl = e.target.closest('[data-act]');
  if (!tEl) return;
  const act = tEl.dataset.act;
  if (act === 'settings-clear-key') {
    sendIpc({ cmd: 'clear_key', env: tEl.dataset.env });
    setTimeout(() => { if (settingsMounted) renderActivePane(); }, 250);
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
      setTimeout(() => { if (settingsMounted) renderActivePane(); }, 300);
    } else if (what === 'background') {
      sendIpc({ cmd: 'list_apps' });
      if ($('appSelect')) $('appSelect').focus();
    }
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

/* ---------------- onboarding ---------------- */
$('onbNext1').addEventListener('click', () => { onbStep = 2; renderOnboarding(); });
$('onbBack2').addEventListener('click', () => { onbStep = 1; renderOnboarding(); });
$('onbNext2').addEventListener('click', () => {
  const p = S.providers.find((x) => x.id === onbProvider);
  const key = $('onbKey').value.trim();
  if (p && p.key_env && !p.key_saved && !key) { $('onbErr').textContent = t('onb.errKey'); return; }
  const model = $('onbModel').value.trim();
  if (!model) { $('onbErr').textContent = t('onb.errModel'); return; }
  $('onbErr').textContent = '';
  onbStep = 3;
  renderOnboarding();
});
$('onbBack3').addEventListener('click', () => { onbStep = 2; renderOnboarding(); });
$('onbFinish').addEventListener('click', () => {
  if (!$('onbAgree').checked) { $('onbErr3').textContent = t('onb.errAgree'); return; }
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
