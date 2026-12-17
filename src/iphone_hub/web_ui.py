WEB_UI_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>iPhone Hub — Zero-App Hardware AI &amp; BT Voice Console</title>
<style>
  :root {
    --bg: #0b0f17; --card: #131a26; --border: #233044; --text: #e6edf7;
    --muted: #8ea0b8; --accent: #3b82f6; --ok: #22c55e; --warn: #f59e0b; --err: #ef4444;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); }
  header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 18px; border-bottom: 1px solid var(--border); background: #0f1521; }
  header h1 { margin: 0; font-size: 16px; font-weight: 600; letter-spacing: 0.2px; }
  .badges { display: flex; flex-wrap: wrap; gap: 8px; font-size: 12px; }
  .badge { padding: 4px 10px; border-radius: 999px; background: #1a2436; border: 1px solid var(--border); color: var(--muted); }
  .badge.ok { color: #86efac; border-color: #166534; background: #052e16; }
  .badge.err { color: #fca5a5; border-color: #7f1d1d; background: #3b0a0a; }
  .badge.info { color: #93c5fd; border-color: #1e3a8a; background: #0c1f4a; }
  .badge.warn { color: #fde68a; border-color: #92400e; background: #451a03; }
  main { display: grid; grid-template-columns: minmax(320px, 1.05fr) minmax(380px, 1.15fr); gap: 16px; padding: 16px; max-width: 1600px; margin: 0 auto; }
  @media (max-width: 1020px) { main { grid-template-columns: 1fr; } }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px; display: flex; flex-direction: column; gap: 11px; }
  .card h2 { margin: 0; font-size: 13px; text-transform: uppercase; letter-spacing: 0.5px; color: var(--muted); display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .stage-wrap { position: relative; background: #05080d; border-radius: 10px; border: 1px solid var(--border); overflow: hidden; display: flex; align-items: center; justify-content: center; min-height: 420px; max-height: 76vh; user-select: none; }
  #screen { max-width: 100%; max-height: 75vh; display: block; cursor: crosshair; touch-action: none; }
  .offline-msg { padding: 28px; text-align: center; color: var(--muted); font-size: 14px; line-height: 1.7; display: none; }
  .ripple { position: absolute; width: 22px; height: 22px; margin: -11px 0 0 -11px; border: 2px solid #60a5fa; border-radius: 50%; pointer-events: none; animation: pop 0.45s ease-out forwards; }
  @keyframes pop { from { transform: scale(0.4); opacity: 1; } to { transform: scale(1.9); opacity: 0; } }
  .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  #setup summary { cursor: pointer; font-size: 14px; }
  #setup .badge { font-size: 12px; margin-left: 6px; }
  #setup-fields { display: grid; grid-template-columns: repeat(auto-fit,minmax(165px,1fr)); gap: 10px; padding: 0; border: 0; }
  #setup-fields label { display: grid; gap: 5px; font-size: 12px; color: var(--muted); }
  #setup-fields input { min-width: 0; width: 100%; }
  input[type="password"], input[type="text"], textarea, input[type="number"], select {
    background: #0d131f; border: 1px solid var(--border); color: var(--text); border-radius: 8px; padding: 7px 10px; font-size: 13px; font-family: inherit;
  }
  textarea { width: 100%; min-height: 58px; resize: vertical; }
  button {
    background: #1d293d; color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 7px 11px;
    font-size: 12px; font-weight: 500; cursor: pointer; transition: background 0.15s;
  }
  button:hover { background: #263650; }
  button.primary { background: var(--accent); border-color: #2563eb; color: #fff; }
  button.primary:hover { background: #2563eb; }
  button.ok-btn { background: #15803d; border-color: #16a34a; color: #fff; }
  button.ok-btn:hover { background: #16a34a; }
  button.danger { background: #7f1d1d; border-color: #b91c1c; color: #fee2e2; }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  .log-box { background: #090e16; border: 1px solid var(--border); border-radius: 8px; padding: 10px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; line-height: 1.55; height: 185px; overflow-y: auto; white-space: pre-wrap; }
  .runs-list { display: flex; flex-direction: column; gap: 6px; max-height: 150px; overflow-y: auto; }
  .run-item { padding: 7px 10px; background: #0d131f; border: 1px solid var(--border); border-radius: 8px; font-size: 12px; display: flex; justify-content: space-between; gap: 10px; }
  .run-goal { color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 65%; }
  .muted { color: var(--muted); font-size: 12px; }
  label.chk { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: var(--muted); }
</style>
</head>
<body>
<header>
  <h1>iPhone Hub · 零 App 硬件控屏 + 传统蓝牙 HFP AI 电话</h1>
  <div class="badges">
    <span id="b-lease" class="badge warn" role="status" hidden></span>
    <span id="b-airplay" class="badge">AirPlay: 检查中…</span>
    <span id="b-ble" class="badge">BLE HID: 检查中…</span>
    <span id="b-bt" class="badge">BT HFP: 检查中…</span>
    <span id="b-model" class="badge info">Models: …</span>
  </div>
</header>

<main>
  <section class="card">
    <div class="row">
      <button id="kvm-toggle" class="primary">手动 KVM · 无需模型 Key</button>
      <button id="kvm-stop" class="danger">■ 急停</button>
    </div>
    <h2>
      <span id="screen-label">实时屏幕（点击 = Tap · 拖拽 = Swipe · 长按 = Hold）</span>
      <span id="coord-hud" class="muted">x: — y: —</span>
    </h2>
    <div class="stage-wrap" id="stage">
      <img id="screen" style="display:none" alt="Live iOS Screen" draggable="false" />
      <div id="offline" class="offline-msg" style="display:block">
        <span id="ap-help">正在检查 AirPlay 画面…</span><br>
        若镜像已断开，请在 iPhone / iPad 控制中心打开 <b>屏幕镜像</b> 并选择 <b id="ap-name">iPhoneHub</b>。<br>
        控制蓝牙请连接 <b>iHIDCore-Hub</b>；通话音频透传请在手机蓝牙连接 <b id="bt-name">your-linux-host</b>。
      </div>
    </div>
    <div class="row" id="legacy-keys">
      <button onclick="hidAct({action:'home'})">Home</button>
      <button onclick="hidAct({action:'back'})">Back</button>
      <button onclick="hidAct({action:'key', combo:'cmd+space'})">Spotlight</button>
      <button onclick="hidAct({action:'key', combo:'enter'})">Enter</button>
      <button onclick="hidAct({action:'key', combo:'backspace'})">⌫</button>
      <button onclick="hidAct({action:'clear'})">清空</button>
      <button onclick="hidAct({action:'auto_orient'})">自动旋转</button>
      <button onclick="hidAct({action:'orient', value:0})">竖屏 0</button>
      <button onclick="hidAct({action:'orient', value:1})">横屏 1</button>
    </div>
    <div class="row" id="legacy-text">
      <input id="type-input" type="text" style="flex:1" placeholder="直接输入中文 / 日文 / Emoji（经 HID 0x10 绕过输入法直出）" onkeydown="if(event.key==='Enter'){sendText(false);}" />
      <button class="primary" onclick="sendText(false)">发送</button>
      <button onclick="sendText(true)">+Enter</button>
    </div>
  </section>

  <section class="card" id="kvm-panel" style="display:none">
    <h2>手动 KVM · 不调用模型</h2>
    <div class="row">
      <button id="kvm-home" disabled>Home</button>
      <span class="muted">黑屏时可尝试唤醒；请在手机上完成解锁。</span>
    </div>
    <label for="kvm-text">原生 HID 0x10 · 不使用剪贴板，不附加回车</label>
    <textarea id="kvm-text" rows="3" autocomplete="off" spellcheck="false"
      placeholder="先点手机上的输入框，确认焦点，再输入中文或 Emoji"></textarea>
    <div class="row">
      <button id="kvm-send" class="primary" disabled>发送文字</button>
      <span class="muted">单行，最多 128 个 UTF-16 单元，保留空格</span>
    </div>
    <div role="status" id="kvm-note"></div>
    <div class="muted">画面失效时暂停点按、拖拽和输入。急停不能撤回已经送达手机的操作，也不保证电话已挂断。</div>
  </section>

  <section id="console-panel" style="display:flex; flex-direction:column; gap:14px;">
    <details class="card" id="setup">
      <summary>Quick Setup · 快速配置（AI 后端 &amp; API Key）<span id="setup-status" class="badge">…</span></summary>
      <p class="muted">手动 Web KVM 和 MCP 均无需 API Key。密钥留空可保留原值。</p>
      <fieldset id="setup-fields" disabled>
        <label>VISION_BACKEND
          <select id="setup-backend">
            <option value="openai_ocr">OpenAI + OCR</option>
            <option value="live">Gemini Live</option>
            <option value="flash_grid">Gemini Flash Grid</option>
          </select>
        </label>
        <label>SERIAL_PORT<input type="text" id="setup-port" placeholder="自动检测" /></label>
        <label>GEMINI_API_KEY<input type="password" id="setup-gemini" autocomplete="new-password" /></label>
        <label>OPENAI_API_KEY<input type="password" id="setup-openai" autocomplete="new-password" /></label>
        <button class="primary" id="setup-save">保存 Save</button>
      </fieldset>
      <p id="setup-result" class="muted" role="status"></p>
    </details>
    <div class="card">
      <h2>
        <span>📞 AI 拨打电话 · 传统蓝牙 HFP 透传 + 实时联网搜索</span>
        <span id="call-badge" class="badge">idle</span>
      </h2>
      <div class="row">
        <button onclick="enableBtPair()">📡 开启蓝牙配对 (3分钟)</button>
        <button onclick="routeBtNow()">🔀 刷新 HFP 音频路由</button>
        <button onclick="testWebSearch()">🌐 测试联网搜索</button>
        <span id="bt-detail" class="muted"></span>
      </div>
      <div class="row">
        <input id="call-target" type="text" style="flex:1; min-width:140px" placeholder="号码或联系人（如 10086 / 张三）" />
        <select id="call-channel">
          <option value="phone">电话自动拨号</option>
          <option value="wechat">微信语音</option>
          <option value="facetime">FaceTime 语音</option>
          <option value="manual">仅接管通话音频(不操作屏幕)</option>
        </select>
        <select id="call-audio-mode">
          <option value="bluetooth">传统蓝牙 HFP 透传</option>
          <option value="local">本机麦/扬声器测试</option>
          <option value="usb">USB 音频 (ESP32 UAC)</option>
        </select>
      </div>
      <textarea id="call-brief" placeholder="给 AI 的通话任务（例如：打给餐厅订今晚7点两人的位置；如果对方问到天气或地址，直接联网搜索回答，订好后礼貌告别）"></textarea>
      <div class="row" style="justify-content:space-between;">
        <div class="row">
          <label class="chk"><input type="checkbox" id="call-search" checked /> 联网搜索 (web_search)</label>
          <label class="chk"><input type="checkbox" id="call-wait" checked /> 等对方接听再开口</label>
          <select id="call-voice" title="音色">
            <option value="marin">音色: marin</option>
            <option value="cedar">音色: cedar</option>
            <option value="coral">音色: coral</option>
            <option value="sage">音色: sage</option>
            <option value="alloy">音色: alloy</option>
            <option value="shimmer">音色: shimmer</option>
          </select>
        </div>
        <div class="row">
          <button id="btn-call-start" class="ok-btn" onclick="startCall()">📞 AI 拨打并接管</button>
          <button id="btn-call-gate" onclick="openCallGate()" disabled>🎙 立即开口</button>
          <button id="btn-call-stop" class="danger" onclick="stopCall(false)" disabled>■ 停止 AI</button>
          <button class="danger" onclick="hangupDevice()">📵 挂断并补点</button>
        </div>
      </div>
      <div class="row">
        <input id="nudge-input" type="text" style="flex:1" placeholder="通话中耳语指令（如：改约明天中午 / 问一下能否停车）" onkeydown="if(event.key==='Enter'){sendNudge();}" />
        <button onclick="sendNudge()">发耳语</button>
        <input id="dtmf-input" type="text" style="width:76px" placeholder="DTMF 0#" onkeydown="if(event.key==='Enter'){sendDtmf();}" />
        <button onclick="sendDtmf()">按键音</button>
      </div>
      <div id="call-log" class="log-box">待机。先点“开启蓝牙配对”在手机蓝牙连接 Linux 宿主机，再输入号码与通话任务即可由电脑一键拨打并 AI 接管通话（支持实时联网搜索）。</div>
    </div>

    <div class="card">
      <h2>
        <span>🧠 AI 屏幕操控 Agent</span>
        <span id="job-badge" class="badge">idle</span>
      </h2>
      <textarea id="goal-input" placeholder="输入自然语言任务，例如：打开备忘录新建一条记录写上你好世界；或打开设置查看关于本机"></textarea>
      <div class="row" style="justify-content:space-between;">
        <div class="row">
          <label class="chk"><input type="checkbox" id="use-jev" checked /> Cloud Jev (Decisions API)</label>
          <label class="chk"><input type="checkbox" id="safe-chk" /> 拦截高风险点击</label>
          <label class="chk">步数 <input type="number" id="max-steps" value="20" min="1" max="50" style="width:56px; padding:4px 6px;" /></label>
        </div>
        <div class="row">
          <button id="btn-run" class="primary" onclick="startRun()">▶ 开始执行</button>
          <button id="btn-stop" class="danger" onclick="stopRun()" disabled>■ 停止</button>
        </div>
      </div>
      <div id="log-box" class="log-box">就绪。直接点屏幕手动操作，或在上方输入任务让 AI 接管。</div>
    </div>

    <div class="card">
      <h2>
        <span>最近任务与通话记录</span>
        <button onclick="loadRuns()" style="padding:3px 8px; font-size:11px;">刷新</button>
      </h2>
      <div id="runs-list" class="runs-list"></div>
    </div>
  </section>
</main>

<script>
if (new URLSearchParams(location.search).has('token')) history.replaceState(null, '', location.pathname);
function setupField(id) { return document.getElementById('setup-' + id); }
async function syncSettings(save) {
  const fields = setupField('fields'), note = setupField('result'), badge = setupField('status');
  fields.disabled = true;
  note.textContent = '';
  const options = {redirect:'error', mode:'same-origin'};
  if (save) {
    const body = {vision_backend:setupField('backend').value, serial_port:setupField('port').value};
    for (const provider of ['gemini', 'openai']) {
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
    setupField('gemini').value = setupField('openai').value = '';
    const ocr = d.vision_backend === 'openai_ocr';
    const configured = ocr ? d.openai_key_configured : d.gemini_key_configured;
    badge.className = configured ? 'badge ok' : 'badge warn';
    badge.textContent = d.vision_backend + (configured ? ' · Key 已配置' : ' · 缺少 Key');
    note.textContent = (save ? '已保存。' : '') + (ocr && !d.ocr_installed ? '请安装 OCR。' : '') +
      (d.restart_required ? '设备配置已更改，请重启相关服务。' : '');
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
let previewId = 0;
let previewGeneration;
let previewExpiry;
let gestureUntil = 0;

function retirePreview(reason) {
  if (kvm) {
    ++kvm.revision;
    if (kvm.frame) URL.revokeObjectURL(kvm.frame.url);
    kvm.frame = null;
    kvmSend.disabled = true;
  }
  clearTimeout(previewExpiry);
  downInfo = null;
  gestureUntil = 0;
  hud.textContent = 'x: — y: —';
  bAp.className = 'badge err';
  bAp.textContent = 'AirPlay: ' + reason;
  document.getElementById('ap-help').textContent = reason;
  offline.style.display = 'block';
  if (!img.hasAttribute('src')) return;
  // A late load/error from this MJPEG request must never affect its successor.
  const old = img;
  old.style.display = 'none';
  old.removeAttribute('src');
  img = old.cloneNode(false);
  old.replaceWith(img);
}

function updatePreview(ap, ready, started) {
  if (ap.airplay_connected === false) return retirePreview('镜像未连接');
  if (ap.airplay_connected !== true) return retirePreview('连接状态未知');
  const age = ap.frame_age_ms ?? 0;
  // Account for time inside /api/status, including slow HID and audio probes.
  const deadline = started + 3000 - age;
  if (ap.has_frame !== true || (ap.frame_state !== undefined && ap.frame_state !== 'live') ||
      !Number.isFinite(age) || age < 0 || performance.now() >= deadline) {
    return retirePreview(ap.frame_state === 'black' ? '黑帧，可能已锁屏' : '等待有效新画面');
  }
  // A server-observed interruption may fall between two otherwise healthy polls.
  if (img.hasAttribute('src') && previewGeneration !== ap.frame_generation) {
    retirePreview('等待新预览');
  }
  previewGeneration = ap.frame_generation;
  clearTimeout(previewExpiry);
  previewExpiry = setTimeout(() => retirePreview('画面已过期'), deadline - performance.now());
  if (performance.now() >= gestureUntil || ready !== true) downInfo = null;
  gestureUntil = ready === true ? deadline : 0;
  bAp.className = 'badge ok';
  bAp.textContent = `AirPlay: ${ap.width}×${ap.height} (${ap.orientation})`;
  if (img.hasAttribute('src')) {
    if (img.style.display !== 'block' && img.naturalWidth) img.onload();
    return;
  }
  document.getElementById('ap-help').textContent = '等待预览…';
  const current = img;
  current.onerror = () => {
    if (current === img) retirePreview('预览中断，正在重连');
  };
  current.onload = () => {
    if (current !== img || !img.naturalWidth) return;
    img.style.display = 'block';
    offline.style.display = 'none';
  };
  current.src = '/api/stream.mjpg?preview=' + (++previewId);
  setTimeout(() => {
    if (current === img && !current.naturalWidth) retirePreview('预览超时，正在重连');
  }, 3000);
}

// null: ordinary MJPEG console. A new object fences every entry, exit and stop.
// The ticket is only ever paired with its own decoded, displayed JPEG.
const byId = id => document.getElementById(id);
const kvmToggle = byId('kvm-toggle'), kvmHome = byId('kvm-home');
const kvmSend = byId('kvm-send'), kvmText = byId('kvm-text'), kvmNote = byId('kvm-note');
const validToken = value => typeof value === 'string' && /^[0-9a-f]{32}$/.test(value);
let kvm = null, framePending = false, composing = false, statusExpiry;

let readOnly = false;
function showLease(lease) {
  const badge = byId('b-lease');
  readOnly = lease?.read_only === true;
  badge.textContent = readOnly ? '只读任务：' + lease.label : '';
  badge.hidden = !readOnly;
  if (readOnly) {
    downInfo = null;
    if (kvm && !kvm.paused) kvmNote.textContent = '只读任务进行中，手动输入已暂停。';
  }
  for (const id of ['legacy-keys', 'legacy-text']) byId(id).inert = readOnly;
  kvmText.disabled = readOnly || !!kvm?.paused;
}

function switchKvm(next, reason) {
  clearTimeout(statusExpiry);
  retirePreview(reason);
  kvm = next;
  composing = false;
  kvmText.value = '';
  kvmNote.textContent = kvm?.paused ? reason : '点按或拖拽画面进行操作。';
  kvmHome.disabled = kvmSend.disabled = true;
  kvmText.disabled = readOnly || !!kvm?.paused;
  kvmToggle.disabled = false;
  kvmToggle.textContent = !kvm ? '手动 KVM · 无需模型 Key' : kvm.paused ? '恢复手动 KVM' : '返回普通控制台';
  byId('screen-label').textContent = kvm ? '手动 KVM · 点按 / 拖拽 (0x0D)' : '实时屏幕（点击 = Tap · 拖拽 = Swipe · 长按 = Hold）';
  byId('kvm-panel').style.display = kvm ? 'flex' : 'none';
  for (const id of ['legacy-keys', 'legacy-text', 'b-model', 'b-bt']) {
    byId(id).style.display = kvm ? 'none' : '';
  }
  byId('console-panel').style.display = kvm ? 'none' : 'flex';
  byId('b-ble').textContent = 'BLE HID: —';
  byId('b-ble').className = 'badge';
}

kvmToggle.addEventListener('click', () => {
  if (kvmToggle.disabled) return;
  switchKvm(kvm && !kvm.paused ? null : {revision: 0}, '等待有效画面…');
  pollStatus();
});

function pauseKvm(reason) {
  switchKvm({paused: true, revision: 0}, reason);
}

function canObserve() {
  return kvm && !kvm.paused && !kvm.writing && !document.hidden &&
    validToken(kvm.epoch) && performance.now() < kvm.bleUntil;
}

function canHome() {
  return !readOnly && canObserve();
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
  if (!kvm || kvm.paused) return;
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
  if (!document.hidden && kvm) pollKvmStatus();
});

async function pollKvmStatus() {
  const s = kvm;
  if (!s || s.paused || s.polling || s.writing || document.hidden) return;
  const started = performance.now(), revision = s.revision;
  s.polling = true;
  try {
    const r = await fetch('/api/kvm/status', {cache:'no-store', redirect:'error', signal:AbortSignal.timeout(2500)});
    const d = await r.json(), ap = d.screen;
    if (kvm !== s || s.revision !== revision) return;
    if (!r.ok || d.ok !== true || !validToken(d.control_epoch) || performance.now() >= started + 3000) throw Error();
    showLease(d.lease);
    if (s.epoch && s.epoch !== d.control_epoch) return pauseKvm('控制会话已变更，请确认后恢复');
    clearTimeout(statusExpiry);
    statusExpiry = setTimeout(() => clearKvmStatus('状态已过期'), started + 3000 - performance.now());
    s.epoch = d.control_epoch;
    s.bleUntil = d.ble_connected === true && d.busy === false ? started + 3000 : 0;
    kvmHome.disabled = !canHome();
    const ble = byId('b-ble');
    ble.textContent = 'BLE HID: ' + (d.ble_connected !== true ? '未连手机' : d.busy ? '忙碌' : '已连');
    ble.className = 'badge ' + (canObserve() ? 'ok' : 'warn');
    s.ready = canObserve() && d.ready === true && ap?.ready === true && ap.connected === true &&
      typeof ap.generation === 'string' && !!ap.generation && Number.isInteger(ap.age_ms) &&
      ap.age_ms >= 0 && performance.now() < started + 3000 - ap.age_ms;
    if (!s.ready) return retirePreview(canObserve() ? '无有效画面，请检查镜像或锁屏' : '等待 BLE HID 连接并空闲');
    if (s.generation !== ap.generation) retirePreview('等待新会话画面');
    s.generation = ap.generation;
    if (!s.frame) pollKvmFrame();
  } catch {
    if (kvm === s && s.revision === revision) clearKvmStatus('状态检查失败，正在重试');
  } finally {
    s.polling = false;
  }
}

async function pollKvmFrame() {
  const s = kvm;
  if (!s?.ready || framePending || !canObserve()) return;
  const started = performance.now(), revision = s.revision;
  const current = () => kvm === s && revision === s.revision;
  let url, timeout;
  framePending = true;
  try {
    const r = await fetch('/api/kvm/frame', {cache:'no-store', redirect:'error', signal:AbortSignal.timeout(2500)});
    if (!current()) return;
    const header = name => r.headers.get('X-Frame-' + name);
    const integer = name => /^[0-9]+$/.test(header(name)) ? Number(header(name)) : NaN;
    const id = header('Id'), width = integer('Width'), height = integer('Height');
    // Keep the displayed frame's 3 s freshness limit. The hub's separate
    // 15 s frame_id window does not extend a frozen preview or gesture.
    const deadline = started + 3000 - integer('Age-Ms');
    if (!r.ok || !validToken(id) || r.headers.get('Content-Type') !== 'image/jpeg' ||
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
    bAp.textContent = 'AirPlay: ' + width + '×' + height;
    bAp.className = 'badge ok';
    kvmSend.disabled = readOnly;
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
    method:'POST', redirect:'error', headers:{'Content-Type':'application/json'},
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

byId('kvm-stop').addEventListener('click', async () => {
  // Disarm synchronously, independent of any earlier write or the stop reply.
  pauseKvm('本页已暂停，正在请求急停…');
  const paused = kvm;
  kvmToggle.disabled = true;
  let confirmed = false;
  try {
    const d = await postKvm('stop', {});
    confirmed = d.ok && validToken(d.control_epoch);
  } catch {}
  if (kvm === paused) {
    if (confirmed) showLease(null);
    kvmNote.textContent = confirmed ? '已急停，请检查手机后再恢复' : '本页已暂停，无法确认设备急停，请检查手机';
    kvmToggle.disabled = false;
  }
});

async function kvmInput(action, frame) {
  const s = kvm;
  if (downInfo || !canHome() || (action.action !== 'home' && !canInput(frame))) return;
  const payload = {...action, control_epoch:s.epoch};
  if (frame) payload.frame_id = frame.id;
  s.writing = kvmToggle.disabled = kvmHome.disabled = true;
  retirePreview('等待操作后的新画面');
  kvmNote.textContent = '发送中…';
  try {
    const d = await postKvm('input', payload);
    if (s !== kvm) return;
    kvmNote.textContent = d.ok ? '操作已发送，请核对手机画面' : '操作被拒，请核对 BLE、屏幕方向与最新画面';
    if (d.ok && action.action === 'type' && kvmText.value === action.text) kvmText.value = '';
  } catch {
    if (s === kvm) pauseKvm('结果未知，已暂停。请先检查手机，未自动重试。');
  } finally {
    if (s === kvm) {
      s.writing = kvmToggle.disabled = false;
      kvmHome.disabled = !canHome();
      if (s.ready) pollKvmFrame();
    }
  }
}

kvmHome.addEventListener('click', () => kvmInput({action:'home'}));
kvmText.addEventListener('compositionstart', () => { composing = true; });
kvmText.addEventListener('compositionend', () => { composing = false; });
kvmSend.addEventListener('click', () => {
  if (composing || !canInput(kvm?.frame)) return;
  const text = kvmText.value;
  // UTF-16 code units, including surrogate pairs. Never send implicit Return.
  if (!text.length || text.length > 128 || /[\\p{Cc}\\p{Cs}\\p{Zl}\\p{Zp}]/u.test(text)) {
    kvmNote.textContent = '请输入 1–128 个 UTF-16 单元，不能含换行、控制符或不完整字符。';
    return;
  }
  return kvmInput({action:'type', text}, kvm.frame);
});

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
  if (kvm && downInfo?.id === ev.pointerId && !inside(ev, downInfo.bounds)) downInfo = null;
  const c = normCoord(ev);
  hud.textContent = `x: ${c.x}  y: ${c.y}`;
});

stage.addEventListener('pointerdown', (ev) => {
  if (ev.target !== img || ev.button !== 0 || downInfo || !img.naturalWidth ||
      img.style.display !== 'block' || performance.now() >= gestureUntil) return;
  const bounds = img.getBoundingClientRect();
  if (kvm && (!canInput(kvm.frame) || !inside(ev, bounds))) return;
  img.setPointerCapture(ev.pointerId);
  downInfo = { ...normCoord(ev), t: performance.now(), id: ev.pointerId, bounds, frame: kvm?.frame };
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
  if (kvm) {
    const bounds = img.getBoundingClientRect();
    if (!canInput(start.frame) || !inside(ev, bounds) ||
        ['top','left','width','height'].some(key => bounds[key] !== start.bounds[key])) return;
  }
  const up = normCoord(ev);
  const dt = performance.now() - start.t;
  const dist = Math.hypot(up.x - start.x, up.y - start.y);
  showRipple(up.px, up.py);
  if (dist > 35) {
    const swipe = {action:'swipe', x1:start.x, y1:start.y, x2:up.x, y2:up.y, ms:Math.min(600, Math.max(180, Math.round(dt)))};
    if (kvm) return kvmInput(swipe, start.frame);
    await hidAct(swipe);
  } else if (kvm) {
    return kvmInput({action:'tap', x:start.x, y:start.y}, start.frame);
  } else if (dt >= 520) {
    await hidAct({ action: 'hold', x: start.x, y: start.y, ms: Math.min(2000, Math.round(dt)) });
  } else {
    await hidAct({ action: 'tap', x: start.x, y: start.y });
  }
});

async function hidAct(payload) {
  if (kvm || readOnly) return;
  try {
    const r = await fetch('/api/hid', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload) });
    const d = await r.json();
    if (payload.action === 'type') appendLog(logBox, d.ok ? '[HID] 已发送文字' : '[HID] 文字发送失败');
    else appendLog(logBox, `[HID] ${d.cmd || payload.action} -> ${d.ok ? 'OK' : 'ERR'} (${d.rtt_ms ?? '-'} ms) ${d.reply || d.error || ''}`);
    pollStatus();
  } catch (e) { appendLog(logBox, payload.action === 'type' ? '[HID] 文字发送失败' : `[HID] Error: ${e}`); }
}

async function sendText(enter) {
  if (kvm || readOnly) return;
  const inp = document.getElementById('type-input');
  const text = inp.value;
  if (!text) return;
  inp.value = '';
  await hidAct({ action: 'type', text, enter });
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
  const r = await fetch('/api/call/start', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ target, brief, channel, audio_mode, voice, web_search, wait_for_answer, auto_dial: channel !== 'manual' }),
  });
  const d = await r.json();
  if (!d.ok) {
    appendLog(callLog, `[CALL] 启动失败: ${d.error}`);
  } else {
    callLog.textContent = `[CALL] 已启动 ${d.call_id} (${d.voice_model}, search=${d.web_search}, audio=${d.audio_mode})\\n`;
    if (d.dial && !d.dial.ok) appendLog(callLog, `[DIAL] 屏幕拨号提示: ${d.dial.error}`);
  }
  pollStatus();
}

async function stopCall(hangup) {
  await fetch('/api/call/stop', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({hangup_device: !!hangup}) });
  pollStatus();
}

async function hangupDevice() {
  const r = await fetch('/api/call/hangup', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
  const d = await r.json();
  appendLog(callLog, `[HANGUP] ok=${d.ok} stage=${d.stage || '-'} attempts=${(d.attempts||[]).length} ${d.error || ''}`);
  pollStatus();
}

async function openCallGate() {
  await fetch('/api/call/open-gate', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
  pollStatus();
}

async function sendNudge() {
  const inp = document.getElementById('nudge-input');
  const text = inp.value.trim();
  if (!text) return;
  inp.value = '';
  await fetch('/api/call/nudge', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({text}) });
  pollStatus();
}

async function sendDtmf() {
  const inp = document.getElementById('dtmf-input');
  const digits = inp.value.trim();
  if (!digits) return;
  inp.value = '';
  await fetch('/api/call/dtmf', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({digits}) });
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
  else logBox.textContent = `[RUN] 已启动 ${d.run_id}: ${goal}\\n`;
  pollStatus();
}

async function stopRun() {
  await fetch('/api/stop', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
  pollStatus();
}

function appendLog(box, line) {
  box.textContent += (box.textContent ? '\\n' : '') + line;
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
let polling = false;
async function pollStatus() {
  if (kvm) return pollKvmStatus();
  if (polling) return;
  polling = true;
  const current = img;
  const started = performance.now();
  try {
    const r = await fetch('/api/status', {signal: AbortSignal.timeout(3000)});
    if (!r.ok) throw Error('status unavailable');
    const d = await r.json();
    if (kvm) return;
    const ap = d.screen || {};
    const hid = d.hid || {};
    const audio = d.audio || {};
    const bt = (audio.bluetooth || {}).controller || {};
    const pw = audio.pipewire || {};

    document.getElementById('ap-name').textContent = ap.airplay_name || 'iPhoneHub';
    document.getElementById('bt-name').textContent = bt.name || 'your-linux-host';

    showLease(d.lease);
    if (current === img) updatePreview(ap, !readOnly && d.ready, started);

    const bBle = document.getElementById('b-ble');
    if (hid.ok && hid.ble_connected) {
      bBle.className = 'badge ok';
      bBle.textContent = `BLE HID: 已连 · orient=${hid.orient}`;
    } else {
      bBle.className = 'badge err';
      bBle.textContent = hid.ok ? 'BLE HID: 未连手机' : 'ESP32: 串口未就绪';
    }

    const bBt = document.getElementById('b-bt');
    const flag = x => x === true ? '就绪' : x === false ? '未就绪' : '未知';
    const duplex = audio.hfp_link_ready === true && pw.hfp_call_active === true;
    bBt.className = 'badge ' + (duplex ? 'ok' : 'warn');
    bBt.textContent = `BT HFP: 主机${flag(audio.bt_audio_ready)} · 手机链路${flag(audio.hfp_link_ready)}`;
    document.getElementById('bt-detail').textContent =
      `手机→主机:${flag(pw.from_phone_ready)} · 主机→手机:${flag(pw.to_phone_ready)}` +
      (bt.discoverable ? ' · 可发现配对中' : '');

    const m = d.models || {};
    document.getElementById('b-model').textContent = `${m.decisions_model} Jev + ${m.plan_model} + ${m.voice_model}`;

    const job = d.job || {};
    const jb = document.getElementById('job-badge');
    jb.textContent = job.status || 'idle';
    jb.className = 'badge ' + (job.running ? 'info' : (job.status === 'done' ? 'ok' : (job.status === 'error' ? 'err' : '')));
    document.getElementById('btn-run').disabled = readOnly || !!job.running;
    document.getElementById('btn-stop').disabled = !job.running;

    if (d.events && d.events.length && (job.running || d.events.length !== lastEventCount)) {
      logBox.textContent = d.events.map(formatEvent).join('\\n');
      logBox.scrollTop = logBox.scrollHeight;
      if (lastEventCount > 0 && !job.running) loadRuns();
      lastEventCount = d.events.length;
    }

    const call = audio.call || {};
    const cb = document.getElementById('call-badge');
    cb.textContent = call.active ? `${call.state} (gate:${call.gate_state} rms:${call.caller_rms||0})` : (call.state || 'idle');
    cb.className = 'badge ' + (call.state === 'live' ? 'ok' : (call.active ? 'warn' : (call.state === 'error' ? 'err' : '')));
    document.getElementById('btn-call-start').disabled = readOnly || !!call.active;
    document.getElementById('btn-call-stop').disabled = !call.active;
    document.getElementById('btn-call-gate').disabled = !(call.active && call.gate_state === 'armed');

    const tr = call.transcript || [];
    if (tr.length && (call.active || tr.length !== lastCallLineCount)) {
      callLog.textContent = tr.map(formatTranscript).join('\\n');
      callLog.scrollTop = callLog.scrollHeight;
      if (lastCallLineCount > 0 && !call.active) loadRuns();
      lastCallLineCount = tr.length;
    }
  } catch (e) {
    if (!kvm) {
      for (const id of ['b-bt', 'bt-detail', 'call-badge']) {
        document.getElementById(id).className = 'badge warn';
        document.getElementById(id).textContent = '音频状态未知';
      }
      document.getElementById('btn-call-gate').disabled = true;
      if (current === img) retirePreview('状态检查失败，正在重试');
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
</script>
</body>
</html>
"""
