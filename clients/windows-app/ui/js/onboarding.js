/* ---------------- onboarding ---------------- */
function renderOnboarding() {
  if (!onbInit) {
    onbInit = true;
    onbProvider = S.settings.provider || 'deepseek';
    const p = S.providers.find((x) => x.id === onbProvider) || S.providers.find((x) => x.id === 'deepseek') || S.providers[0];
    $('onbModel').value = p.scripted ? 'demo' : (S.settings.model || p.default_model);
    $('onbProviders').innerHTML = S.providers.map((x) =>
      `<button class="chipbtn" data-onb-provider="${esc(x.id)}">${esc(x.name)}</button>`).join('');
    updateOnbProviderUI();
  }
  for (const n of [1, 2, 3]) {
    $('onbStep' + n).classList.toggle('hidden', onbStep !== n);
    $('d' + n).classList.toggle('on', onbStep >= n);
  }
  $('onbStepText').textContent = `Step ${onbStep} of 3`;
  if (onbStep === 3) {
    const p = S.providers.find((x) => x.id === onbProvider) || {};
    let text;
    if (p.scripted) text = 'The Demo model is scripted and offline: nothing leaves your computer.';
    else if (p.vendor === 'ollama') text = 'Local (Ollama) runs on this PC: your screen, text and voice stay on this computer.';
    else {
      const stt = (onbProvider === 'openai' || onbProvider === 'deepseek') ? ' and speech-to-text audio' : '';
      text = `Aivela sends your screen, the text you type and the text of the app you use to ${p.name}${stt} while it runs.`;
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
  $('onbKey').placeholder = p.key_env ? (p.key_saved ? 'Saved — leave blank to keep' : (p.name ? 'Paste your ' + p.name + ' API key' : 'API key')) : '';
  $('onbHint').textContent = p.key_hint || '';
}
