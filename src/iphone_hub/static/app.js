if (new URLSearchParams(location.search).has('token')) history.replaceState(null, '', location.pathname);
function setupField(id) { return document.getElementById('setup-' + id); }
async function syncSettings(save) {
  const fields = setupField('fields'), note = setupField('result'), badge = setupField('status');
  fields.disabled = true;
  note.textContent = '';
  const options = {redirect:'error', mode:'same-origin'};
  const gridFields = {'grid-url':'openai_grid_base_url', 'grid-model':'openai_grid_model'};
  if (save) {
    const body = {vision_backend:setupField('backend').value, serial_port:setupField('port').value};
    if (setupField('decisions').value) body.decisions_provider = setupField('decisions').value;
    for (const [id, name] of Object.entries(gridFields)) {
      const input = setupField(id);
      if (input.value.trim() !== input.defaultValue) body[name] = input.value.trim();
    }
    const gridKey = setupField('grid-key').value.trim();
    if (gridKey) body.openai_grid_api_key = gridKey;
    for (const provider of ['gemini', 'openai', 'jev']) {
      const key = setupField(provider).value.trim();
      if (key) body[provider + '_api_key'] = key;
    }
    Object.assign(options, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
  }
  try {
    const r = await fetch('/api/settings', options);
    if (!r.ok) {
      note.textContent = r.status === 409 ? '只读任务进行中，结束后再保存。' :
        r.status === 403 ? '请在主机上通过回环地址访问。' : '配置请求失败，请检查输入和服务状态。';
      return;
    }
    const d = await r.json();
    setupField('backend').value = d.vision_backend;
    setupField('port').value = d.serial_port;
    setupField('decisions').value = d.decisions_provider || '';
    for (const [id, name] of Object.entries(gridFields)) {
      const input = setupField(id);
      input.value = input.defaultValue = d[name] || '';
    }
    setupField('grid-key').value = '';
    setupField('jev').value = setupField('gemini').value = setupField('openai').value = '';
    const ocr = ['openai_ocr', 'gemini_ocr'].includes(d.vision_backend);
    const configured = d.vision_backend === 'openai_grid' ? (d.openai_grid_key_configured ?? d.openai_key_configured)
      : d.vision_backend === 'openai_ocr' ? d.openai_key_configured : d.gemini_key_configured;
    badge.className = configured ? 'badge ok' : 'badge warn';
    badge.textContent = d.vision_backend + (configured ? ' · 已配置' : ' · 缺少 Key');
    note.textContent = (save ? '已保存。' : '') + (ocr && !d.ocr_installed ? '请安装 OCR。' : '') +
      (d.restart_required ? '设备配置已更改，请重启相关服务。' : '');
    if (save && d.cleared_keys?.length) {
      note.textContent += '端点已更改，旧 Key 已清除（' + d.cleared_keys.join('、') + '）。';
      if (d.cleared_keys.some(key => !d[key.replace('_api_key', '_key_configured')])) {
        note.textContent += '请填写新 Key。';
      }
    }
    fields.disabled = false;
  } catch {
    note.textContent = '无法确认配置，请刷新页面。';
  } finally {
    if (save) fields.disabled = false;
    else if (fields.disabled) badge.textContent = '不可用';
  }
}
setupField('save').addEventListener('click', () => syncSettings(true));
syncSettings(false);

let img = document.getElementById('screen');
const bAp = document.getElementById('b-airplay');
const stage = document.getElementById('stage');
const offline = document.getElementById('offline');
const hud = document.getElementById('coord-hud');
const logBox = document.getElementById('log-box');
const callLog = document.getElementById('call-log');
let downInfo = null;
let previewExpiry;
let gestureUntil = 0;

function retirePreview(reason) {
  ++kvm.revision;
  if (kvm.frame) URL.revokeObjectURL(kvm.frame.url);
  kvm.frame = null;
  kvmSend.disabled = true;
  clearTimeout(previewExpiry);
  downInfo = null;
  gestureUntil = 0;
  hud.textContent = 'x: — y: —';
  bAp.className = 'badge err';
  bAp.textContent = 'AirPlay: ' + reason;
  document.getElementById('ap-help').textContent = reason;
  offline.style.display = 'block';
  if (!img.hasAttribute('src')) return;
  const old = img;
  old.style.display = 'none';
  old.removeAttribute('src');
  img = old.cloneNode(false);
  old.replaceWith(img);
}

// Both views share the same ticket lifecycle. Switching views fences late responses.
// The ticket is only ever paired with its own decoded, displayed JPEG.
const byId = id => document.getElementById(id);
const consoleText = byId('type-input');
const kvmToggle = byId('kvm-toggle'), kvmHome = byId('kvm-home');
const operatorBox = byId('kvm-operator'), operatorKey = byId('kvm-secret'), rearm = byId('kvm-rearm');
const kvmSend = byId('kvm-send'), kvmText = byId('kvm-text'), kvmNote = byId('kvm-note');
const validToken = value => typeof value === 'string' && /^[0-9a-f]{32}$/.test(value);
let kvm = {console:true, revision:0}, framePending = false, composing = false, statusExpiry;
// The grant lives only in this page. Never send it on redirects, to the log, or to storage.
let callWriter = null;
const writerHeaders = () => callWriter ? {'X-Writer-Token':callWriter} : {};
function checkGrant(d, sent) {
  if (callWriter === sent && (!d.writer?.held_by_client || d.writer.scope !== 'call')) callWriter = null;
}
const confirmKey = byId('confirm-device-key');
const localOperator = ['127.0.0.1', 'localhost', '[::1]'].includes(location.hostname);
confirmKey.disabled = byId('confirm-device').disabled = operatorKey.disabled = !localOperator;
byId('confirm-device').addEventListener('click', async () => {
  const s = kvm, frame = s.frame, key = confirmKey.value, note = byId('confirm-note');
  confirmKey.value = '';
  if (!localOperator || !key || downInfo || !canInput(frame)) {
    note.textContent = '请先取得可操作的新画面并输入主机密钥。';
    return;
  }
  s.writing = true;
  retirePreview('正在核对设备');
  try {
    const d = await postKvm('confirm-device', {control_epoch:s.epoch, frame_id:frame.id, operator_token:key});
    note.textContent = d.ok && d.device_association?.operator_confirmed ? '已确认当前连接。' : '请检查本机密钥及三项连接。';
  } catch {
    note.textContent = '未收到确认，请检查设备状态。';
  } finally {
    s.writing = false;
    if (kvm === s) await pollStatus();
  }
});

let readOnly = false;
function showLease(lease) {
  const badge = byId('b-lease');
  readOnly = lease?.read_only === true;
  badge.textContent = readOnly ? '只读任务：' + lease.label : '';
  badge.hidden = !readOnly;
  if (readOnly) {
    downInfo = null;
    if (!kvm.paused) kvmNote.textContent = '只读任务进行中，手动输入已暂停。';
  }
  for (const id of ['legacy-keys', 'legacy-text']) byId(id).inert = readOnly;
  kvmText.disabled = readOnly || !!kvm.paused;
}

function switchKvm(next, reason) {
  clearTimeout(statusExpiry);
  retirePreview(reason);
  kvm = next;
  operatorBox.hidden = true;
  operatorKey.value = confirmKey.value = '';
  byId('confirm-note').textContent = '';
  composing = false;
  kvmText.value = consoleText.value = '';
  kvmNote.textContent = kvm.paused ? reason : '点按或拖拽画面进行操作。';
  kvmHome.disabled = kvmSend.disabled = true;
  kvmText.disabled = readOnly || !!kvm.paused;
  kvmToggle.disabled = false;
  kvmToggle.textContent = kvm.console ? '手动 KVM · 无需模型 Key' : kvm.paused ? '恢复手动 KVM' : '返回普通控制台';
  byId('screen-label').textContent = !kvm.console ? '手动 KVM · 点按 / 拖拽 (0x0D)' : '实时屏幕（点击 = Tap · 拖拽 = Swipe · 长按 = Hold）';
  byId('kvm-panel').style.display = !kvm.console ? 'flex' : 'none';
  for (const id of ['legacy-keys', 'legacy-text', 'b-model', 'b-bt']) {
    byId(id).style.display = !kvm.console ? 'none' : '';
  }
  byId('console-panel').style.display = !kvm.console ? 'none' : 'flex';
  byId('b-ble').textContent = 'BLE HID: —';
  byId('b-ble').className = 'badge';
}

kvmToggle.addEventListener('click', () => {
  if (kvmToggle.disabled || kvm.latched) return;
  switchKvm({console:!kvm.console && !kvm.paused, revision:0}, '等待有效画面…');
  pollStatus();
});

function pauseKvm(reason) {
  switchKvm({paused: true, revision: 0}, reason);
}

function showStopped(epoch) {
  callWriter = null;
  if (!validToken(epoch)) return;
  if (!kvm.latched || kvm.epoch !== epoch) {
    switchKvm({paused:true, latched:true, epoch, revision:0}, '已急停，输入已锁定。停止 AI 不会挂断电话。');
    kvmToggle.disabled = true;
    operatorBox.hidden = false;
    rearm.disabled = !localOperator;
    if (!localOperator) kvmNote.textContent = '已急停。请到主机本地控制台核对并恢复。';
  }
}

rearm.addEventListener('click', async () => {
  const s = kvm;
  if (!localOperator || !s.latched || rearm.disabled || !operatorKey.value) return;
  rearm.disabled = true;
  const payload = {control_epoch:s.epoch, operator_token:operatorKey.value};
  operatorKey.value = '';
  try {
    const d = await postKvm('rearm', payload);
    if (kvm !== s) return;
    if (!d.ok || d.stopped !== false || !validToken(d.control_epoch) || d.control_epoch === s.epoch) throw Error();
    switchKvm({console:false, revision:0, epoch:d.control_epoch}, '');
    await pollStatus();
  } catch {
    if (kvm === s) kvmNote.textContent = '未确认恢复。请检查本机密钥、停止状态和未结束的任务。';
  } finally {
    if (kvm === s) rearm.disabled = false;
  }
});

function canObserve() {
  return (!kvm.paused || kvm.latched) && !kvm.writing && !document.hidden &&
    validToken(kvm.epoch) && performance.now() < kvm.bleUntil;
}

function canHome() {
  return !kvm.paused && !readOnly && !kvm.observing && !kvm.needsObservation && canObserve();
}

function canInput(frame) {
  return canHome() && kvm.ready && frame && frame === kvm.frame &&
    frame.node === img && frame.url === img.src && img.style.display === 'block' &&
    img.naturalWidth === frame.width && img.naturalHeight === frame.height &&
    performance.now() < gestureUntil;
}

function inside(ev, r) {
  return r.width > 0 && r.height > 0 && ev.clientX >= r.left && ev.clientX < r.left + r.width &&
    ev.clientY >= r.top && ev.clientY < r.top + r.height;
}

function clearKvmStatus(reason) {
  downInfo = null;
  if (kvm.paused && !kvm.latched) return;
  clearTimeout(statusExpiry);
  byId('b-ble').textContent = 'BLE HID: —';
  byId('b-ble').className = 'badge';
  kvm.bleUntil = 0;
  kvm.ready = false;
  kvmHome.disabled = true;
  retirePreview(reason);
}

globalThis.addEventListener?.('blur', () => clearKvmStatus('窗口失焦，手势已取消'));
document.addEventListener?.('visibilitychange', () => {
  clearKvmStatus('等待新画面');
  if (!document.hidden) pollStatus();
});

async function pollKvmStatus() {
  const s = kvm;
  if ((s.paused && !s.latched) || s.polling || s.writing || document.hidden) return;
  const started = performance.now(), revision = s.revision, sent = callWriter;
  s.polling = true;
  try {
    const r = await fetch('/api/kvm/status', {headers:writerHeaders(), cache:'no-store', redirect:'error', signal:AbortSignal.timeout(2500)});
    const d = await r.json(), ap = d.screen;
    if (kvm !== s || s.revision !== revision) return;
    if (!r.ok || d.ok !== true || !validToken(d.control_epoch) || performance.now() >= started + 3000) throw Error();
    checkGrant(d, sent);
    showLease(d.lease);
    updateControlStatus(d, ap, started);
  } catch {
    if (kvm === s && s.revision === revision) clearKvmStatus('状态检查失败，正在重试');
  } finally {
    s.polling = false;
  }
}

function updateControlStatus(d, ap, started) {
  const s = kvm;
  if (d.stopped === true) {
    showStopped(d.control_epoch);
    const stopped = kvm;
    stopped.bleUntil = started + 3000;
    stopped.ready = ap?.ready === true && ap.connected === true && !d.busy;
    stopped.generation = ap?.generation;
    if (stopped.ready) pollKvmFrame();
    else retirePreview('已急停，等待可用画面');
    return;
  }
  if (s.latched) return pauseKvm('急停状态已变更，请确认后恢复手动 KVM');
  if (s.epoch && s.epoch !== d.control_epoch) {
    if (!s.console || (!s.reserved && !d.writer)) return pauseKvm('控制会话已变更，请确认后恢复');
    retirePreview('控制权已变更，等待新画面');
    confirmKey.value = '';
  }
  const observing = !!d.writer && (!d.writer.held_by_client || d.busy);
  if (observing !== !!s.observing) {
    retirePreview('控制权已变更，等待新画面');
    kvmNote.textContent = observing ? '只读预览。当前任务持有控制权，仍可急停。' : '点按或拖拽画面进行操作。';
  }
  s.observing = observing;
  s.reserved = !!d.writer;
  s.needsObservation = d.needs_observation === true;
  clearTimeout(statusExpiry);
  statusExpiry = setTimeout(() => clearKvmStatus('状态已过期'), started + 3000 - performance.now());
  s.epoch = d.control_epoch;
  s.bleUntil = observing || (d.ble_connected === true && d.busy === false) ? started + 3000 : 0;
  kvmHome.disabled = !canHome();
  const ble = byId('b-ble');
  const cs = d.connection_states || {};
  ble.textContent = 'BLE HID: ' + (cs.ble === 'no_board' ? '未接开发板' : d.ble_connected !== true ? '未连手机' : d.busy ? '忙碌' : '已连');
  ble.className = 'badge ' + (canObserve() ? 'ok' : cs.ble === 'no_board' ? 'err' : 'warn');
  s.ready = canObserve() && (observing || d.ready === true || s.needsObservation) && ap?.ready === true && ap.connected === true &&
    typeof ap.generation === 'string' && !!ap.generation && Number.isInteger(ap.age_ms) &&
    ap.age_ms >= 0 && performance.now() < started + 3000 - ap.age_ms;
  if (!s.ready) {
    const apReason = cs.airplay === 'stale' ? '画面已过期，请检查镜像或锁屏' : '无有效画面，请检查镜像或锁屏';
    const bleReason = cs.ble === 'no_board' ? '未检测到 ESP32 开发板，请检查串口' : '等待 BLE HID 连接并空闲';
    return retirePreview(canObserve() ? apReason : bleReason);
  }
  if (s.generation !== ap.generation) retirePreview('等待新会话画面');
  s.generation = ap.generation;
  if (!s.frame) pollKvmFrame();
}

async function pollKvmFrame() {
  const s = kvm;
  if (!s.ready || framePending || !canObserve()) return;
  const started = performance.now(), revision = s.revision;
  const current = () => kvm === s && revision === s.revision;
  let url, timeout;
  framePending = true;
  try {
    const pool = s.observing ? 'observer' : 'web';
    const r = await fetch('/api/kvm/frame', {headers:{...writerHeaders(), 'X-Ticket-Pool':pool},
      cache:'no-store', redirect:'error', signal:AbortSignal.timeout(2500)});
    if (!current()) return;
    const header = name => r.headers.get('X-Frame-' + name);
    const integer = name => /^[0-9]+$/.test(header(name)) ? Number(header(name)) : NaN;
    const id = header('Id'), width = integer('Width'), height = integer('Height');
    // Keep the displayed frame's 3 s freshness limit. The hub's separate
    // 15 s frame_id window does not extend a frozen preview or gesture.
    const deadline = started + 3000 - integer('Age-Ms');
    const validAccess = s.observing ? header('Read-Only') === 'true' && !id : validToken(id);
    if (!r.ok || !validAccess || r.headers.get('Content-Type') !== 'image/jpeg' ||
        header('Generation') !== s.generation || !(width > 0 && height > 0 && deadline > performance.now())) throw Error();
    if (r.headers.get('X-Control-Epoch') !== s.epoch) return pauseKvm('控制会话已变更，请确认后恢复');
    const blob = await r.blob();
    if (!current()) return;
    // Do not set the displayed src before decode. Discard late responses and
    // release the object URL on failure, expiry, supersession and teardown.
    const node = img.cloneNode(false);
    node.src = url = URL.createObjectURL(blob);
    await Promise.race([node.decode(), new Promise((_, reject) => {
      timeout = setTimeout(reject, Math.max(0, deadline - performance.now()));
    })]);
    if (!current()) return;
    if (!canObserve() || performance.now() >= deadline || node.naturalWidth !== width || node.naturalHeight !== height) throw Error();
    if (downInfo && width === s.frame.width && height === s.frame.height) return;
    downInfo = null;
    clearTimeout(previewExpiry);
    if (s.frame) URL.revokeObjectURL(s.frame.url);
    s.frame = {id, node, url, width, height};
    url = null;
    node.style.display = 'block';
    img.replaceWith(node);
    img = node;
    offline.style.display = 'none';
    bAp.textContent = (s.observing ? '只读镜像 ' : 'AirPlay: ') + width + '×' + height;
    bAp.className = 'badge ok';
    kvmSend.disabled = !canHome();
    gestureUntil = deadline;
    previewExpiry = setTimeout(() => {
      if (img === node) retirePreview('画面已过期');
    }, deadline - performance.now());
  } catch {
    if (current()) {
      // Wait for a fresh status before requesting again. A stream of failed
      // frames must not keep invalidating a slower reconnect/status probe.
      s.ready = false;
      retirePreview('没有可验证的新画面，正在重试');
    }
  } finally {
    if (url) URL.revokeObjectURL(url);
    clearTimeout(timeout);
    framePending = false;
  }
}
setInterval(pollKvmFrame, 200);

async function postKvm(path, payload) {
  const r = await fetch('/api/kvm/' + path, {
    method:'POST', redirect:'error', headers:{'Content-Type':'application/json',
      ...(['input','confirm-device'].includes(path) ? writerHeaders() : {})},
    body:JSON.stringify(payload), signal:AbortSignal.timeout(5000),
  });
  const d = await r.json();
  if (d.outcome_unknown || typeof d.ok !== 'boolean' || (!r.ok && d.ok) || r.status >= 500) throw Error();
  // Distinguish a confirmed HID rejection from a lost/ambiguous reply. An
  // admission 4xx may have only an error; a dispatch reply must name the action.
  if (path === 'input' && (r.ok || 'action' in d) &&
      (d.action !== payload.action || d.outcome_unknown !== false)) throw Error();
  return d;
}

async function requestEmergencyStop() {
  // Disarm synchronously, independent of any earlier write or the stop reply.
  callWriter = null;
  pauseKvm('本页已暂停，正在请求急停…');
  const paused = kvm;
  kvmToggle.disabled = true;
  let confirmed = false;
  try {
    const d = await postKvm('stop', {});
    confirmed = d.ok && validToken(d.control_epoch);
    if (kvm === paused && confirmed && d.stopped === true) {
      showLease(null);
      showStopped(d.control_epoch);
      return;
    }
  } catch {}
  if (kvm === paused) {
    if (confirmed) showLease(null);
    paused.stopRequested = confirmed;
    kvmNote.textContent = confirmed ? '已请求停止，停止 AI 不会挂断电话' : '本页已暂停，无法确认设备急停，请检查手机';
    kvmToggle.disabled = false;
  }
}

byId('kvm-stop').addEventListener('click', requestEmergencyStop);
document.addEventListener?.('keydown', ev => {
  if (ev.key === 'Escape' && !ev.repeat && !composing && !ev.isComposing) {
    ev.preventDefault?.();
    requestEmergencyStop();
  }
});

async function kvmInput(action, frame) {
  const s = kvm;
  const wake = !s.console && action.action === 'home' && !frame;
  if (downInfo || !canHome() || (!wake && !canInput(frame))) return;
  const payload = {...action, control_epoch:s.epoch};
  if (frame) payload.frame_id = frame.id;
  s.writing = kvmToggle.disabled = kvmHome.disabled = true;
  retirePreview('等待操作后的新画面');
  kvmNote.textContent = '发送中…';
  try {
    const d = await postKvm('input', payload);
    if (s !== kvm) return;
    kvmNote.textContent = d.ok ? '操作已发送，请核对手机画面' : d.partial ?
      '只执行了部分操作，请核对手机，不要重发整组。' : '操作被拒，请核对 BLE、屏幕方向与最新画面';
    return d.ok;
  } catch {
    if (s === kvm) pauseKvm('结果未知，已暂停。请先检查手机，未自动重试。');
  } finally {
    if (s === kvm) {
      s.writing = kvmToggle.disabled = false;
      kvmHome.disabled = !canHome();
      if (s.ready) await pollKvmFrame();
    }
  }
}

kvmHome.addEventListener('click', () => kvmInput({action:'home'}));
for (const field of [kvmText, consoleText]) {
  field.addEventListener('compositionstart', () => { composing = true; });
  field.addEventListener('compositionend', () => { composing = false; });
}
kvmSend.addEventListener('click', () => sendText(false));

async function sendText(enter) {
  const s = kvm, field = s.console ? consoleText : kvmText;
  if (composing || !canInput(s.frame)) return;
  const text = field.value;
  if (!text.length || text.length > 128 || /[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(text)) {
    kvmNote.textContent = '请输入 1–128 个 UTF-16 单元，不能含换行、控制符或不完整字符。';
    return;
  }
  const generation = s.generation;
  if (!await kvmInput({action:'type', text}, s.frame) || s !== kvm) return;
  if (field.value === text) field.value = '';
  if (enter && s.console) {
    if (generation !== s.generation || !canInput(s.frame) || downInfo) {
      kvmNote.textContent = '文字已发送，未发送回车，请检查画面。';
      return;
    }
    await kvmInput({action:'enter'}, s.frame);
  }
}

function normCoord(ev) {
  const r = img.getBoundingClientRect();
  const x = Math.max(0, Math.min(1000, Math.round(((ev.clientX - r.left) / r.width) * 1000)));
  const y = Math.max(0, Math.min(1000, Math.round(((ev.clientY - r.top) / r.height) * 1000)));
  return { x, y, px: ev.clientX - stage.getBoundingClientRect().left, py: ev.clientY - stage.getBoundingClientRect().top };
}

function showRipple(px, py) {
  const el = document.createElement('div');
  el.className = 'ripple';
  el.style.left = px + 'px';
  el.style.top = py + 'px';
  stage.appendChild(el);
  setTimeout(() => el.remove(), 480);
}

stage.addEventListener('pointermove', (ev) => {
  if (ev.target !== img || !img.naturalWidth) return;
  if (downInfo?.id === ev.pointerId && !inside(ev, downInfo.bounds)) downInfo = null;
  const c = normCoord(ev);
  hud.textContent = `x: ${c.x}  y: ${c.y}`;
});

stage.addEventListener('pointerdown', (ev) => {
  if (ev.target !== img || ev.button !== 0 || downInfo || !img.naturalWidth ||
      img.style.display !== 'block' || performance.now() >= gestureUntil) return;
  const bounds = img.getBoundingClientRect();
  if (!canInput(kvm.frame) || !inside(ev, bounds)) return;
  img.setPointerCapture(ev.pointerId);
  downInfo = { ...normCoord(ev), t: performance.now(), id: ev.pointerId, bounds, frame: kvm.frame };
});

for (const event of ['pointercancel', 'lostpointercapture']) {
  stage.addEventListener(event, (ev) => {
    if (ev.target === img && downInfo?.id === ev.pointerId) downInfo = null;
  });
}

stage.addEventListener('pointerup', async (ev) => {
  if (ev.target !== img || !downInfo || downInfo.id !== ev.pointerId) return;
  const start = downInfo;
  downInfo = null;
  if (!img.naturalWidth || performance.now() >= gestureUntil) return;
  const bounds = img.getBoundingClientRect();
  if (!canInput(start.frame) || !inside(ev, bounds) ||
      ['top','left','width','height'].some(key => bounds[key] !== start.bounds[key])) return;
  const up = normCoord(ev);
  const dt = performance.now() - start.t;
  const dist = Math.hypot(up.x - start.x, up.y - start.y);
  showRipple(up.px, up.py);
  if (dist > 35) {
    const swipe = {action:'swipe', x1:start.x, y1:start.y, x2:up.x, y2:up.y, ms:Math.min(600, Math.max(180, Math.round(dt)))};
    return kvmInput(swipe, start.frame);
  }
  if (dt >= 520) {
    return kvmInput({action:'hold', x:start.x, y:start.y, ms:Math.min(2000, Math.round(dt))}, start.frame);
  }
  return kvmInput({action:'tap', x:start.x, y:start.y}, start.frame);
});

function hidAct(payload) {
  if (kvm.console) return kvmInput(payload, kvm.frame);
}

async function enableBtPair() {
  const r = await fetch('/api/audio/bt-pair', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({timeout_s: 180}) });
  const d = await r.json();
  appendLog(callLog, `[BT] 配对模式: ${d.ok ? '已开启 180 秒，请在手机蓝牙里连接 ' + (d.controller?.name || 'Linux 宿主机') : '失败 ' + JSON.stringify(d)}`);
  pollStatus();
}

async function routeBtNow() {
  const r = await fetch('/api/audio/bt-route', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
  const d = await r.json();
  appendLog(callLog, `[HFP] 路由检查: ok=${d.ok} hfp_active=${d.hfp_call_active} actions=${(d.actions||[]).join(', ') || 'none'}`);
  pollStatus();
}

async function testWebSearch() {
  const q = prompt('输入一个联网搜索测试问题：', '今天北京天气怎么样？');
  if (!q) return;
  appendLog(callLog, `[🔍 搜索中] ${q} ...`);
  const r = await fetch('/api/audio/search-test', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({query: q}) });
  const d = await r.json();
  appendLog(callLog, `[🔍 ${d.ms ?? '-'}ms] ${d.answer || d.error}`);
}

async function startCall() {
  const brief = document.getElementById('call-brief').value.trim();
  const target = document.getElementById('call-target').value.trim();
  const channel = document.getElementById('call-channel').value;
  const audio_mode = document.getElementById('call-audio-mode').value;
  const voice = document.getElementById('call-voice').value;
  const web_search = document.getElementById('call-search').checked;
  const wait_for_answer = document.getElementById('call-wait').checked;
  if (!brief) { alert('请先填写通话任务说明'); return; }
  const d = await callRequest('start', {target, brief, channel, audio_mode, voice, web_search, wait_for_answer, auto_dial: channel !== 'manual'});
  if (d.ok && typeof d.writer_token === 'string' && /^[0-9a-f]{64}$/.test(d.writer_token) && validToken(d.control_epoch) && !kvm.latched) {
    callWriter = d.writer_token;
    retirePreview('通话已取得控制权，等待新画面');
    kvm.epoch = d.control_epoch;
    kvm.reserved = true;
    callLog.textContent = `[CALL] 已启动 ${d.call_id} (${d.voice_model}, search=${d.web_search}, audio=${d.audio_mode})\n`;
    if (d.dial && !d.dial.ok) appendLog(callLog, `[DIAL] 屏幕拨号提示 ${d.dial.error}`);
  } else if (d.ok) {
    appendLog(callLog, '未收到有效的通话控制凭据，请核对状态，不要重复拨号。');
  }
  pollStatus();
}

async function callRequest(path, body = {}) {
  const sent = callWriter;
  try {
    const response = await fetch('/api/call/' + path, {
      method:'POST', redirect:'error', headers:{'Content-Type':'application/json', ...writerHeaders()},
      body:JSON.stringify(body), signal:AbortSignal.timeout(30000),
    });
    const d = await response.json();
    if (typeof d.ok !== 'boolean' || (d.ok && !response.ok) || response.status >= 500) throw Error();
    if (!d.ok) appendLog(callLog, d.error || d.message || '通话操作被拒绝');
    if (d.ok && (path === 'stop' || path === 'hangup')) {
      if (callWriter === sent) callWriter = null;
      if (path === 'hangup' || body.hangup_device) {
        const result = d.hangup;
        appendLog(callLog, result?.goal_verification === 'verified' ? '已确认电话结束' :
          result?.outcome === 'sent' ? '挂断点击已发送，通话结束尚未确认' :
          result?.outcome === 'rejected' ? '未发送挂断，请检查设备归属、通话与画面' : '挂断结果未知，请检查手机');
      }
    }
    return d;
  } catch {
    appendLog(callLog, '无法确认本次操作，请检查手机。未自动重试。');
    return {ok:false};
  }
}

async function stopCall(hangup) {
  if ((await callRequest('stop', {hangup_device:!!hangup})).ok) {
    callStop = {};
    if (!hangup) appendLog(callLog, '已请求停止，停止 AI 不会挂断电话');
  }
  pollStatus();
}

async function hangupDevice() {
  await callRequest('hangup');
  pollStatus();
}

async function openCallGate() {
  await callRequest('open-gate');
  pollStatus();
}

async function sendNudge() {
  const inp = document.getElementById('nudge-input');
  const text = inp.value.trim();
  if (!text) return;
  inp.value = '';
  await callRequest('nudge', {text});
  pollStatus();
}

async function sendDtmf() {
  const inp = document.getElementById('dtmf-input');
  const digits = inp.value.trim();
  if (!digits) return;
  inp.value = '';
  await callRequest('dtmf', {digits});
  pollStatus();
}

async function startRun() {
  const goal = document.getElementById('goal-input').value.trim();
  if (!goal) return;
  const payload = {
    goal,
    use_jev: document.getElementById('use-jev').checked,
    safety_confirm: document.getElementById('safe-chk').checked,
    max_steps: parseInt(document.getElementById('max-steps').value || '20', 10),
  };
  const r = await fetch('/api/run', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload) });
  const d = await r.json();
  if (!d.ok) appendLog(logBox, `[RUN] 无法启动: ${d.error}`);
  else logBox.textContent = `[RUN] 已启动 ${d.run_id}: ${goal}\n`;
  pollStatus();
}

async function stopRun() {
  const response = await fetch('/api/stop', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
  if (response.ok && (await response.json()).ok) {
    runStop = {};
    appendLog(logBox, '已请求停止');
  }
  pollStatus();
}

function appendLog(box, line) {
  box.textContent += (box.textContent ? '\n' : '') + line;
  box.scrollTop = box.scrollHeight;
}

function formatEvent(ev) {
  if (ev.event === 'start') return `▶ [${ev.run_id}] ${ev.goal}`;
  if (ev.event === 'auto_orient') return `↻ 自动旋转对齐: ${ev.frame_w}x${ev.frame_h} -> orient=${ev.orient}`;
  if (ev.event === 'jev') return `⚡ Step ${ev.step} Jev(${ev.ms}ms): ${ev.choice} conf=${ev.confidence} goal=${ev.goal_prob} ${ev.accepted ? '✓命中' : '↗升级Planner'}`;
  if (ev.event === 'decision') return `🧠 Step ${ev.step} [${ev.model} ${ev.ms}ms]: ${(ev.actions||[]).join(' ; ')} — ${ev.think||''}`;
  if (ev.event === 'action') return `   ↳ ${ev.desc} (${ev.ok ? 'ok' : 'err'})`;
  if (ev.event === 'settled') return `   ↳ 画面${ev.changed ? '已变化' : '无变化'} (mad=${ev.mad})`;
  if (ev.event === 'guard') return `🛡 Step ${ev.step} ${ev.kind}: 拦截重复动作 ${ev.action}`;
  if (ev.event === 'finished') return `■ 结束 [${ev.status}]: ${ev.answer || ''}`;
  if (ev.event === 'error') return `❌ 错误: ${ev.error}`;
  return JSON.stringify(ev);
}

function formatTranscript(item) {
  if (item.role === 'caller') return `👤 对方: ${item.text}`;
  if (item.role === 'ai') return `🤖 AI: ${item.text}`;
  if (item.role === 'search') return `🌐 联网搜索 (${item.ms ?? '-'}ms): ${item.text}`;
  if (item.role === 'nudge') return `🎯 耳语指令: ${item.text}`;
  if (item.role === 'dtmf') return `🔢 ${item.text}`;
  return `${item.role}: ${item.text}`;
}

let lastEventCount = 0;
let lastCallLineCount = 0;
let polling = false, runStop = null, callStop = null;
async function pollStatus() {
  if (!kvm.console && !kvm.stopRequested) return pollKvmStatus();
  const session = kvm, revision = session.revision;
  const pending = {run: runStop, call: callStop}, sent = callWriter;
  if (polling) return;
  polling = true;
  const started = performance.now();
  try {
    const r = await fetch('/api/status', {headers:writerHeaders(), redirect:'error', signal: AbortSignal.timeout(3000)});
    if (!r.ok) throw Error('status unavailable');
    const d = await r.json();
    if (session !== kvm || sent !== callWriter) return;
    checkGrant(d, sent);
    if (session.paused) {
      if (d.job?.running === false && d.audio?.call?.active === false) {
        session.stopRequested = false;
        kvmNote.textContent = '已停止，停止 AI 不会挂断电话，请检查手机后再恢复';
      }
      return;
    }
    const ap = d.screen || {};
    const hid = d.hid || {};
    const audio = d.audio || {};
    const bt = (audio.bluetooth || {}).controller || {};
    const pw = audio.pipewire || {};

    document.getElementById('ap-name').textContent = ap.airplay_name || 'iPhoneHub';
    document.getElementById('bt-name').textContent = bt.name || 'your-linux-host';

    showLease(d.lease);
    if (revision === session.revision && !session.writing && !document.hidden) {
      if (!validToken(d.control_epoch) || performance.now() >= started + 3000) {
        clearKvmStatus('状态已过期');
      } else {
        updateControlStatus({
          control_epoch:d.control_epoch, stopped:d.stopped, ready:d.ready, writer:d.writer,
          needs_observation:d.needs_observation, busy:!!d.job?.running || (!!d.writer && !d.writer.held_by_client),
          ble_connected:hid.ok === true && hid.ble_connected === true,
          connection_states:d.connection_states,
        }, {
          ready:ap.has_frame === true && (ap.frame_state === undefined || ap.frame_state === 'live'),
          connected:ap.airplay_connected, generation:ap.frame_generation, age_ms:ap.frame_age_ms,
        }, started);
      }
    }

    const bBt = document.getElementById('b-bt');
    const flag = x => x === true ? '就绪' : x === false ? '未就绪' : '未知';
    const links = d.device_association;
    byId('device-links').textContent = (links?.operator_confirmed ? '已核对同一部手机' : '自动拨号与挂断需要核对设备') +
      ` · 镜像代次 ${links?.airplay_generation ?? '—'} · BLE 连接 ${links?.ble_connection ?? '—'} · HFP ${flag(links?.hfp_selected)}`;
    const confirmNote = byId('confirm-note');
    if (!links?.operator_confirmed && confirmNote.textContent === '已确认当前连接。') confirmNote.textContent = '';
    const hfpLabels = {unavailable:'不可用', idle:'待机', ringing_or_armed:'待接听', active:'通话中'};
    const hfpState = hfpLabels[d.connection_states?.hfp];
    const duplex = audio.hfp_link_ready === true && pw.hfp_call_active === true;
    bBt.className = 'badge ' + (duplex ? 'ok' : 'warn');
    bBt.textContent = `BT HFP: ${hfpState ? hfpState + ' · ' : ''}主机${flag(audio.bt_audio_ready)} · 手机链路${flag(audio.hfp_link_ready)}`;
    document.getElementById('bt-detail').textContent =
      `手机→主机:${flag(pw.from_phone_ready)} · 主机→手机:${flag(pw.to_phone_ready)}` +
      (bt.discoverable ? ' · 可发现配对中' : '');

    const m = d.models || {};
    const decisions = m.decisions_enabled && m.decisions_model ? m.decisions_model + ' Decisions' : '';
    document.getElementById('b-model').textContent = [decisions, m.plan_model, m.voice_model].filter(Boolean).join(' + ');

    const job = d.job || {};
    const jb = document.getElementById('job-badge');
    jb.textContent = job.status || 'idle';
    jb.className = 'badge ' + (job.running ? 'info' : (job.status === 'done' ? 'ok' : (job.status === 'error' ? 'err' : '')));
    document.getElementById('btn-run').disabled = readOnly || !!job.running;
    document.getElementById('btn-stop').disabled = !job.running;

    if (d.events && d.events.length && (job.running || d.events.length !== lastEventCount)) {
      logBox.textContent = d.events.map(formatEvent).join('\n');
      logBox.scrollTop = logBox.scrollHeight;
      if (lastEventCount > 0 && !job.running) loadRuns();
      lastEventCount = d.events.length;
    }

    const call = audio.call || {};
    const cb = document.getElementById('call-badge');
    cb.textContent = call.active ? `${call.state} (gate:${call.gate_state} rms:${call.caller_rms||0})` : (call.state || 'idle');
    cb.className = 'badge ' + (call.state === 'live' ? 'ok' : (call.active ? 'warn' : (call.state === 'error' ? 'err' : '')));
    const owned = d.writer?.scope === 'call' && d.writer.held_by_client === true;
    document.getElementById('btn-call-start').disabled = readOnly || !!call.active || !!d.writer;
    document.getElementById('btn-call-stop').disabled = !(owned && call.active);
    document.getElementById('btn-call-gate').disabled = !(owned && call.active && call.gate_state === 'armed');

    const tr = call.transcript || [];
    if (tr.length && (call.active || tr.length !== lastCallLineCount)) {
      callLog.textContent = tr.map(formatTranscript).join('\n');
      callLog.scrollTop = callLog.scrollHeight;
      if (lastCallLineCount > 0 && !call.active) loadRuns();
      lastCallLineCount = tr.length;
    }
    if (runStop && pending.run === runStop) {
      jb.textContent = job.running === false ? '已停止' : '已请求停止';
      if (job.running === false) runStop = null;
    }
    if (callStop && pending.call === callStop) {
      cb.textContent = (call.active === false ? '已停止' : '已请求停止') + '，停止 AI 不会挂断电话';
      if (call.active === false) callStop = null;
    }
  } catch (e) {
    if (session === kvm && session.console) {
      for (const id of ['b-bt', 'bt-detail', 'call-badge']) {
        document.getElementById(id).className = 'badge warn';
        document.getElementById(id).textContent = '音频状态未知';
      }
      document.getElementById('btn-call-gate').disabled = true;
      if (revision === session.revision) clearKvmStatus('状态检查失败，正在重试');
    }
  } finally {
    polling = false;
  }
}

async function loadRuns() {
  try {
    const r = await fetch('/api/runs');
    const list = await r.json();
    const box = document.getElementById('runs-list');
    // Historical goals are untrusted text on the same origin as the controls.
    box.replaceChildren();
    if (!list.length) {
      const empty = document.createElement('div');
      empty.className = 'muted';
      empty.textContent = '暂无历史记录';
      box.appendChild(empty);
    }
    for (const x of list) {
      const row = document.createElement('div');
      const goal = document.createElement('span');
      const detail = document.createElement('span');
      row.className = 'run-item';
      goal.className = 'run-goal';
      goal.title = x.goal || '';
      goal.textContent = x.goal || x.run_id;
      detail.className = 'muted';
      detail.textContent = `${x.status} · ${x.duration_s ?? '-'}s · ${x.kind === 'call' ? ('对话' + (x.rounds??0) + '句/搜' + (x.actions??0) + '次') : ((x.rounds??'-') + 'r · Jev ' + (x.jev_hits??0))}`;
      row.appendChild(goal);
      row.appendChild(detail);
      box.appendChild(row);
    }
  } catch (e) {}
}

setInterval(pollStatus, 1200);
pollStatus();
loadRuns();
