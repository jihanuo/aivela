/* ---------------- settings & history window ---------------- */
let activeManagerTab = 'general';
let idleChoice = 'bar';
let modeChoice = 'dry-run';
let privateChoice = '';
let entryChoiceBound = false;

function switchManagerTab(tab) {
  activeManagerTab = tab || 'general';
  if (settingsMounted) {
    updateManagerTabs();
    renderActivePane();
  }
}

function updateManagerTabs() {
  document.querySelectorAll('#settingsNav .m-tab').forEach((b) => {
    const on = b.dataset.tab === activeManagerTab;
    b.classList.toggle('active', on);
    b.classList.toggle('p-selected', on);
    if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
}

function mountManager() {
  if (!S) return;
  settingsMounted = true;
  if (!entryChoiceBound) {
    entryChoiceBound = true;
    document.querySelectorAll('#settingsNav .m-tab').forEach((b) => {
      b.addEventListener('click', () => {
        activeManagerTab = b.dataset.tab;
        updateManagerTabs();
        renderActivePane();
      });
    });
  }
  updateManagerTabs();
  renderActivePane();
}

function renderManager() {
  if (!S) return;
  if (!settingsMounted) mountManager();
  else if (activeManagerTab === 'history') renderActivePane();
}

function renderActivePane() {
  if (!S) return;
  const mount = $('settingsMount');
  if (!mount) return;
  applyI18nDom();
  if (activeManagerTab === 'history') {
    renderHistoryV2(mount);
    return;
  }
  idleChoice = desktopSettings().idle_visibility;
  modeChoice = (S.settings.mode === 'background' || S.settings.mode === 'drive' || S.settings.mode === 'guide') ? S.settings.mode : 'dry-run';
  privateChoice = S.settings.private_app || '';
  mount.innerHTML = paneHtml(activeManagerTab) + saveFooterHtml();
  wirePane(activeManagerTab, mount);
}

function pSelect(id, width, optionsHtml) {
  return `<div class="p-select" style="width:${width}px;max-width:100%"><select id="${id}">${optionsHtml}</select></div>`;
}

function saveFooterHtml() {
  return `<div class="save-foot"><span class="grow" id="stSaved"></span>
    <button class="btn primary p-button p-button-primary p-button-large" id="stSave" type="button">${esc(t('set.save'))}</button></div>`;
}

function paneHtml(tab) {
  const s = S.settings || {};
  const ds = desktopSettings();
  if (tab === 'model') return modelPaneHtml(s);
  if (tab === 'voice') return voicePaneHtml(s);
  if (tab === 'apps') return appsPaneHtml(s);
  if (tab === 'advanced') return advancedPaneHtml(s, ds);
  return generalPaneHtml(s, ds);
}

function generalPaneHtml(s, ds) {
  const entry = ds.idle_visibility;
  const lang = currentLanguageSetting();
  const theme = ds.theme;
  const uiStyleChoice = ds.ui_style || 'google-material';
  const card = (key, title, desc, visual) => `
    <button class="choice-card p-box${entry === key ? ' on' : ''}" type="button" data-entry="${key}">
      <div class="choice-visual">${visual}</div>
      <b>${esc(t(title))}</b><small>${esc(t(desc))}</small>
    </button>`;
  const styleCard = (key, title, desc) => {
    const on = uiStyleChoice === key;
    const preview = key === 'google-material'
      ? '<span class="style-preview material" aria-hidden="true"><span class="mp-nav"><i></i><i></i><i></i></span><span class="mp-card"><i></i><i></i><i class="mp-chip"></i></span></span>'
      : '<span class="style-preview glass" aria-hidden="true"><span class="gp"><i></i><span></span><span></span></span><span class="gp2"></span></span>';
    return `<button class="style-card p-box${on ? ' on' : ''}" type="button" role="radio" aria-checked="${on ? 'true' : 'false'}" data-ui-style-option="${key}">
      <span class="style-check" aria-hidden="true">✓</span>
      ${preview}
      <b>${esc(t(title))}</b><small>${esc(t(desc))}</small>
    </button>`;
  };
  const miniPill = '<span class="mini-pill"><i></i><span></span></span>';
  const miniIcon = '<span class="mini-icon"></span>';
  const miniTray = '<span class="mini-tray"><i></i></span>';
  return `<h2 class="p-title-2">${esc(t('set.general.title'))}</h2>
    <p class="lead p-subhead-2">${esc(t('set.general.lead'))}</p>
    <div class="sec-label">${esc(t('set.appearanceStyle'))}</div>
    <p class="hint" style="margin:-2px 0 8px">${esc(t('set.uiStyleHint'))}</p>
    <div class="style-choice" id="stUiStyle" role="radiogroup" aria-label="${esc(t('set.uiStyle'))}">
      ${styleCard('google-material', 'set.uiStyleMaterial', 'set.uiStyleMaterialDesc')}
      ${styleCard('apple-glass', 'set.uiStyleApple', 'set.uiStyleAppleDesc')}
    </div>
    <div class="sec-label">${esc(t('set.entryStyle'))}</div>
    <div class="pill-choice" id="stEntryChoice">
      ${card('bar', 'set.entry.bar', 'set.entry.barDesc', miniPill)}
      ${card('icon', 'set.entry.icon', 'set.entry.iconDesc', miniIcon)}
      ${card('tray', 'set.entry.tray', 'set.entry.trayDesc', miniTray)}
    </div>
    <div class="sec-label">${esc(t('set.startup'))}</div>
    <div class="setting-row">
      <div class="copy"><b>${esc(t('set.hotkey'))}</b><small>${esc(t('set.hotkeyHint'))}</small></div>
      <div class="setting-field" style="width:200px"><input id="stHotkey" class="p-field p-field-large" type="text" value="${esc(s.hotkey || 'alt+shift+space')}" autocomplete="off" spellcheck="false"></div>
    </div>
    ${switchRow('stAutoHide', t('set.autoHide'), t('set.autoHideDesc'), ds.auto_hide_result)}
    <div class="sec-label">${esc(t('set.language'))} · ${esc(t('set.theme'))}</div>
    <div class="setting-row">
      <div class="copy"><b>${esc(t('set.language'))}</b><small>${esc(t('set.languageHint'))}</small></div>
      <div class="p-select" style="width:190px;max-width:100%"><select id="stLanguage">
        <option value="system"${lang === 'system' ? ' selected' : ''}>${esc(t('set.languageSystem'))}</option>
        <option value="en"${lang === 'en' ? ' selected' : ''}>${esc(t('set.languageEn'))}</option>
        <option value="zh-CN"${lang === 'zh-CN' ? ' selected' : ''}>${esc(t('set.languageZh'))}</option>
      </select></div>
    </div>
    <div class="setting-row">
      <div class="copy"><b>${esc(t('set.theme'))}</b><small>${esc(t('set.themeHint'))}</small></div>
      <div class="p-select" style="width:160px;max-width:100%"><select id="stTheme">
        <option value="system"${theme === 'system' ? ' selected' : ''}>${esc(t('set.themeSystem'))}</option>
        <option value="light"${theme === 'light' ? ' selected' : ''}>${esc(t('set.themeLight'))}</option>
        <option value="dark"${theme === 'dark' ? ' selected' : ''}>${esc(t('set.themeDark'))}</option>
      </select></div>
    </div>
    <div class="setting-row">
      <div class="copy"><b>${esc(t('set.material'))}</b><small>${esc(t('set.materialHint'))}</small></div>
      <div class="p-select" style="width:160px;max-width:100%"><select id="stMaterial">
        <option value="auto"${(ds.material || 'auto') === 'auto' ? ' selected' : ''}>${esc(t('set.materialAuto'))}</option>
        <option value="acrylic"${ds.material === 'acrylic' ? ' selected' : ''}>${esc(t('set.materialAcrylic'))}</option>
        <option value="mica"${ds.material === 'mica' ? ' selected' : ''}>${esc(t('set.materialMica'))}</option>
        <option value="tint"${ds.material === 'tint' ? ' selected' : ''}>${esc(t('set.materialTint'))}</option>
        <option value="solid"${ds.material === 'solid' ? ' selected' : ''}>${esc(t('set.materialSolid'))}</option>
      </select></div>
    </div>
    <div class="setting-row">
      <div class="copy"><b>${esc(t('set.feedback'))}</b><small>${esc(t('set.feedbackHint'))}</small></div>
      <div class="p-select" style="width:190px;max-width:100%"><select id="stFeedback">
        <option value="quiet"${(ds.feedback_mode || 'collaborative') === 'quiet' ? ' selected' : ''}>${esc(t('set.feedbackQuiet'))}</option>
        <option value="collaborative"${(ds.feedback_mode || 'collaborative') === 'collaborative' ? ' selected' : ''}>${esc(t('set.feedbackCollaborative'))}</option>
        <option value="guided"${ds.feedback_mode === 'guided' ? ' selected' : ''}>${esc(t('set.feedbackGuided'))}</option>
      </select></div>
    </div>
    ${switchRow('stAutoQuiet', t('set.autoQuiet'), t('set.autoQuietDesc'), ds.auto_quiet_fullscreen !== false)}
    ${switchRow('stReduced', t('set.reduced'), t('set.reducedDesc'), ds.reduced_motion)}
    <div class="hint-box p-box">${esc(t('set.general.hintBox'))}</div>`;
}

function modelPaneHtml(s) {
  const provOpts = S.providers.map((p) => `<option value="${esc(p.id)}"${p.id === s.provider ? ' selected' : ''}>${esc(p.name)}</option>`).join('');
  const provider = S.providers.find((p) => p.id === s.provider) || {};
  const keyPlaceholder = provider.key_saved ? t('set.keySavedHint')
    : (provider.name ? t('set.keyPaste', { name: provider.name }) : t('set.keyEnter'));
  return `<h2 class="p-title-2">${esc(t('set.model.title'))}</h2>
    <p class="lead p-subhead-2">${esc(t('set.model.sub'))}</p>
    <div class="setting-row"><div class="copy"><b>${esc(t('set.provider'))}</b></div>
      <div class="p-select" style="width:230px;max-width:100%"><select id="stProvider">${provOpts}</select></div></div>
    <div class="setting-row"><div class="copy"><b>${esc(t('set.model'))}</b></div>
      <div class="setting-field" style="width:250px"><input id="stModel" class="p-field p-field-large" type="text" value="${esc(s.model)}" autocomplete="off" spellcheck="false"></div></div>
    <div class="setting-row">
      <div class="copy"><b>${esc(t('onb.apiKey'))} ${provider.key_env && provider.key_saved ? `<span class="savedTag">${esc(t('set.saved'))}</span>` : ''}</b>
        <small id="stKeyHint">${esc(provider.key_hint || '')}</small></div>
      <div class="setting-field" style="width:250px">
        <input id="stApiKey" class="p-field p-field-large" type="password" placeholder="${esc(keyPlaceholder)}" autocomplete="off" spellcheck="false">
        ${provider.key_env && provider.key_saved ? `<button class="linkbtn" type="button" data-act="settings-clear-key" data-env="${esc(provider.key_env)}">${esc(t('set.removeKey'))}</button>` : ''}
      </div>
    </div>
    <div class="sec-label">${esc(t('set.agentEngine'))}</div>
    <div class="setting-row"><div class="copy"><b>${esc(t('set.runtime'))}</b><small>${esc(t('set.runtimeHint'))}</small></div>
      <div class="p-select" style="width:230px;max-width:100%"><select id="stBackend">
        <option value="opencode"${s.backend === 'opencode' ? ' selected' : ''}>${esc(t('set.runtimeSmart'))}</option>
        <option value="native"${s.backend !== 'opencode' ? ' selected' : ''}>${esc(t('set.runtimeLegacy'))}</option>
      </select></div></div>
    <div class="setting-row"><div class="copy"><b>${esc(t('set.executable'))}</b><small>${esc(t('set.bundledEngine'))}</small></div>
      <span class="chip">${esc(t('set.saved'))}</span></div>`;
}

function voicePaneHtml(s) {
  const curStt = sttKey(s.stt);
  const sttOpts = Object.entries(sttLabels()).map(([k, v]) => `<option value="${k}"${k === curStt ? ' selected' : ''}>${esc(v)}</option>`).join('');
  const speechLangs = ['', 'en', 'zh', 'ja', 'ko', 'es', 'fr', 'de', 'ru', 'pt'];
  const langSel = speechLangs.map((k) => `<option value="${k}"${k === (s.stt_language || '') ? ' selected' : ''}>${esc(k === '' ? t('lang.auto') : t('lang.' + k))}</option>`).join('');
  const liveProvider = normalizeLiveProvider(s.live_provider);
  const liveOpts = LIVE_PROVIDER_VALUES
    .map((v) => `<option value="${esc(v)}"${v === liveProvider ? ' selected' : ''}>${esc(t('live.' + v))}</option>`).join('');
  return `<h2 class="p-title-2">${esc(t('set.voice.title'))}</h2>
    <p class="lead p-subhead-2">${esc(t('set.voice.sub'))}</p>
    <div class="setting-row"><div class="copy"><b>${esc(t('set.stt'))}</b></div>
      <div class="p-select" style="width:280px;max-width:100%"><select id="stStt">${sttOpts}</select></div></div>
    <div class="setting-row">
      <div class="copy"><b>${esc(t('set.openaiKeyVoice'))} ${s.openai_key_saved ? `<span class="savedTag">${esc(t('set.saved'))}</span>` : ''}</b></div>
      <div class="setting-field" style="width:250px">
        <input id="stOpenAiKey" class="p-field p-field-large" type="password" placeholder="${esc(s.openai_key_saved ? t('set.keySavedHint') : t('set.openaiKeyPlaceholder'))}" autocomplete="off" spellcheck="false">
        ${s.openai_key_saved ? `<button class="linkbtn" type="button" data-act="settings-clear-key" data-env="OPENAI_API_KEY">${esc(t('set.removeKey'))}</button>` : ''}
      </div>
    </div>
    <div class="setting-row">
      <div class="copy"><b>${esc(t('set.deepgramKey'))} ${s.deepgram_key_saved ? `<span class="savedTag">${esc(t('set.saved'))}</span>` : ''}</b></div>
      <div class="setting-field" style="width:250px">
        <input id="stDeepgramKey" class="p-field p-field-large" type="password" placeholder="${esc(s.deepgram_key_saved ? t('set.keySavedHint') : t('set.deepgramPlaceholder'))}" autocomplete="off" spellcheck="false">
        ${s.deepgram_key_saved ? `<button class="linkbtn" type="button" data-act="settings-clear-key" data-env="DEEPGRAM_API_KEY">${esc(t('set.removeKey'))}</button>` : ''}
      </div>
    </div>
    <div class="setting-row"><div class="copy"><b>${esc(t('set.speechLanguage'))}</b></div>
      <div class="p-select" style="width:200px;max-width:100%"><select id="stLang">${langSel}</select></div></div>
    ${switchRow('stVoice', t('set.voiceReplies'), t('set.voiceRepliesDesc'), s.voice_replies !== false)}
    <div class="sec-label">${esc(t('set.liveSection'))}</div>
    <div class="setting-row"><div class="copy"><b>${esc(t('set.liveProvider'))}</b><small>${esc(t('set.liveProviderHint'))}</small></div>
      <div class="p-select" style="width:260px;max-width:100%"><select id="stLiveProvider">${liveOpts}</select></div></div>
    <div class="setting-row">
      <div class="copy"><b>${esc(t('set.geminiKey'))} ${s.gemini_key_saved ? `<span class="savedTag">${esc(t('set.saved'))}</span>` : ''}</b><small>${esc(t('set.geminiKeyHint'))}</small></div>
      <div class="setting-field" style="width:250px">
        <input id="stGeminiKey" class="p-field p-field-large" type="password" placeholder="${esc(s.gemini_key_saved ? t('set.keySavedHint') : t('set.geminiKeyPlaceholder'))}" autocomplete="off" spellcheck="false">
        ${s.gemini_key_saved ? `<button class="linkbtn" type="button" data-act="settings-clear-key" data-env="GEMINI_API_KEY">${esc(t('set.removeKey'))}</button>` : ''}
      </div>
    </div>
    <div class="setting-row">
      <div class="copy"><b>${esc(t('set.dashKey'))} ${s.dashscope_key_saved ? `<span class="savedTag">${esc(t('set.saved'))}</span>` : ''}</b><small>${esc(t('set.dashKeyHint'))}</small></div>
      <div class="setting-field" style="width:250px">
        <input id="stDashKey" class="p-field p-field-large" type="password" placeholder="${esc(s.dashscope_key_saved ? t('set.keySavedHint') : t('set.dashKeyPlaceholder'))}" autocomplete="off" spellcheck="false">
        ${s.dashscope_key_saved ? `<button class="linkbtn" type="button" data-act="settings-clear-key" data-env="DASHSCOPE_API_KEY">${esc(t('set.removeKey'))}</button>` : ''}
      </div>
    </div>
    ${switchRow('stLiveSpeak', t('set.liveSpeak'), t('set.liveSpeakDesc'), s.live_speak !== false)}`;
}

function appsPaneHtml(s) {
  const app = privateChoice;
  let appOpts = `<option value="">${esc(t('scope.fullScreenOption'))}</option>`;
  const apps = Array.isArray(S.apps) ? S.apps : [];
  let found = app === '';
  for (const a of apps) {
    if (a.exe.toLowerCase() === app.toLowerCase()) found = true;
    appOpts += `<option value="${esc(a.exe)}"${a.exe.toLowerCase() === app.toLowerCase() ? ' selected' : ''}>${esc(a.exe)} — ${esc(a.title)}</option>`;
  }
  if (!found && app) appOpts += `<option value="${esc(app)}" selected>${esc(app)}</option>`;
  const modeCards = ['dry-run', 'background', 'drive', 'guide'].map((m) => {
    const disabled = m === 'drive' && !s.drive_consent;
    return `<button class="mode-card p-box${modeChoice === m ? ' on' : ''}" type="button" data-mode="${m}"${disabled ? ' disabled title="' + esc(t('set.drive')) + '"' : ''}>
      <b>${esc(modeLabel(m))}</b><small>${esc(modeDesc(m))}</small></button>`;
  }).join('');
  return `<h2 class="p-title-2">${esc(t('set.apps.title'))}</h2>
    <p class="lead p-subhead-2">${esc(t('set.apps.lead'))}</p>
    <div class="sec-label">${esc(t('set.apps.defaultMode'))}</div>
    <div class="mode-cards" id="stModeCards">${modeCards}</div>
    <div class="hint">${esc(t('set.apps.modeHint'))}</div>
    <div class="sec-label">${esc(t('set.apps.target'))}</div>
    <div class="setting-row"><div class="copy"><b>${esc(t('scope.app'))}</b><small>${esc(t('set.apps.targetHint'))}</small></div>
      <div class="p-select" style="width:240px;max-width:100%"><select id="stPrivateApp">${appOpts}</select></div></div>
    <div class="sec-label">${esc(t('set.modesReplies'))}</div>
    ${switchRow('stDrive', t('set.drive'), t('set.driveDesc'), s.drive_consent === true)}
    ${switchRow('stDraw', t('set.draw'), t('set.drawDesc'), s.draw !== false)}`;
}

function advancedPaneHtml(s, ds) {
  return `<h2 class="p-title-2">${esc(t('set.advanced.title'))}</h2>
    <p class="lead p-subhead-2">${esc(t('set.advanced.lead'))}</p>
    <div class="setting-row"><div class="copy"><b>${esc(t('set.executable'))}</b><small>${esc(t('set.bundledEngine'))}</small></div>
      <div class="setting-field" style="width:280px"><input id="stOpencodeBin" class="p-field p-field-large" type="text" value="${esc(s.opencode_bin || '')}" placeholder="${esc(t('set.executablePlaceholder'))}" autocomplete="off" spellcheck="false"></div></div>
    ${switchRow('stDesktopState', t('set.desktopState'), t('set.desktopStateDesc'), s.desktop_state !== false)}
    ${switchRow('stTaskControl', t('set.taskControl'), t('set.taskControlDesc'), s.task_control !== false)}
    ${switchRow('stVisualFallback', t('set.visualFallback'), t('set.visualFallbackDesc'), s.visual_fallback === true)}
    ${switchRow('stOmniParserV3', t('set.omniparserV3'), t('set.omniparserV3Desc'), s.omniparser_v3 === true)}
    <div class="setting-row"><div class="copy"><b>${esc(t('set.browserDomains'))}</b><small>${esc(t('set.browserDomainsDesc'))}</small></div>
      <div class="setting-field" style="width:280px"><input id="stBrowserDomains" class="p-field p-field-large" type="text" value="${esc(s.browser_authorized_domains || '')}" placeholder="example.com, docs.example.org" aria-label="${esc(t('set.browserDomains'))}" autocomplete="off" spellcheck="false"><small id="stBrowserDomainsError" class="field-error" style="display:none;color:#dc2626;margin-top:4px"></small></div></div>
    ${switchRow('stParallelScheduling', t('set.parallelScheduling'), t('set.parallelSchedulingDesc'), s.parallel_scheduling === true)}
    ${switchRow('stShowScreen', t('set.showScreen'), t('set.showScreenDesc'), ds.show_screen_feedback)}
    <div class="sec-label">${esc(t('set.startup'))}</div>
    ${switchRow('stLogin', t('set.login'), t('set.loginDesc'), s.launch_at_login === true)}
    ${switchRow('stAlways', t('set.always'), t('set.alwaysDesc'), s.always_on_top === true)}
    <div class="sec-label">${esc(t('set.accessibility'))}</div>
    <p class="hint">${esc(t('set.accessibilityNote'))}</p>`;
}

function wirePane(tab, mount) {
  const s = S.settings || {};
  const ds = desktopSettings();
  if (tab === 'general') {
    mount.querySelectorAll('#stUiStyle .style-card').forEach((b) => {
      b.addEventListener('click', () => {
        const next = b.dataset.uiStyleOption === 'google-material' ? 'google-material' : 'apple-glass';
        mount.querySelectorAll('#stUiStyle .style-card').forEach((x) => {
          const on = x === b;
          x.classList.toggle('on', on);
          x.setAttribute('aria-checked', on ? 'true' : 'false');
        });
        applyUiStyle(next);
        saveSettings({ close: false });
      });
    });
    mount.querySelectorAll('#stEntryChoice .choice-card').forEach((b) => {
      b.addEventListener('click', () => {
        idleChoice = b.dataset.entry;
        mount.querySelectorAll('#stEntryChoice .choice-card').forEach((x) => x.classList.toggle('on', x === b));
        saveSettings({ close: false });
      });
    });
    $('stTheme').addEventListener('change', () => saveTheme($('stTheme').value));
    $('stLanguage').addEventListener('change', () => {
      const lang = normalizeLanguage($('stLanguage').value);
      setLanguageSetting(lang);
      sendIpc({ cmd: 'save_settings', language: lang });
      applyI18nDom();
      renderActivePane();
    });
    $('stReduced').addEventListener('change', () => { saveSettings({ close: false }); });
    $('stAutoQuiet').addEventListener('change', () => { saveSettings({ close: false }); });
    $('stHotkey').addEventListener('change', () => saveSettings({ close: false }));
    $('stAutoHide').addEventListener('change', () => saveSettings({ close: false }));
  } else if (tab === 'model') {
    $('stProvider').addEventListener('change', () => {
      const p = S.providers.find((x) => x.id === $('stProvider').value);
      if (!p) return;
      $('stModel').value = p.scripted ? 'demo' : p.default_model;
      $('stKeyHint').textContent = p.key_hint || '';
      $('stApiKey').value = '';
      $('stApiKey').placeholder = p.key_saved ? t('set.keySavedHint')
        : (p.name ? t('set.keyPaste', { name: p.name }) : t('set.keyEnter'));
    });
  } else if (tab === 'voice') {
    $('stStt').addEventListener('change', () => saveSettings({ close: false }));
    $('stLiveProvider').addEventListener('change', () => saveSettings({ close: false }));
    $('stVoice').addEventListener('change', () => saveSettings({ close: false }));
    $('stLiveSpeak').addEventListener('change', () => saveSettings({ close: false }));
  } else if (tab === 'apps') {
    mount.querySelectorAll('#stModeCards .mode-card').forEach((b) => {
      b.addEventListener('click', () => {
        const m = b.dataset.mode;
        if (m === 'drive' && !s.drive_consent) { openDriveModal('drive'); return; }
        if (m === 'background' && !privateChoice) {
          toast(t('scope.needApp'));
          return;
        }
        modeChoice = m;
        mount.querySelectorAll('#stModeCards .mode-card').forEach((x) => x.classList.toggle('on', x === b));
        saveSettings({ close: false });
      });
    });
    $('stPrivateApp').addEventListener('change', () => {
      privateChoice = $('stPrivateApp').value;
      if (modeChoice === 'background' && !privateChoice) { modeChoice = 'dry-run'; renderActivePane(); return; }
      saveSettings({ close: false });
    });
    $('stDrive').addEventListener('change', () => {
      if ($('stDrive').checked && !s.drive_consent) {
        $('stDrive').checked = false;
        openDriveModal('drive');
        return;
      }
      saveSettings({ close: false });
    });
    $('stDraw').addEventListener('change', () => saveSettings({ close: false }));
  } else if (tab === 'advanced') {
    ['stDesktopState', 'stTaskControl', 'stVisualFallback', 'stOmniParserV3', 'stParallelScheduling', 'stShowScreen', 'stLogin', 'stAlways'].forEach((id) => {
      const el = $(id);
      if (el) el.addEventListener('change', () => saveSettings({ close: false }));
    });
    ['stOpencodeBin', 'stBrowserDomains'].forEach((id) => {
      const el = $(id);
      if (el) el.addEventListener('change', () => saveSettings({ close: false }));
    });
    const domainEl = $('stBrowserDomains');
    if (domainEl) domainEl.addEventListener('input', () => setBrowserDomainsError(''));
  }
  const saveBtn = $('stSave');
  if (saveBtn) saveBtn.addEventListener('click', () => saveSettings({ close: false }));
  const priv = $('stPrivateApp');
  if (priv && !priv.dataset.loaded) {
    priv.dataset.loaded = '1';
    priv.addEventListener('focus', () => { if (S && !S.apps_loaded) sendIpc({ cmd: 'list_apps' }); });
  }
}

function collectSettings() {
  const s = S.settings || {};
  const ds = desktopSettings();
  const val = (id, fb) => ($(id) ? $(id).value : fb);
  const chk = (id, fb) => ($(id) ? $(id).checked : fb);
  return {
    cmd: 'save_settings',
    provider: val('stProvider', s.provider),
    model: val('stModel', s.model),
    backend: val('stBackend', s.backend || 'opencode'),
    opencode_bin: val('stOpencodeBin', s.opencode_bin || ''),
    desktop_state: chk('stDesktopState', s.desktop_state !== false),
    task_control: chk('stTaskControl', s.task_control !== false),
    visual_fallback: chk('stVisualFallback', s.visual_fallback === true),
    omniparser_v3: chk('stOmniParserV3', s.omniparser_v3 === true),
    browser_authorized_domains: val('stBrowserDomains', s.browser_authorized_domains || ''),
    parallel_scheduling: chk('stParallelScheduling', s.parallel_scheduling === true),
    api_key: val('stApiKey', ''),
    openai_key: val('stOpenAiKey', ''),
    deepgram_key: val('stDeepgramKey', ''),
    gemini_key: val('stGeminiKey', ''),
    dashscope_key: val('stDashKey', ''),
    stt: val('stStt', sttKey(s.stt)),
    stt_language: val('stLang', s.stt_language || ''),
    live_provider: normalizeLiveProvider(val('stLiveProvider', s.live_provider || 'off')),
    hotkey: val('stHotkey', s.hotkey || 'alt+shift+space'),
    always_on_top: chk('stAlways', s.always_on_top === true),
    launch_at_login: chk('stLogin', s.launch_at_login === true),
    drive_consent: chk('stDrive', s.drive_consent === true),
    voice_replies: chk('stVoice', s.voice_replies !== false),
    live_speak: chk('stLiveSpeak', s.live_speak !== false),
    draw: chk('stDraw', s.draw !== false),
    idle_visibility: idleChoice,
    start_in_background: chk('stStartBg', ds.start_in_background),
    show_screen_feedback: chk('stShowScreen', ds.show_screen_feedback),
    auto_hide_result: chk('stAutoHide', ds.auto_hide_result),
    theme: val('stTheme', ds.theme),
    language: val('stLanguage', s.language || currentLanguageSetting()),
    reduced_motion: chk('stReduced', ds.reduced_motion),
    material: val('stMaterial', ds.material || 'auto'),
    ui_style: (() => {
      const choice = $('stUiStyle') && $('stUiStyle').querySelector('.style-card.on');
      return choice && choice.dataset.uiStyleOption ? choice.dataset.uiStyleOption : (ds.ui_style || 'google-material');
    })(),
    feedback_mode: val('stFeedback', ds.feedback_mode || 'collaborative'),
    auto_quiet_fullscreen: chk('stAutoQuiet', ds.auto_quiet_fullscreen !== false),
    mode: modeChoice,
    private_app: privateChoice,
  };
}

function normalizeBrowserDomainsInput(raw) {
  const out = [];
  const parts = String(raw || '').split(',');
  for (const part of parts) {
    const d = part.trim().replace(/\.+$/, '').toLowerCase();
    if (!d) continue;
    if (/[*\/:\s]/.test(d) || /[\x00-\x1f\x7f]/.test(d)) return { ok: false, value: '' };
    if (!d.includes('.') && d !== 'localhost') return { ok: false, value: '' };
    if (!out.includes(d)) out.push(d);
  }
  return { ok: true, value: out.join(',') };
}

function setBrowserDomainsError(msg) {
  const el = $('stBrowserDomainsError');
  if (!el) return;
  el.textContent = msg || '';
  el.style.display = msg ? 'block' : 'none';
  const input = $('stBrowserDomains');
  if (input) input.setAttribute('aria-invalid', msg ? 'true' : 'false');
}

function saveSettings(opts) {
  const payload = collectSettings();
  const domains = normalizeBrowserDomainsInput(payload.browser_authorized_domains);
  if (!domains.ok) {
    const msg = t('set.browserDomainsInvalid');
    setBrowserDomainsError(msg);
    toast(msg);
    const bad = $('stSaved');
    if (bad) {
      bad.textContent = '';
      bad.classList.remove('saved-ok');
    }
    return;
  }
  setBrowserDomainsError('');
  payload.browser_authorized_domains = domains.value;
  const domainInput = $('stBrowserDomains');
  if (domainInput) domainInput.value = domains.value;
  sendIpc(payload);
  if (payload.theme) setThemeMode(payload.theme);
  if (payload.ui_style) applyUiStyle(payload.ui_style);
  if (payload.language) setLanguageSetting(payload.language);
  const saved = $('stSaved');
  if (saved) {
    saved.textContent = t('set.savedOk');
    saved.classList.add('saved-ok');
    setTimeout(() => { if (saved) saved.textContent = ''; }, 1500);
  }
  if (opts && opts.close) closeSettings();
}

function closeSettings() {
  sendIpc({ cmd: 'hide' });
}

function sttLabels() {
  return {
    off: t('stt.off'),
    deepseek: t('stt.deepseek'),
    openai: t('stt.openai'),
    deepgram: t('stt.deepgram'),
    sherpa: t('stt.sherpa'),
    fake: t('stt.fake'),
  };
}
function sttKey(spec) {
  if (!spec) return 'off';
  if (spec.startsWith('deepseek')) return 'deepseek';
  if (spec.startsWith('openai')) return 'openai';
  if (spec.startsWith('deepgram')) return 'deepgram';
  if (spec.startsWith('sherpa')) return 'sherpa';
  if (spec.startsWith('fake')) return 'fake';
  return 'off';
}
function switchRow(id, title, desc, checked) {
  return `<div class="switch-row"><span class="switch-copy"><b>${esc(title)}</b><small>${esc(desc)}</small></span>
    <label class="p-switch"><input id="${id}" class="switch" type="checkbox"${checked ? ' checked' : ''}><span></span></label></div>`;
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
