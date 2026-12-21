/* ---------------- settings view ---------------- */
function renderSettingsMeta() {
  if (!settingsMounted) openSettings();
}
function openSettings() {
  if (!S) return;
  view = 'settings';
  settingsMounted = true;
  $('navHome').classList.remove('active');
  $('navHistory').classList.remove('active');
  $('navSettings').classList.add('active');
  $('viewHome').classList.add('hidden');
  $('viewHistory').classList.add('hidden');
  $('viewSettings').classList.remove('hidden');

  const s = S.settings;
  const ds = desktopSettings();
  let idleChoice = ds.idle_visibility;
  const provOpts = S.providers.map((p) => `<option value="${esc(p.id)}"${p.id === s.provider ? ' selected' : ''}>${esc(p.name)}</option>`).join('');
  const curStt = sttKey(s.stt);
  const sttOpts = Object.entries(sttLabels()).map(([k, v]) => `<option value="${k}"${k === curStt ? ' selected' : ''}>${esc(v)}</option>`).join('');
  const speechLangs = ['', 'en', 'zh', 'ja', 'ko', 'es', 'fr', 'de', 'ru', 'pt'];
  const langSel = speechLangs
    .map((k) => `<option value="${k}"${k === (s.stt_language || '') ? ' selected' : ''}>${esc(k === '' ? t('lang.auto') : t('lang.' + k))}</option>`).join('');
  const uiLang = currentLanguageSetting();
  const liveProvider = normalizeLiveProvider(s.live_provider);
  const liveOpts = LIVE_PROVIDER_VALUES
    .map((v) => `<option value="${esc(v)}"${v === liveProvider ? ' selected' : ''}>${esc(t('live.' + v))}</option>`).join('');
  const uiLangOpts = [['system', 'set.languageSystem'], ['en', 'set.languageEn'], ['zh-CN', 'set.languageZh']]
    .map(([k, tk]) => `<option value="${k}"${k === uiLang ? ' selected' : ''}>${esc(t(tk))}</option>`).join('');
  const provider = S.providers.find((p) => p.id === s.provider) || {};
  const keyPlaceholder = provider.key_saved ? t('set.keySavedHint')
    : (provider.name ? t('set.keyPaste', { name: provider.name }) : t('set.keyEnter'));
  const html = `<div class="set-card">
    <div class="set-nav">
      <button class="set-tab active" data-stab="model"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2 2 7l10 5 10-5-10-5Z"/><path d="m2 17 10 5 10-5M2 12l10 5 10-5"/></svg>${esc(t('set.tab.model'))}</button>
      <button class="set-tab" data-stab="voice"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2M12 19v3"/></svg>${esc(t('set.tab.voice'))}</button>
      <button class="set-tab" data-stab="behavior"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.2a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.2a1.7 1.7 0 0 0 1.5-1 1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3h.1a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.2a1.7 1.7 0 0 0 1 1.5h.1a1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9v.1a1.7 1.7 0 0 0 1.5 1h.2a2 2 0 1 1 0 4h-.2a1.7 1.7 0 0 0-1.5 1Z"/></svg>${esc(t('set.tab.behavior'))}</button>
      <button class="set-tab" data-stab="desktop"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="14" rx="2"/><path d="M8 20h8M12 18v2"/><path d="M7 11h2l1.5-3 2 6 1.5-3h3"/></svg>${esc(t('set.tab.desktop'))}</button>
    </div>
    <div class="set-body">
      <div class="set-content">
        <div class="pane active" data-pane="model">
          <h4>${esc(t('set.model.title'))}</h4>
          <p class="sub">${esc(t('set.model.sub'))}</p>
          <div class="field"><label>${esc(t('set.provider'))}</label><select id="stProvider">${provOpts}</select></div>
          <div class="field"><label>${esc(t('set.model'))}</label><input id="stModel" type="text" value="${esc(s.model)}" autocomplete="off" spellcheck="false"></div>
          <div class="field">
            <div class="key-label"><label class="fld">${esc(t('onb.apiKey'))} ${provider.key_env && provider.key_saved ? `<span class="savedTag">${esc(t('set.saved'))}</span>` : ''}</label>
              ${provider.key_env && provider.key_saved ? `<button class="linkbtn" data-act="settings-clear-key" data-env="${esc(provider.key_env)}">${esc(t('set.removeKey'))}</button>` : ''}</div>
            <input id="stApiKey" type="password" placeholder="${esc(keyPlaceholder)}" autocomplete="off" spellcheck="false">
            <div class="hint" id="stKeyHint">${esc(provider.key_hint || '')}</div>
          </div>
          <div class="sec-label">${esc(t('set.agentEngine'))}</div>
          <div class="field"><label>${esc(t('set.runtime'))}</label>
            <select id="stBackend">
              <option value="opencode"${s.backend === 'opencode' ? ' selected' : ''}>${esc(t('set.runtimeSmart'))}</option>
              <option value="native"${s.backend !== 'opencode' ? ' selected' : ''}>${esc(t('set.runtimeLegacy'))}</option>
            </select>
            <div class="hint">${esc(t('set.runtimeHint'))}</div>
          </div>
          <div class="field"><label>${esc(t('set.executable'))}</label>
            <input id="stOpencodeBin" type="text" value="${esc(s.opencode_bin || '')}" placeholder="${esc(t('set.executablePlaceholder'))}" autocomplete="off" spellcheck="false">
          </div>
          ${switchRow('stDesktopState', t('set.desktopState'), t('set.desktopStateDesc'), s.desktop_state)}
          ${switchRow('stTaskControl', t('set.taskControl'), t('set.taskControlDesc'), s.task_control)}
        </div>
        <div class="pane" data-pane="voice">
          <h4>${esc(t('set.voice.title'))}</h4>
          <p class="sub">${esc(t('set.voice.sub'))}</p>
          <div class="field"><label>${esc(t('set.stt'))}</label><select id="stStt">${sttOpts}</select></div>
          <div class="field"><label>${esc(t('set.openaiKeyVoice'))} ${s.openai_key_saved ? `<span class="savedTag">${esc(t('set.saved'))}</span>` : ''}</label>
            <input id="stOpenAiKey" type="password" placeholder="${esc(s.openai_key_saved ? t('set.keySavedHint') : t('set.openaiKeyPlaceholder'))}" autocomplete="off" spellcheck="false"></div>
          <div class="field"><label>${esc(t('set.deepgramKey'))} ${s.deepgram_key_saved ? `<span class="savedTag">${esc(t('set.saved'))}</span>` : ''}</label>
            <input id="stDeepgramKey" type="password" placeholder="${esc(s.deepgram_key_saved ? t('set.keySavedHint') : t('set.deepgramPlaceholder'))}" autocomplete="off" spellcheck="false"></div>
          <div class="field"><label>${esc(t('set.speechLanguage'))}</label><select id="stLang">${langSel}</select></div>
          <div class="sec-label">${esc(t('set.liveSection'))}</div>
          <div class="field"><label class="fld">${esc(t('set.liveProvider'))}</label>
            <select id="stLiveProvider">${liveOpts}</select>
            <div class="hint">${esc(t('set.liveProviderHint'))}</div>
          </div>
          <div class="field">
            <div class="key-label"><label class="fld">${esc(t('set.geminiKey'))} ${s.gemini_key_saved ? `<span class="savedTag">${esc(t('set.saved'))}</span>` : ''}</label>
              ${s.gemini_key_saved ? `<button class="linkbtn" data-act="settings-clear-key" data-env="GEMINI_API_KEY">${esc(t('set.removeKey'))}</button>` : ''}</div>
            <input id="stGeminiKey" type="password" placeholder="${esc(s.gemini_key_saved ? t('set.keySavedHint') : t('set.geminiKeyPlaceholder'))}" autocomplete="off" spellcheck="false">
            <div class="hint">${esc(t('set.geminiKeyHint'))}</div>
          </div>
          <div class="field">
            <div class="key-label"><label class="fld">${esc(t('set.dashKey'))} ${s.dashscope_key_saved ? `<span class="savedTag">${esc(t('set.saved'))}</span>` : ''}</label>
              ${s.dashscope_key_saved ? `<button class="linkbtn" data-act="settings-clear-key" data-env="DASHSCOPE_API_KEY">${esc(t('set.removeKey'))}</button>` : ''}</div>
            <input id="stDashKey" type="password" placeholder="${esc(s.dashscope_key_saved ? t('set.keySavedHint') : t('set.dashKeyPlaceholder'))}" autocomplete="off" spellcheck="false">
            <div class="hint">${esc(t('set.dashKeyHint'))}</div>
          </div>
        </div>
        <div class="pane" data-pane="behavior">
          <h4>${esc(t('set.behavior.title'))}</h4>
          <p class="sub">${esc(t('set.behavior.sub'))}</p>
          <div class="field"><label class="fld">${esc(t('set.language'))}</label>
            <select id="stLanguage">${uiLangOpts}</select>
            <div class="hint">${esc(t('set.languageHint'))}</div>
          </div>
          <div class="field"><label>${esc(t('set.hotkey'))}</label><input id="stHotkey" type="text" value="${esc(s.hotkey)}" autocomplete="off" spellcheck="false">
            <div class="hint">${esc(t('set.hotkeyHint'))}</div></div>
          <div class="sec-label">${esc(t('set.startup'))}</div>
          ${switchRow('stLogin', t('set.login'), t('set.loginDesc'), s.launch_at_login)}
          ${switchRow('stAlways', t('set.always'), t('set.alwaysDesc'), s.always_on_top)}
          <div class="sec-label">${esc(t('set.modesReplies'))}</div>
          ${switchRow('stDrive', t('set.drive'), t('set.driveDesc'), s.drive_consent)}
          ${switchRow('stVoice', t('set.voiceReplies'), t('set.voiceRepliesDesc'), s.voice_replies)}
          ${switchRow('stLiveSpeak', t('set.liveSpeak'), t('set.liveSpeakDesc'), s.live_speak)}
          ${switchRow('stDraw', t('set.draw'), t('set.drawDesc'), s.draw)}
        </div>
        <div class="pane" data-pane="desktop">
          <h4>${esc(t('set.desktop.title'))}</h4>
          <p class="sub">${esc(t('set.desktop.sub'))}</p>
          <div class="sec-label">${esc(t('set.desktopAppearance'))}</div>
          <div class="field"><label class="fld">${esc(t('set.idle'))}</label>
            <div class="seg radio" id="stIdleSeg">
              <button type="button" data-idle="hidden"${ds.idle_visibility === 'hidden' ? ' class="active"' : ''}>${esc(t('set.idleHidden'))}</button>
              <button type="button" data-idle="icon"${ds.idle_visibility === 'icon' ? ' class="active"' : ''}>${esc(t('set.idleTray'))}</button>
            </div>
            <div class="hint">${esc(t('set.idleHint'))}</div>
          </div>
          ${switchRow('stStartBg', t('set.startBg'), t('set.startBgDesc'), ds.start_in_background)}
          ${switchRow('stShowScreen', t('set.showScreen'), t('set.showScreenDesc'), ds.show_screen_feedback)}
          ${switchRow('stAutoHide', t('set.autoHide'), t('set.autoHideDesc'), ds.auto_hide_result)}
          <div class="sec-label">${esc(t('set.appearanceMotion'))}</div>
          <div class="field"><label class="fld">${esc(t('set.theme'))}</label><select id="stTheme">
            <option value="system"${ds.theme === 'system' ? ' selected' : ''}>${esc(t('set.themeSystem'))}</option>
            <option value="light"${ds.theme === 'light' ? ' selected' : ''}>${esc(t('set.themeLight'))}</option>
            <option value="dark"${ds.theme === 'dark' ? ' selected' : ''}>${esc(t('set.themeDark'))}</option>
          </select>
          <div class="hint">${esc(t('set.themeHint'))}</div></div>
          ${switchRow('stReduced', t('set.reduced'), t('set.reducedDesc'), ds.reduced_motion)}
          <div class="sec-label">${esc(t('set.accessibility'))}</div>
          <div class="hint" style="margin-top:6px">${esc(t('set.accessibilityNote'))}</div>
        </div>
      </div>
      <div class="set-foot">
        <button class="btn ghost" id="stClose">${esc(t('set.back'))}</button>
        <button class="btn primary" id="stSave">${esc(t('set.save'))}</button>
      </div>
    </div>
  </div>`;
  const m = $('settingsMount');
  m.innerHTML = html;
  const tabTo = (name) => {
    m.querySelectorAll('.set-tab').forEach((t) => t.classList.toggle('active', t.dataset.stab === name));
    m.querySelectorAll('.pane').forEach((p) => p.classList.toggle('active', p.dataset.pane === name));
  };
  m.querySelectorAll('.set-tab').forEach((tab) => {
    tab.addEventListener('click', () => tabTo(tab.dataset.stab));
  });
  $('stProvider').addEventListener('change', () => {
    const p = S.providers.find((x) => x.id === $('stProvider').value);
    if (!p) return;
    $('stModel').value = p.scripted ? 'demo' : p.default_model;
    $('stKeyHint').textContent = p.key_hint || '';
    $('stApiKey').value = '';
    $('stApiKey').placeholder = p.key_saved ? t('set.keySavedHint')
      : (p.name ? t('set.keyPaste', { name: p.name }) : t('set.keyEnter'));
    if (p.id === 'deepseek' && $('stStt') && $('stStt').value === 'off') $('stStt').value = 'deepseek';
  });
  m.querySelectorAll('#stIdleSeg button').forEach((b) => {
    b.addEventListener('click', () => {
      idleChoice = b.dataset.idle === 'icon' ? 'icon' : 'hidden';
      m.querySelectorAll('#stIdleSeg button').forEach((x) => x.classList.toggle('active', x === b));
    });
  });
  // Theme applies and persists immediately, exactly like the rail toggle.
  $('stTheme').addEventListener('change', () => { saveTheme($('stTheme').value); });
  $('stReduced').addEventListener('change', () => {
    document.body.dataset.reducedMotion = $('stReduced').checked ? 'true' : 'false';
  });
  // Language applies immediately and re-renders the Settings page in place.
  $('stLanguage').addEventListener('change', () => {
    const lang = normalizeLanguage($('stLanguage').value);
    setLanguageSetting(lang);
    sendIpc({ cmd: 'save_settings', language: lang });
    const active = m.querySelector('.set-tab.active');
    const keep = active ? active.dataset.stab : 'model';
    openSettings();
    const next = $('settingsMount').querySelector(`.set-tab[data-stab="${keep}"]`);
    if (next) next.click();
  });
  $('stClose').addEventListener('click', closeSettings);
  $('stSave').addEventListener('click', () => {
    const langValue = $('stLanguage') ? $('stLanguage').value : (s.language || 'system');
    sendIpc({
      cmd: 'save_settings',
      provider: $('stProvider').value,
      model: $('stModel').value,
      backend: $('stBackend') ? $('stBackend').value : (s.backend || 'opencode'),
      opencode_bin: $('stOpencodeBin') ? $('stOpencodeBin').value : (s.opencode_bin || ''),
      desktop_state: $('stDesktopState') ? $('stDesktopState').checked : !!s.desktop_state,
      task_control: $('stTaskControl') ? $('stTaskControl').checked : !!s.task_control,
      api_key: $('stApiKey').value,
      openai_key: $('stOpenAiKey').value,
      deepgram_key: $('stDeepgramKey').value,
      stt: $('stStt').value,
      stt_language: $('stLang').value,
      live_provider: $('stLiveProvider') ? normalizeLiveProvider($('stLiveProvider').value) : (s.live_provider || 'off'),
      gemini_key: $('stGeminiKey') ? $('stGeminiKey').value : '',
      dashscope_key: $('stDashKey') ? $('stDashKey').value : '',
      hotkey: $('stHotkey').value,
      always_on_top: $('stAlways').checked,
      launch_at_login: $('stLogin').checked,
      drive_consent: $('stDrive').checked,
      voice_replies: $('stVoice').checked,
      live_speak: $('stLiveSpeak').checked,
      draw: $('stDraw').checked,
      idle_visibility: $('stIdleSeg') ? idleChoice : ds.idle_visibility,
      start_in_background: $('stStartBg') ? $('stStartBg').checked : ds.start_in_background,
      show_screen_feedback: $('stShowScreen') ? $('stShowScreen').checked : ds.show_screen_feedback,
      auto_hide_result: $('stAutoHide') ? $('stAutoHide').checked : ds.auto_hide_result,
      theme: $('stTheme') ? $('stTheme').value : ds.theme,
      language: langValue,
      reduced_motion: $('stReduced') ? $('stReduced').checked : ds.reduced_motion,
    });
    setThemeMode($('stTheme') ? $('stTheme').value : ds.theme);
    setLanguageSetting(langValue);
    closeSettings();
  });
}
function closeSettings() {
  settingsMounted = false;
  $('settingsMount').innerHTML = '';
  view = 'home';
  renderWorkspace();
}

const LIVE_PROVIDER_VALUES = [
  'off',
  'gemini-live:gemini-live-1',
  'gemini-live:gemini-4-live',
  'openai-realtime:gpt-realtime-2.1',
  'qwen:qwen3.8-omni-flash-realtime',
];
function normalizeLiveProvider(raw) {
  const v = String(raw == null ? '' : raw).trim().toLowerCase();
  return LIVE_PROVIDER_VALUES.includes(v) ? v : 'off';
}

function sttLabels() {
  return {
    off: t('stt.off'),
    deepseek: t('stt.deepseek'),
    openai: t('stt.openai'),
    deepgram: t('stt.deepgram'),
    fake: t('stt.fake'),
  };
}
function sttKey(spec) {
  if (!spec) return 'off';
  if (spec.startsWith('deepseek')) return 'deepseek';
  if (spec.startsWith('openai')) return 'openai';
  if (spec.startsWith('deepgram')) return 'deepgram';
  if (spec.startsWith('fake')) return 'fake';
  return 'off';
}
function switchRow(id, title, desc, checked) {
  return `<label class="switch-row"><span><b>${esc(title)}</b><small>${esc(desc)}</small></span>
    <input id="${id}" class="switch" type="checkbox"${checked ? ' checked' : ''}></label>`;
}
