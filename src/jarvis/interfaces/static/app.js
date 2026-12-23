const $ = (id) => document.getElementById(id);
const paths = {
  plus: 'M12 4v16M4 12h16',
  mail: 'M3 5h18v14H3z M3 6l9 7 9-7',
  sun: 'M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2',
  gear: 'M3 6h4m4 0h10M7 4h4v4H7zM3 17h10m4 0h4M13 15h4v4h-4z',
  cube: 'M12 2l9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',
  note: 'M5 3h14v18H5zM9 8h6m-6 4h6m-6 4h3',
  star: 'M12 2Q13 11 22 12Q13 13 12 22Q11 13 2 12Q11 11 12 2Z',
  mic: 'M9 6a3 3 0 0 1 6 0v5a3 3 0 0 1-6 0zM5 10v1a7 7 0 0 0 14 0v-1M12 18v4',
  close: 'M5 5l14 14M5 19L19 5',
  refresh: 'M20 10a8 8 0 1 0 0 5M20 4v6h-6',
  send: 'M12 21V4m-7 7 7-7 7 7',
  stop: 'M6 6h12v12H6z',
};
function icon(name) {
  return (
    '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="' +
    paths[name] +
    '"/></svg>'
  );
}
document
  .querySelectorAll('[data-icon]')
  .forEach((b) => b.insertAdjacentHTML('afterbegin', icon(b.dataset.icon)));
for (let i = -47; i <= 47; i++) {
  const h =
    1 +
    Math.exp((-i * i) / 440) *
      (9 + 35 * Math.cos(i * 0.19) ** 2) *
      (0.62 + 0.38 * Math.cos(i * 1.7));
  const bar = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  bar.setAttribute('d', 'M' + (240 + i * 5) + ' ' + (54 - h) + 'v' + 2 * h);
  bar.style.animationDelay = i * 0.12 - 6 + 's';
  bar.style.opacity = 1 - Math.abs(i) / 58;
  $('wave').append(bar);
}
const chat = $('chat'),
  input = $('input'),
  send = $('send'),
  modal = $('modal');
let busy = false,
  pendingSend = false;
async function api(url, body) {
  const response = await fetch(
    '/api/' + url,
    body === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        },
  );
  const data = await response.json();
  if (!response.ok) throw new Error(data.message || 'Не удалось выполнить запрос');
  return data;
}
function esc(s) {
  const d = document.createElement('div');
  d.textContent = s ?? '';
  return d.innerHTML;
}
function md(text) {
  let html = esc(text);
  html = html.replace(/`([^`\n]+)`/g, '<code>$1</code>');
  html = html.replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>');
  return html;
}
function push(html, cls) {
  const el = document.createElement('div');
  el.className = cls;
  el.innerHTML = html;
  chat.appendChild(el);
  chat.scrollTop = chat.scrollHeight;
  return el;
}
function hideWelcome() {
  $('welcome').hidden = true;
}
const addMsg = (who, text, isMd) => {
  hideWelcome();
  push(
    '<div class="bubble">' + (isMd ? md(text) : esc(text)) + '</div>',
    'msg-row ' + (who === 'user' ? 'user' : 'bot-row'),
  );
};
const addEvent = (html) => push(html, 'event');
const dots = () => {
  hideWelcome();
  if (!chat.querySelector('.dots')) push('Думаю…', 'dots');
};
function finishCard(card, text) {
  if (card) card.querySelector('.btns').textContent = text;
}
function addConfirm(c) {
  hideWelcome();
  const card = push(
    '<h3>Разрешить действие? · ' +
      esc(c.tool) +
      '</h3>' +
      esc(c.reason) +
      '<pre>' +
      esc(JSON.stringify(c.args, null, 2)) +
      '</pre><div class="btns"><button class="yes">Разрешить</button><button class="no">Отклонить</button></div>',
    'confirm',
  );
  card.id = 'confirm-' + c.id;
  card.querySelectorAll('button').forEach(
    (b) =>
      (b.onclick = async () => {
        const approved = b.className === 'yes';
        const buttons = card.querySelectorAll('button');
        buttons.forEach((el) => (el.disabled = true));
        try {
          const result = await api('confirm', { id: c.id, approved });
          finishCard(
            card,
            result.status === 'stale' ? 'Запрос закрыт' : approved ? 'Разрешено' : 'Отклонено',
          );
        } catch {
          buttons.forEach((el) => (el.disabled = false));
          addEvent('Нет связи. Повторите выбор.');
        }
      }),
  );
}
async function refreshStatus() {
  const s = await api('status');
  $('st-model').textContent = s.model || 'Выбрать модель';
  $('st-tools').textContent = s.tools;
  document.querySelectorAll('[data-service]').forEach((el) => {
    const on = !!s[el.dataset.service];
    el.textContent = el.title = on ? 'Подключено' : 'Отключено';
    el.classList.toggle('on', on);
  });
}
function applySettings(s) {
  document.body.classList.toggle('reduced', s.reduced_motion);
  document.body.style.setProperty('--size', s.font_size + 'px');
}
function setBusy(v) {
  busy = v;
  send.innerHTML = icon(v ? 'stop' : 'send');
  send.title = v ? 'Остановить' : 'Отправить';
  send.setAttribute('aria-label', send.title);
  send.classList.toggle('stop', v);
  $('reset').disabled = v;
  showSpeech(speechState);
  if (!v) chat.querySelector('.dots')?.remove();
}
const es = new EventSource('/api/events');
es.onopen = async () => {
  $('conn').textContent = 'Подключено';
  const status = await api('status');
  setBusy(status.busy);
  if (busy) dots();
  refreshStatus();
  applySettings(await api('settings'));
  showSpeech(await api('speech'));
};
es.onerror = () => ($('conn').textContent = 'Переподключение…');
es.onmessage = (e) => {
  const ev = JSON.parse(e.data);
  switch (ev.type) {
    case 'thinking':
      setBusy(true);
      dots();
      break;
    case 'tool_start':
      addEvent(esc(ev.tool) + '…');
      break;
    case 'tool_done':
      addEvent('<span class="ok">✓ ' + esc(ev.tool) + ' · ' + esc(ev.seconds) + ' с</span>');
      break;
    case 'tool_error':
      addEvent('<span class="bad">' + esc(ev.tool) + ' · ' + esc(ev.error) + '</span>');
      break;
    case 'tool_denied':
      addEvent(esc(ev.tool) + ' · отклонено');
      break;
    case 'confirm':
      addConfirm(ev);
      break;
    case 'confirm_expired':
      finishCard($('confirm-' + ev.id), 'Время истекло');
      break;
    case 'reset':
      chat.querySelectorAll(':scope > :not(#welcome)').forEach((el) => el.remove());
      $('welcome').hidden = false;
      break;
    case 'speech':
      showSpeech(ev);
      break;
    case 'settings':
      applySettings(ev.settings);
      break;
    case 'model_changed':
      refreshStatus();
      break;
    case 'answer':
    case 'stopped':
      setBusy(false);
      if (ev.type === 'answer') addMsg('bot', ev.text, true);
      else addEvent('Остановлено');
      chat
        .querySelectorAll('.btns button:first-child')
        .forEach((b) => finishCard(b.closest('.confirm'), 'Запрос закрыт'));
      if (pendingSend) {
        pendingSend = false;
        submit();
      }
  }
};
function draft(text) {
  input.value = text;
  input.oninput();
  input.focus();
}
input.oninput = () => {
  input.style.height = 'auto';
  input.style.height = input.scrollHeight + 'px';
};
async function doStop() {
  try {
    if ((await api('stop', {})).status === 'idle') {
      setBusy(false);
      if (pendingSend) {
        pendingSend = false;
        submit();
      }
    }
  } catch {
    pendingSend = false;
    addEvent('Не удалось остановить ответ');
  }
}
async function submit() {
  const text = input.value.trim();
  if (!text || recording) return;
  if (es.readyState !== EventSource.OPEN) {
    $('voice').textContent = 'Дождитесь подключения';
    return;
  }
  if (busy) {
    pendingSend = true;
    return doStop();
  }
  $('voice').textContent = '';
  addMsg('user', text, false);
  draft('');
  setBusy(true);
  try {
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
    if (!res.ok) throw Error();
  } catch {
    setBusy(false);
    addEvent('Не удалось отправить сообщение');
    if (!input.value) draft(text);
  }
}
send.onclick = () => (busy ? doStop() : submit());
input.onkeydown = (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    submit();
  }
};
$('reset').onclick = () => api('reset', {}).catch(() => addEvent('Не удалось начать диалог'));
document.querySelectorAll('[data-draft],[data-prompt]').forEach(
  (b) =>
    (b.onclick = () => {
      draft(b.dataset.draft || b.dataset.prompt);
      if (b.dataset.prompt && !busy) submit();
    }),
);
/* ---------- голосовой ввод ---------- */
let media = null,
  processor = null,
  chunks = [],
  recording = false;
const micBtn = document.getElementById('mic');

function encodeWav(samples, rate) {
  const buf = new ArrayBuffer(44 + samples.length * 2);
  const v = new DataView(buf);
  const wstr = (off, s) => {
    for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i));
  };
  wstr(0, 'RIFF');
  v.setUint32(4, 36 + samples.length * 2, true);
  wstr(8, 'WAVE');
  wstr(12, 'fmt ');
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true);
  v.setUint16(22, 1, true);
  v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  wstr(36, 'data');
  v.setUint32(40, samples.length * 2, true);
  let off = 44;
  for (let i = 0; i < samples.length; i++, off += 2) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    v.setInt16(off, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Uint8Array(buf);
}
async function startRec() {
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true },
  });
  media = { stream };
  const ctx = new AudioContext({ sampleRate: 48000 });
  media.ctx = ctx;
  await ctx.resume();
  const src = ctx.createMediaStreamSource(stream);
  processor = ctx.createScriptProcessor(4096, 1, 1);
  chunks = [];
  processor.onaudioprocess = (e) => {
    if (recording) chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
  };
  src.connect(processor);
  processor.connect(ctx.destination);

  recording = true;
  micBtn.classList.add('rec');
  $('voice').textContent = 'Слушаю… Нажмите на микрофон ещё раз, чтобы закончить';
}
async function stopRec() {
  recording = false;
  micBtn.classList.remove('rec');
  const rate = media.ctx.sampleRate;
  media.stream.getTracks().forEach((t) => t.stop());
  media.ctx.close();
  processor.disconnect();
  if (!chunks.length) {
    $('voice').textContent = 'Запись слишком короткая. Попробуйте ещё раз.';
    return;
  }
  let merged = new Float32Array(chunks.reduce((a, c) => a + c.length, 0));
  let off = 0;
  for (const c of chunks) {
    merged.set(c, off);
    off += c.length;
  }
  chunks = [];
  const ratio = Math.max(1, Math.round(rate / 16000));
  const small = new Float32Array(Math.floor(merged.length / ratio));
  for (let i = 0; i < small.length; i++) small[i] = merged[i * ratio];
  $('voice').textContent = 'Распознаю речь…';
  const r = await fetch('/api/voice', { method: 'POST', body: encodeWav(small, 16000) });
  const data = await r.json();
  if (!r.ok || !data.text) {
    $('voice').textContent = 'Речь не распознана. Попробуйте ещё раз.';
    return;
  }
  $('voice').textContent = '';
  draft(data.text);
  if ((await api('settings')).voice_autosend && !busy) submit();
}
micBtn.onclick = async () => {
  if (busy && !recording) return;
  micBtn.disabled = true;
  const stopping = recording;
  document.body.classList.remove('listening');
  try {
    if (stopping) await stopRec();
    else if (await stopSpeech()) await startRec();
  } catch {
    media?.stream.getTracks().forEach((t) => t.stop());
    if (media?.ctx?.state === 'running') media.ctx.close();
    $('voice').textContent = stopping
      ? 'Не удалось распознать речь'
      : 'Проверьте доступ к микрофону';
  } finally {
    micBtn.disabled = false;
    showSpeech(speechState);
    document.body.classList.toggle('listening', recording);
    micBtn.title = recording ? 'Завершить запись' : 'Включить микрофон';
    micBtn.setAttribute('aria-label', micBtn.title);
  }
};
// The server owns one speaker. Other windows receive its state over the event stream.
let speechState = { state: 'idle' };
let voicesInstalled = false;
let voiceReady = false;
function showSpeech(status) {
  speechState = status;
  const active = ['preparing', 'speaking'].includes(status.state);
  const speaking = status.state === 'speaking';
  const preview = active && status.preview;
  const warning =
    status.state === 'error' ? 'Не удалось озвучить текст. Проверьте устройство вывода звука.' : '';
  $('playback').hidden = !active && !(warning && !status.preview);
  $('speech-stop').hidden = !active;
  $('playback-label').textContent =
    warning ||
    (!speaking ? 'Готовлю голос…' : status.fallback ? 'Голос Windows' : 'Джарвис говорит');
  $('playback').classList.toggle('speaking', speaking);
  $('preview').classList.toggle('active', active);
  $('preview').classList.toggle('speaking', speaking);
  $('preview').disabled = !voiceReady || (!active && (busy || recording || micBtn.disabled));
  $('preview-label').textContent = active
    ? preview && !speaking
      ? 'Отменить подготовку'
      : 'Остановить озвучку'
    : 'Послушать на двух языках';
  $('speech-note').textContent =
    warning || (status.fallback ? 'Используется системный голос.' : '');
}
async function stopSpeech() {
  try {
    await api('speech/stop', {});
    return true;
  } catch {
    $('voice').textContent = 'Не удалось остановить озвучку';
    return false;
  }
}
$('speech-stop').onclick = stopSpeech;
$('preview').onclick = async () => {
  if (['preparing', 'speaking'].includes(speechState.state)) return stopSpeech();
  $('preview').disabled = true;
  try {
    await api('speech/preview', {
      tts_voice: $('set-voice').value,
      tts_rate: Number($('set-rate').value),
    });
  } catch (e) {
    $('speech-note').textContent = e.message;
  } finally {
    $('preview').disabled = false;
  }
};
function voiceDescription() {
  $('speech-description').textContent =
    $('set-voice').value === 'calm' && !voicesInstalled
      ? 'Нейроголоса не установлены. Будут использованы голоса Windows.'
      : 'Автовыбор языка · Русский и английский · Офлайн';
}
$('set-voice').onchange = voiceDescription;
function endPreview() {
  if (speechState.preview && speechState.state !== 'error') stopSpeech();
}
function note(message = '', error = false) {
  $('m-note').textContent = message;
  $('m-note').classList.toggle('bad', error);
}
function page(name) {
  if (name !== 'voice-settings') endPreview();
  document.querySelectorAll('[data-page]').forEach((b) => {
    const active = b.dataset.page === name;
    $(b.dataset.page).hidden = !active;
    b.setAttribute('aria-pressed', active);
  });
  $('set-save').hidden = !['voice-settings', 'appearance'].includes(name);
  note();
}
document.querySelectorAll('[data-page]').forEach((b) => (b.onclick = () => page(b.dataset.page)));
let presets = [],
  current = {};
function hint() {
  const url = $('m-url').value.trim().replace(/\/+$/, '');
  const preset = presets.find((p) => p.base_url === url);
  $('m-preset').value = preset?.id || '';
  $('m-hint').textContent = preset?.key_hint || 'Укажите адрес совместимого API и название модели.';
  $('m-models').replaceChildren(...(preset?.models || []).map((m) => new Option(m, m)));
  $('m-key').placeholder =
    current.has_key && url === current.base_url
      ? 'Оставьте пустым, чтобы сохранить ключ'
      : 'Ключ для этого адреса';
}
$('m-preset').onchange = () => {
  const p = presets.find((p) => p.id === $('m-preset').value);
  $('m-url').value = p?.base_url || '';
  $('m-model').value = p?.models[0] || '';
  $('m-key').value = '';
  hint();
};
$('m-url').oninput = () => {
  $('m-key').value = '';
  hint();
};
$('set-rate').oninput = () => {
  const speed = (Number($('set-rate').value) / 185).toFixed(2).replace('.', ',') + '×';
  $('rate-val').value = speed;
  $('set-rate').setAttribute('aria-valuetext', speed);
};
$('settings-btn').onclick = $('model-btn').onclick = async () => {
  page('model');
  modal.showModal();
  note('Загрузка…');
  voiceReady = false;
  $('preview').disabled = true;
  $('set-save').disabled = $('m-apply').disabled = true;
  try {
    const [s, data, speech] = await Promise.all([
      api('settings'),
      api('model'),
      api('speech'),
      refreshStatus(),
    ]);
    $('set-voice').value = s.tts_voice;
    voicesInstalled = speech.installed;
    voiceReady = true;
    voiceDescription();
    showSpeech(speech);
    $('set-tts').checked = s.tts_enabled;
    $('set-autosend').checked = s.voice_autosend;
    $('set-rate').value = s.tts_rate;
    $('set-rate').oninput();
    $('size').value = s.font_size;
    $('motion').checked = s.reduced_motion;
    ({ presets, current } = data);
    $('m-preset').replaceChildren(
      ...presets.map((p) => new Option(p.name, p.id)),
      new Option('Свой сервер', ''),
    );
    $('m-url').value = current.base_url;
    $('m-model').value = current.model;
    hint();
    note();
    $('set-save').disabled = $('m-apply').disabled = false;
  } catch {
    note('Не удалось загрузить настройки', true);
  }
};
$('refresh').onclick = () =>
  refreshStatus()
    .then(() => note('Статус обновлён'))
    .catch(() => note('Нет связи', true));
$('m-apply').onclick = async () => {
  $('m-apply').disabled = true;
  note('Проверяю подключение…');
  try {
    const payload = {
      base_url: $('m-url').value.trim(),
      model: $('m-model').value.trim(),
      api_key: $('m-key').value.trim(),
    };
    const result = await api('model', payload);
    $('m-key').value = '';
    current = (await api('model')).current;
    hint();
    note('Подключена модель ' + result.model);
  } catch (e) {
    note(e.message, true);
  } finally {
    $('m-apply').disabled = false;
  }
};
$('set-save').onclick = async () => {
  try {
    const result = await api('settings', {
      tts_enabled: $('set-tts').checked,
      tts_voice: $('set-voice').value,
      tts_rate: Number($('set-rate').value),
      voice_autosend: $('set-autosend').checked,
      font_size: Number($('size').value),
      reduced_motion: $('motion').checked,
    });
    applySettings(result.settings);
    note('Настройки сохранены');
  } catch {
    note('Не удалось сохранить настройки', true);
  }
};
$('set-close').onclick = () => modal.close();
modal.onclose = () => {
  endPreview();
  $('m-key').value = '';
  input.focus();
};
modal.onclick = (e) => {
  const r = modal.getBoundingClientRect();
  if (
    e.target === modal &&
    (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom)
  )
    modal.close();
};
setBusy(false);
input.focus();
