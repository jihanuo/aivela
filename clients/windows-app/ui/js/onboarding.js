/* ---------------- onboarding ---------------- */
function renderOnboarding() {
  if (!onbInit) {
    onbInit = true;
    onbProvider = S.settings.provider || 'deepseek';
    const p = S.providers.find((x) => x.id === onbProvider) || S.providers.find((x) => x.id === 'deepseek') || S.providers[0];
    $('onbModel').value = p.scripted ? 'demo' : (S.settings.model || p.default_model);
    $('onbProviders').innerHTML = S.providers.map((x) =>
      `<button class="chipbtn p-button p-button-default p-button-small" data-onb-provider="${esc(x.id)}">${esc(x.name)}</button>`).join('');
    updateOnbProviderUI();
  }
  for (const n of [1, 2, 3]) {
    $('onbStep' + n).classList.toggle('hidden', onbStep !== n);
    $('d' + n).classList.toggle('on', onbStep >= n);
  }
  $('onbStepText').textContent = t('onb.step', { n: onbStep });
  if (onbStep === 3) {
    const p = S.providers.find((x) => x.id === onbProvider) || {};
    let text;
    if (p.scripted) text = t('onb.usage.demo');
    else if (p.vendor === 'ollama') text = t('onb.usage.ollama');
    else {
      const sep = currentLanguage() === 'zh-CN' ? '' : ' ';
      const stt = (onbProvider === 'openai' || onbProvider === 'deepseek') ? sep + t('onb.usage.sttSuffix') : '';
      text = t('onb.usage.cloud', { name: p.name, stt });
    }
    $('onbDisclosure').textContent = text;
  }
}
function updateOnbProviderUI() {
  const p = S.providers.find((x) => x.id === onbProvider);
  if (!p) return;
  document.querySelectorAll('#onbProviders .chipbtn').forEach((c) => c.classList.toggle('active', c.dataset.onbProvider === onbProvider));
  $('onbKeyWrap').style.display = p.key_env ? '' : 'none';
  $('onbKeySaved').classList.toggle('hidden', !(p.key_env && p.key_saved));
  $('onbKey').placeholder = p.key_env ? (p.key_saved ? t('onb.keySaved') : (p.name ? t('onb.keyPaste', { name: p.name }) : t('onb.keyApi'))) : '';
  $('onbHint').textContent = p.key_hint || '';
}
