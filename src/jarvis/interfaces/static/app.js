const chat = document.getElementById('chat');
const input = document.getElementById('input');
const send = document.getElementById('send');
let busy = false;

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
  el.className = cls; el.innerHTML = html;
  chat.appendChild(el);
  chat.scrollTop = chat.scrollHeight;
  return el;
}
function hideWelcome() { document.getElementById('welcome')?.remove(); }
const addMsg = (who, text, isMd) => {
  hideWelcome();
  const ava = who === 'user' ? '<div class="ava me">Я</div>' : '<div class="ava bot">🤖</div>';
  push(ava + '<div class="bubble">' + (isMd ? md(text) : esc(text)) + '</div>',
       'msg-row ' + (who === 'user' ? 'user' : 'bot-row'));
};
const addEvent = (html) => push(html, 'event');
const dots = () => { hideWelcome(); push('<i></i><i></i><i></i>', 'dots'); };

const addConfirm = (c) => {
  hideWelcome();
  const card = push(
    '<h3>⚠️ Подтвердите: ' + esc(c.tool) + '</h3>'
    + '<div class="why">' + esc(c.reason) + '</div>'
    + '<pre>' + esc(JSON.stringify(c.args, null, 2)) + '</pre>'
    + '<div class="btns"><button class="yes">✅ Выполнить</button><button class="no">❌ Отмена</button></div>',
    'confirm'
  );
  const decide = async (approved) => {
    await fetch('/api/confirm', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id: c.id, approved})});
    card.classList.add('done');
    card.querySelector('.btns').outerHTML = '<div class="verdict">'
      + (approved ? '✅ Выполнено' : '❌ Отклонено') + '</div>';
  };
  card.querySelector('.yes').onclick = () => decide(true);
  card.querySelector('.no').onclick = () => decide(false);
};

const es = new EventSource('/api/events');
es.onopen = () => {
  document.getElementById('conn').textContent = 'подключено ✅';
  // После переподключения восстанавливаем индикатор, если генерация идёт.
  fetch('/api/status').then(r => r.json()).then(s => {
    if (s.busy && !chat.querySelector('.dots')) dots();
  });
};
es.onerror = () => document.getElementById('conn').textContent = 'переподключение…';
es.onmessage = (e) => {
  const ev = JSON.parse(e.data);
  if (ev.type === 'thinking') { chat.querySelector('.dots')?.remove(); dots(); }
  else if (ev.type === 'answer') {
    chat.querySelector('.dots')?.remove();
    addMsg('bot', ev.text, true);
    setBusy(false);
  }
  else if (ev.type === 'tool_start') addEvent('⚙ ' + esc(ev.tool) + '…');
  else if (ev.type === 'tool_done') addEvent('<span class="ok">✓ ' + esc(ev.tool) + ' · ' + ev.seconds + ' с</span>');
  else if (ev.type === 'tool_error') addEvent('<span class="bad">✗ ' + esc(ev.tool) + ': ' + esc(ev.error || '') + '</span>');
  else if (ev.type === 'tool_denied') addEvent('<span class="bad">✗ ' + esc(ev.tool) + ' — отклонено</span>');
  else if (ev.type === 'confirm') addConfirm(ev);
  else if (ev.type === 'reset') { hideWelcome(); push('🧹 Контекст диалога очищен', 'event'); }
  else if (ev.type === 'model_changed') addEvent('🔀 Модель переключена: <b>' + esc(ev.model) + '</b>');
  else if (ev.type === 'stopped') {
    chat.querySelector('.dots')?.remove();
    addEvent('⏹ Остановлено');
    setBusy(false);
    if (pendingSend) { pendingSend = false; if (input.value.trim()) submit(); }
  }
};

function refreshStatus() {
  fetch('/api/status').then(r => r.json()).then(s => {
    document.getElementById('st-model').textContent = s.model || '—';
    document.getElementById('st-tools').textContent = s.tools;
    const mark = (id, on, label) => {
      const el = document.getElementById(id);
      el.textContent = on ? label : 'нет';
      el.className = on ? 'on' : 'off';
    };
    mark('st-google', s.google, 'OAuth ✅');
    mark('st-tg', s.telegram, 'подключён ✅');
    mark('st-sched', s.scheduler, 'работает ✅');
  });
}
refreshStatus();

// Ввод НЕ блокируется во время генерации: можно писать следующий вопрос.
// Кнопка ➤ превращается в ⏹ (остановить). Enter во время генерации =
// остановить текущий ответ и сразу отправить новый.
let pendingSend = false;
function setBusy(v) {
  busy = v;
  send.textContent = v ? '⏹' : '➤';
  send.classList.toggle('stop', v);
  input.focus();
}
async function doStop() { await fetch('/api/stop', {method: 'POST'}); }
async function submit() {
  const text = input.value.trim();
  if (!text) return;
  if (busy) { pendingSend = true; doStop(); return; }
  addMsg('user', text, false);
  input.value = '';
  setBusy(true);
  const r = await fetch('/api/chat', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({text})});
  if (r.status === 400) { addEvent('Пустой запрос'); setBusy(false); }
}
send.onclick = () => { if (busy) doStop(); else submit(); };
input.addEventListener('keydown', e => { if (e.key === 'Enter') submit(); });

document.getElementById('reset').onclick = async () => { await fetch('/api/reset', {method: 'POST'}); };
document.getElementById('unread').onclick = () => { input.value = 'Что нового на почте?'; submit(); };
document.getElementById('brief').onclick = () => { input.value = 'Сделай краткий обзор: что на почте и что запланировано?'; submit(); };
document.querySelectorAll('.chip').forEach(ch => ch.onclick = () => {
  input.value = ch.textContent.replace(/^[^ ]+ /, '');
  submit();
});

/* ---------- голосовой ввод ---------- */
let media = null, processor = null, chunks = [], recording = false;
const micBtn = document.getElementById('mic');

function encodeWav(samples, rate) {
  const buf = new ArrayBuffer(44 + samples.length * 2);
  const v = new DataView(buf);
  const wstr = (off, s) => { for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i)); };
  wstr(0, 'RIFF'); v.setUint32(4, 36 + samples.length * 2, true); wstr(8, 'WAVE');
  wstr(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  wstr(36, 'data'); v.setUint32(40, samples.length * 2, true);
  let off = 44;
  for (let i = 0; i < samples.length; i++, off += 2) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    v.setInt16(off, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
  }
  return new Uint8Array(buf);
}
async function startRec() {
  const stream = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: true}});
  const ctx = new AudioContext({sampleRate: 48000});
  const src = ctx.createMediaStreamSource(stream);
  processor = ctx.createScriptProcessor(4096, 1, 1);
  chunks = [];
  processor.onaudioprocess = (e) => { if (recording) chunks.push(new Float32Array(e.inputBuffer.getChannelData(0))); };
  src.connect(processor); processor.connect(ctx.destination);
  media = {stream, ctx};
  recording = true;
  micBtn.classList.add('rec');
  addEvent('🎙 Слушаю… (нажми ещё раз, чтобы закончить)');
}
async function stopRec() {
  recording = false;
  micBtn.classList.remove('rec');
  const rate = media.ctx.sampleRate;
  media.stream.getTracks().forEach(t => t.stop());
  media.ctx.close();
  let merged = new Float32Array(chunks.reduce((a, c) => a + c.length, 0));
  let off = 0;
  for (const c of chunks) { merged.set(c, off); off += c.length; }
  const ratio = Math.max(1, Math.round(rate / 16000));
  const small = new Float32Array(Math.floor(merged.length / ratio));
  for (let i = 0; i < small.length; i++) small[i] = merged[i * ratio];
  addEvent('Распознаю речь…');
  const r = await fetch('/api/voice', {method: 'POST', body: encodeWav(small, 16000)});
  const data = await r.json();
  if (data.status !== 'ok' || !data.text) {
    addEvent('<span class="bad">Речь не распознана' + (data.message ? ': ' + esc(data.message) : '') + '</span>');
    return;
  }
  addEvent('🎤 ' + esc(data.text));
  input.value = data.text;
  const s = await (await fetch('/api/settings')).json();
  if (s.voice_autosend) submit(); else input.focus();
}
micBtn.onclick = async () => {
  if (busy) return;
  if (!recording) { try { await startRec(); } catch { addEvent('<span class="bad">Нет доступа к микрофону</span>'); } }
  else await stopRec();
};

/* ---------- настройки ---------- */
const modal = document.getElementById('modal');
document.getElementById('settings-btn').onclick = async () => {
  const s = await (await fetch('/api/settings')).json();
  document.getElementById('set-tts').checked = !!s.tts_enabled;
  document.getElementById('set-rate').value = s.tts_rate;
  document.getElementById('rate-val').textContent = s.tts_rate;
  document.getElementById('set-autosend').checked = !!s.voice_autosend;
  document.getElementById('m-note').textContent = '';
  // Пресеты моделей
  const data = await (await fetch('/api/model')).json();
  const sel = document.getElementById('m-preset');
  sel.innerHTML = '';
  data.presets.forEach(p => {
    const opt = document.createElement('option');
    opt.value = p.id; opt.textContent = p.name;
    opt.dataset.url = p.base_url; opt.dataset.models = JSON.stringify(p.models); opt.dataset.hint = p.key_hint;
    sel.appendChild(opt);
  });
  document.getElementById('m-url').value = data.current.base_url || '';
  document.getElementById('m-model').value = data.current.model || '';
  document.getElementById('m-key').value = '';
  syncPresetHint();
  modal.classList.remove('hidden');
};
function syncPresetHint() {
  const opt = document.getElementById('m-preset').selectedOptions[0];
  if (!opt) return;
  const models = JSON.parse(opt.dataset.models || '[]');
  document.getElementById('m-hint').textContent = opt.dataset.hint || '';
  const dl = document.getElementById('m-models');
  dl.innerHTML = models.map(m => '<option value="' + m + '">').join('');
}
document.getElementById('m-preset').onchange = () => {
  const opt = document.getElementById('m-preset').selectedOptions[0];
  if (opt) {
    document.getElementById('m-url').value = opt.dataset.url;
    const models = JSON.parse(opt.dataset.models || '[]');
    if (models.length) document.getElementById('m-model').value = models[0];
  }
  syncPresetHint();
};
document.getElementById('m-apply').onclick = async () => {
  const note = document.getElementById('m-note');
  note.className = 'ok-note'; note.textContent = 'Проверяю эндпоинт…';
  const r = await fetch('/api/model', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      base_url: document.getElementById('m-url').value.trim(),
      model: document.getElementById('m-model').value.trim(),
      api_key: document.getElementById('m-key').value.trim(),
    })});
  const data = await r.json();
  if (data.status !== 'ok') { note.className = 'why'; note.textContent = '❌ ' + (data.message || 'ошибка'); return; }
  note.className = 'ok-note';
  note.textContent = '✅ Модель переключена: ' + data.model + ' (сохранено для будущих запусков)';
  refreshStatus();
};
document.getElementById('set-rate').oninput = (e) => {
  document.getElementById('rate-val').textContent = e.target.value;
};
document.getElementById('set-close').onclick = () => modal.classList.add('hidden');
document.getElementById('set-save').onclick = async () => {
  const payload = {
    tts_enabled: document.getElementById('set-tts').checked,
    tts_rate: parseInt(document.getElementById('set-rate').value, 10),
    voice_autosend: document.getElementById('set-autosend').checked,
  };
  await fetch('/api/settings', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload)});
  document.getElementById('set-save').textContent = '✅ Сохранено';
  setTimeout(() => { document.getElementById('set-save').textContent = 'Сохранить голос'; }, 900);
};
modal.addEventListener('click', (e) => { if (e.target === modal) modal.classList.add('hidden'); });

setBusy(false);
