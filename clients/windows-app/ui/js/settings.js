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
  const sttOpts = Object.entries(STT_LABELS).map(([k, v]) => `<option value="${k}"${k === curStt ? ' selected' : ''}>${esc(v)}</option>`).join('');
  const langSel = [['', 'Detect automatically'], ['en', 'English'], ['zh', 'Chinese'], ['ja', 'Japanese'], ['ko', 'Korean'], ['es', 'Spanish'], ['fr', 'French'], ['de', 'German'], ['ru', 'Russian'], ['pt', 'Portuguese']]
    .map(([k, v]) => `<option value="${k}"${k === (s.stt_language || '') ? ' selected' : ''}>${esc(v)}</option>`).join('');
  const provider = S.providers.find((p) => p.id === s.provider) || {};
  const keyPlaceholder = provider.key_saved ? 'Saved — leave blank to keep' : (provider.name ? 'Paste your ' + provider.name + ' API key' : 'Enter API key');
  const html = `<div class="set-card">
    <div class="set-nav">
      <button class="set-tab active" data-stab="model"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2 2 7l10 5 10-5-10-5Z"/><path d="m2 17 10 5 10-5M2 12l10 5 10-5"/></svg>Model &amp; keys</button>
      <button class="set-tab" data-stab="voice"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2M12 19v3"/></svg>Voice</button>
      <button class="set-tab" data-stab="behavior"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.2a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.2a1.7 1.7 0 0 0 1.5-1 1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3h.1a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.2a1.7 1.7 0 0 0 1 1.5h.1a1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9v.1a1.7 1.7 0 0 0 1.5 1h.2a2 2 0 1 1 0 4h-.2a1.7 1.7 0 0 0-1.5 1Z"/></svg>Behavior</button>
      <button class="set-tab" data-stab="desktop"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="14" rx="2"/><path d="M8 20h8M12 18v2"/><path d="M7 11h2l1.5-3 2 6 1.5-3h3"/></svg>Desktop</button>
    </div>
    <div class="set-body">
      <div class="set-content">
        <div class="pane active" data-pane="model">
          <h4>Model &amp; keys</h4>
          <p class="sub">Pick any provider. Keys are stored in Windows Credential Manager and handed only to the brain on this PC.</p>
          <div class="field"><label>Provider</label><select id="stProvider">${provOpts}</select></div>
          <div class="field"><label>Model</label><input id="stModel" type="text" value="${esc(s.model)}" autocomplete="off" spellcheck="false"></div>
          <div class="field">
            <div class="key-label"><label class="fld">API key ${provider.key_env && provider.key_saved ? '<span class="savedTag">saved</span>' : ''}</label>
              ${provider.key_env && provider.key_saved ? `<button class="linkbtn" data-act="settings-clear-key" data-env="${esc(provider.key_env)}">Remove saved key</button>` : ''}</div>
            <input id="stApiKey" type="password" placeholder="${esc(keyPlaceholder)}" autocomplete="off" spellcheck="false">
            <div class="hint" id="stKeyHint">${esc(provider.key_hint || '')}</div>
          </div>
          <div class="sec-label">Agent engine</div>
          <div class="field"><label>Runtime</label>
            <select id="stBackend">
              <option value="opencode"${s.backend === 'opencode' ? ' selected' : ''}>Smart agent engine (recommended)</option>
              <option value="native"${s.backend !== 'opencode' ? ' selected' : ''}>Legacy local planner</option>
            </select>
            <div class="hint">The agent engine plans and runs tasks with the restricted desktop tools. Its executable is detected automatically when left blank.</div>
          </div>
          <div class="field"><label>Agent engine executable</label>
            <input id="stOpencodeBin" type="text" value="${esc(s.opencode_bin || '')}" placeholder="Auto-detected, or C:\\path\\to\\opencode.exe" autocomplete="off" spellcheck="false">
          </div>
          ${switchRow('stDesktopState', 'Structured desktop state', 'Expose the target app controls to the model and follow highlighted elements', s.desktop_state)}
          ${switchRow('stTaskControl', 'Task control and journal', 'Pause, resume, revise or stop running tasks, with an action journal', s.task_control)}
        </div>
        <div class="pane" data-pane="voice">
          <h4>Voice</h4>
          <p class="sub">Push to talk streams microphone audio to the speech-to-text provider you choose.</p>
          <div class="field"><label>Speech-to-text</label><select id="stStt">${sttOpts}</select></div>
          <div class="field"><label>OpenAI key (for voice) ${s.openai_key_saved ? '<span class="savedTag">saved</span>' : ''}</label>
            <input id="stOpenAiKey" type="password" placeholder="${s.openai_key_saved ? 'Saved — leave blank to keep' : 'sk-... (only needed for OpenAI speech)'}" autocomplete="off" spellcheck="false"></div>
          <div class="field"><label>Deepgram key ${s.deepgram_key_saved ? '<span class="savedTag">saved</span>' : ''}</label>
            <input id="stDeepgramKey" type="password" placeholder="${s.deepgram_key_saved ? 'Saved — leave blank to keep' : 'only needed for Deepgram speech'}" autocomplete="off" spellcheck="false"></div>
          <div class="field"><label>Speech language</label><select id="stLang">${langSel}</select></div>
        </div>
        <div class="pane" data-pane="behavior">
          <h4>Behavior</h4>
          <p class="sub">Shortcut and window preferences.</p>
          <div class="field"><label>Talk shortcut (hold to speak)</label><input id="stHotkey" type="text" value="${esc(s.hotkey)}" autocomplete="off" spellcheck="false">
            <div class="hint">For example ctrl+alt+space, ctrl+shift+space or shift+f9.</div></div>
          <div class="sec-label">Startup &amp; window</div>
          ${switchRow('stLogin', 'Start Aivela when I sign in', 'Runs minimized in the tray at login', s.launch_at_login)}
          ${switchRow('stAlways', 'Keep the window on top', 'Stay above other windows', s.always_on_top)}
          <div class="sec-label">Modes &amp; replies</div>
          ${switchRow('stDrive', 'Allow Control PC', 'Moves your real mouse and keyboard after an explicit confirmation', s.drive_consent)}
          ${switchRow('stVoice', 'Speak replies aloud', 'Read say lines with the built-in Windows voice', s.voice_replies)}
          ${switchRow('stLiveSpeak', 'Live voice answers aloud', 'Let the Live model speak its replies', s.live_speak)}
          ${switchRow('stDraw', 'Draw on screen in Show me', 'Show pointers, circles, arrows and highlights', s.draw)}
        </div>
        <div class="pane" data-pane="desktop">
          <h4>Desktop</h4>
          <p class="sub">How Aivela behaves as a desktop assistant: what stays on screen while idle, and what it shows during a task.</p>
          <div class="sec-label">Desktop appearance</div>
          <div class="field"><label class="fld">While idle</label>
            <div class="seg radio" id="stIdleSeg">
              <button type="button" data-idle="hidden"${ds.idle_visibility === 'hidden' ? ' class="active"' : ''}>Hidden (recommended)</button>
              <button type="button" data-idle="icon"${ds.idle_visibility === 'icon' ? ' class="active"' : ''}>Tray icon</button>
            </div>
            <div class="hint">Hidden keeps nothing floating over your apps until you hold the shortcut or a task runs. A tray icon stays visible but does not take focus.</div>
          </div>
          ${switchRow('stStartBg', 'Start in the background', 'Once onboarded, Aivela starts hidden at sign-in instead of opening this window', ds.start_in_background)}
          ${switchRow('stShowScreen', 'Show on-screen highlights', 'Turning this off hides highlights only; screen sharing permission is unchanged', ds.show_screen_feedback)}
          ${switchRow('stAutoHide', 'Hide the result automatically', 'After a finished task the result card fades out after a few seconds. Errors and approvals never auto-hide', ds.auto_hide_result)}
          <div class="sec-label">Appearance &amp; motion</div>
          <div class="field"><label class="fld">Theme</label><select id="stTheme">
            <option value="system"${ds.theme === 'system' ? ' selected' : ''}>System</option>
            <option value="light"${ds.theme === 'light' ? ' selected' : ''}>Light</option>
            <option value="dark"${ds.theme === 'dark' ? ' selected' : ''}>Dark</option>
          </select>
          <div class="hint">System follows the Windows app theme. The toggle in the side rail changes this setting.</div></div>
          ${switchRow('stReduced', 'Reduce motion', 'Turn off pulsing and sliding animations', ds.reduced_motion)}
          <div class="sec-label">Accessibility</div>
          <div class="hint" style="margin-top:6px">Status and result text use the contrast of the chosen theme.</div>
        </div>
      </div>
      <div class="set-foot">
        <button class="btn ghost" id="stClose">Back</button>
        <button class="btn primary" id="stSave">Save changes</button>
      </div>
    </div>
  </div>`;
  const m = $('settingsMount');
  m.innerHTML = html;
  m.querySelectorAll('.set-tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      m.querySelectorAll('.set-tab').forEach((t) => t.classList.toggle('active', t === tab));
      m.querySelectorAll('.pane').forEach((p) => p.classList.toggle('active', p.dataset.pane === tab.dataset.stab));
    });
  });
  $('stProvider').addEventListener('change', () => {
    const p = S.providers.find((x) => x.id === $('stProvider').value);
    if (!p) return;
    $('stModel').value = p.scripted ? 'demo' : p.default_model;
    $('stKeyHint').textContent = p.key_hint || '';
    $('stApiKey').value = '';
    $('stApiKey').placeholder = p.key_saved ? 'Saved — leave blank to keep' : (p.name ? 'Paste your ' + p.name + ' API key' : 'Enter API key');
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
  $('stClose').addEventListener('click', closeSettings);
  $('stSave').addEventListener('click', () => {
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
      reduced_motion: $('stReduced') ? $('stReduced').checked : ds.reduced_motion,
    });
    setThemeMode($('stTheme') ? $('stTheme').value : ds.theme);
    closeSettings();
  });
}
function closeSettings() {
  settingsMounted = false;
  $('settingsMount').innerHTML = '';
  view = 'home';
  renderWorkspace();
}

const STT_LABELS = {
  off: 'Off',
  deepseek: 'DeepSeek — ASR (same API key)',
  openai: 'OpenAI — gpt-4o-mini-transcribe',
  deepgram: 'Deepgram — nova-3',
  fake: 'Fake transcript (offline, testing)',
};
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
