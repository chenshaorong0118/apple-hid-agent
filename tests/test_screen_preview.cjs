// node --test tests/test_screen_preview.cjs — exercise the shipped script, no network or npm.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {execFileSync} = require('node:child_process');
const html = execFileSync('python3', ['-I', '-X', 'utf8', '-c',
  "import runpy,sys; print(runpy.run_path(sys.argv[1])['WEB_UI_HTML'])",
  require.resolve('../src/iphone_hub/web_ui.py')], {encoding: 'utf8'});
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const live = {airplay_connected: true, has_frame: true, frame_state: 'live', frame_age_ms: 20};
const status = (screen = live, ready = true) => ({ok: true, json: async () => ({screen, ready})});

async function page(kvmFetch, runs = []) {
  const urls = new Map(), listeners = {};
  let serial = 0;
  const bounds = {top: 0, left: 0, width: 100, height: 200};
  const elements = new Map(), posts = [], timers = new Map();
  let now = 0, response = status(), polls = 0;
  function element(id) {
    const handlers = {};
    return {
      id, style: {}, naturalWidth: 0,
      hasAttribute(key) { return Object.hasOwn(this, key); },
      removeAttribute(key) { delete this[key]; },
      cloneNode() { return element(id); }, replaceWith(node) { elements.set(id, node); },
      setPointerCapture() {}, remove() {},
      children:[], replaceChildren() { this.children = []; }, appendChild(child) { this.children.push(child); },
      getBoundingClientRect() { return {...bounds}; },
      async decode() {
        const image = urls.get(this.src);
        await image.delay;
        if (image.corrupt) throw Error('decode');
        this.naturalWidth = image.width;
        this.naturalHeight = image.height;
      },
      addEventListener(name, cb) { handlers[name] = cb; },
      emit(name, data = {}) {
        if (name === 'load') this.naturalWidth = 100;
        const event = {target: this, pointerId: 3, button: 0, clientX: 10, clientY: 40, ...data};
        (this['on' + name] || handlers[name])?.(event);
        if (this === get('screen')) get('stage').emit(name, event);
      },
    };
  }
  function get(id) {
    if (!elements.has(id)) elements.set(id, element(id));
    return elements.get(id);
  }
  const ctx = {
    document: {getElementById: get, createElement: element,
      addEventListener(name, cb) { listeners[name] = cb; }},
    addEventListener(name, cb) { listeners[name] = cb; },
    location: {search: '', hostname: '127.0.0.1'},
    URL: {
      createObjectURL(blob) { const url = 'blob:' + (++serial); urls.set(url, blob); return url; },
      revokeObjectURL(url) { urls.delete(url); },
    },
    URLSearchParams, AbortSignal, performance: {now: () => now},
    setInterval() {},
    setTimeout(cb, ms) { timers.set(cb, now + ms); return cb; },
    clearTimeout(cb) { timers.delete(cb); },
    async fetch(path, opts) {
      if (path === '/api/status') { polls++; return response; }
      if (path === '/api/hid') posts.push(JSON.parse(opts.body));
      if (path.startsWith('/api/kvm/')) return kvmFetch(path, opts);
      return {ok: true, json: async () => path === '/api/runs' ? runs : {ok: true}};
    },
  };
  const initial = html.match(/<img id="screen" src="([^"]+)"/);
  if (initial) get("screen").src = initial[1];
  const meta = get('hub-operator-token');
  meta.content = 'operator-page-token';
  meta.remove = () => { meta.removed = true; elements.delete('hub-operator-token'); };
  vm.runInNewContext(script, ctx);
  await new Promise(setImmediate);
  return {
    get, posts, img: () => get('screen'), polls: () => polls,
    urls, bounds, ctx,
    visibility(hidden) { ctx.document.hidden = hidden; listeners.visibilitychange(); },
    blur() { listeners.blur(); },
    keydown(ev) { listeners.keydown?.(ev); },
    poll(next = status()) { response = next; return ctx.pollStatus(); },
    advance(ms) {
      now += ms;
      for (const [cb, due] of timers) if (due <= now) { timers.delete(cb); cb(); }
    },
  };
}

// Same embedded script and pointer handlers. Fake only network, image decoding,
// layout, object URLs and the clock. No SDK, model key, hardware or browser.
const tick = () => new Promise(setImmediate);
const epoch = 'e'.repeat(32), epoch2 = 'f'.repeat(32);
const session = {ready:true, connected:true, generation:'15', age_ms:10};
const json = (d, status = 200) => ({ok:status === 200, status, json:async () => d});
function deferred() {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return {promise, resolve};
}
async function manual(auto = true) {
  const api = {
    status:{ok:true, screen:session, ready:true, ble_connected:true, busy:false, control_epoch:epoch},
    picture:{width:100, height:200}, headers:{}, inputs:[], stops:[], reads:[], serial:0,
  };
  const p = await page(async (path, opts) => {
    api.reads.push([path, opts]);
    if (path === '/api/kvm/status') return json(api.status);
    if (path === '/api/kvm/frame') {
      const image = api.picture;
      const headers = {
        'Content-Type':'image/jpeg', 'X-Frame-Id':(++api.serial).toString(16).padStart(32, '0'),
        'X-Frame-Age-Ms':'10', 'X-Frame-Generation':api.status.screen.generation,
        'X-Frame-Width':String(image.width), 'X-Frame-Height':String(image.height),
        'X-Control-Epoch':api.status.control_epoch, ...api.headers,
      };
      if (opts.headers['X-Ticket-Pool'] === 'observer') {
        delete headers['X-Frame-Id'];
        headers['X-Frame-Read-Only'] = 'true';
      }
      return {ok:true, headers:{get:key => headers[key] ?? null}, blob:async () => image};
    }
    const body = JSON.parse(opts.body);
    if (path === '/api/kvm/stop') {
      api.stops.push(body);
      return api.stop ?? json({ok:true, control_epoch:epoch2});
    }
    if (path === '/api/kvm/rearm') {
      api.recovery = body;
      return api.rearm ?? json({ok:false}, 403);
    }
    if (path === '/api/kvm/confirm-device') {
      api.confirmation = body;
      return json({ok:true, device_association:{operator_confirmed:true}});
    }
    assert.equal(path, '/api/kvm/input');
    api.inputs.push(body);
    return api.reply ?? json({ok:true, action:body.action, outcome_unknown:false});
  });
  const click = async id => { p.get('kvm-' + id).emit('click'); await tick(); };
  if (auto) await click('toggle');
  return Object.assign(p, {api, click, frame:() => p.ctx.pollKvmFrame(), refresh:async () => { await p.poll(); await tick(); }});
}

const consoleStatus = (screen = {}, extra = {}) => json({
  screen:{...live, frame_generation:'15', ...screen}, ready:true, control_epoch:epoch,
  hid:{ok:true, ble_connected:true}, control_capabilities:{operator_device_confirmation:true}, ...extra,
});
async function consolePage() {
  const p = await manual(false);
  await p.poll(consoleStatus());
  await tick();
  return p;
}

test('default console pins the displayed ticket for tap, swipe, hold and quick actions', async () => {
  const p = await consolePage(), {api} = p;
  assert.doesNotMatch(script, /\/api\/hid|\/api\/stream\.mjpg/);
  for (const [duration, y, action] of [
    [40, 40, {action:'tap', x:100, y:200}],
    [320, 160, {action:'swipe', x1:100, y1:200, x2:100, y2:800, ms:320}],
    [800, 40, {action:'hold', x:100, y:200, ms:800}],
  ]) {
    const img = p.img(), id = api.serial;
    img.emit('pointerdown'); await p.frame();
    assert.equal(p.img(), img);
    p.advance(duration); img.emit('pointerup', {clientY:y}); await tick();
    assert.deepEqual(api.inputs.at(-1), {...action, frame_id:id.toString(16).padStart(32,'0'), control_epoch:epoch});
  }
  const buttons = [...html.matchAll(/onclick="hidAct\(([^"]+)\)"/g)];
  assert.equal(buttons.length, 9);
  for (const [, source] of buttons) {
    const action = vm.runInNewContext('(' + source + ')');
    const frame_id = api.serial.toString(16).padStart(32,'0');
    await p.ctx.hidAct(action);
    assert.deepEqual(api.inputs.at(-1), {...action, frame_id, control_epoch:epoch});
  }
  assert.ok(api.reads.filter(([path]) => path.endsWith('/frame')).every(([,opts]) => opts.headers['X-Ticket-Pool'] === 'web'));
  assert.deepEqual(p.posts, []);
});

test('default text validates before dispatch and Enter needs a second displayed ticket', async () => {
  const p = await consolePage(), field = p.get('type-input');
  assert.match(html, /<textarea id="type-input"/);
  for (const invalid of ['hello\nworld', '\r', '\t', '\u2028', 'x'.repeat(129)]) {
    field.value = invalid;
    await p.ctx.sendText(true);
  }
  assert.deepEqual(p.api.inputs, []);
  field.value = 'hello';
  await p.ctx.sendText(true);
  assert.deepEqual(p.api.inputs, [
    {action:'type', text:'hello', frame_id:'1'.padStart(32,'0'), control_epoch:epoch},
    {action:'enter', frame_id:'2'.padStart(32,'0'), control_epoch:epoch},
  ]);
  assert.equal(field.value, '');
  field.value = 'again';
  p.api.headers = {'X-Frame-Generation':'16'};
  await p.ctx.sendText(true);
  assert.equal(p.api.inputs.length, 3);
  assert.equal(p.api.inputs.at(-1).action, 'type');
  assert.deepEqual(p.posts, []);
});

test('stop or epoch change between default text and Enter withholds the key', async () => {
  for (const stop of [true, false]) {
    const p = await consolePage(), write = deferred();
    p.api.reply = write.promise;
    p.get('type-input').value = 'hello';
    const sending = p.ctx.sendText(true);
    if (stop) await p.click('stop');
    else p.api.headers = {'X-Control-Epoch':epoch2};
    write.resolve(json({ok:true, action:'type', outcome_unknown:false}));
    await sending;
    assert.deepEqual(p.api.inputs.map(x => x.action), ['type']);
    assert.equal(p.urls.size, 0);
  }
});

test('default preview rejects stale, disconnected, hidden, stopped and superseded input', async () => {
  const p = await consolePage();
  for (const bad of [
    consoleStatus({airplay_connected:false}), consoleStatus({has_frame:false}),
    consoleStatus({frame_state:'black'}), consoleStatus({frame_state:'waiting_new_frame'}),
    consoleStatus({frame_age_ms:-1}), consoleStatus({frame_age_ms:3100}),
    consoleStatus({frame_generation:'16'}), consoleStatus({}, {ready:false}),
    consoleStatus({}, {lease:{read_only:true,label:'view'}}), {ok:false},
  ]) {
    const old = p.img();
    old.emit('pointerdown');
    await p.poll(bad); await tick();
    await p.ctx.hidAct({action:'home'});
    await p.poll(consoleStatus()); await tick();
    old.emit('pointerup'); p.img().emit('pointerup');
  }
  p.img().emit('pointerdown');
  const wait = deferred(), pending = p.poll(wait.promise);
  p.advance(3001); p.img().emit('pointerup');
  wait.resolve(consoleStatus()); await pending;
  assert.equal(p.urls.size, 0);
  await p.poll(consoleStatus()); await tick();
  p.visibility(true); await p.ctx.hidAct({action:'home'});
  p.visibility(false); await tick();
  await p.click('stop'); await p.ctx.hidAct({action:'home'});
  assert.deepEqual(p.api.inputs, []);
  assert.deepEqual(p.posts, []);
});

test('zero-key manual entry binds gestures to the displayed JPEG, never legacy HID or the next ticket', async () => {
  const p = await manual(), {api} = p;
  assert.match(html, /id="kvm-toggle"[^>]*>手动 KVM · 无需模型 Key/);
  assert.equal(p.get('legacy-keys').style.display, 'none');
  assert.equal(p.get('console-panel').style.display, 'none');
  assert.deepEqual(api.reads.map(([path]) => path), ['/api/kvm/status','/api/kvm/frame']);
  assert.equal(p.urls.size, 1);
  await p.ctx.hidAct({action:'home'});
  const start = p.img();
  start.emit('pointerdown');
  await p.frame(); // GET #2 decoded during drag, same shape; don't replace #1
  assert.equal(p.img(), start);
  assert.equal(p.urls.size, 1);
  p.advance(320); start.emit('pointerup', {clientY:160}); await tick();
  assert.deepEqual(api.inputs, [{action:'swipe', x1:100, y1:200, x2:100, y2:800,
    ms:320, frame_id:'1'.padStart(32,'0'), control_epoch:epoch}]);
  assert.equal(api.serial, 3);
  p.img().emit('pointerdown'); p.img().emit('pointerup'); await tick();
  assert.deepEqual(api.inputs[1], {action:'tap', x:100, y:200, frame_id:'3'.padStart(32,'0'), control_epoch:epoch});
  assert.equal(p.posts.length, 0);
  assert.ok(api.reads.every(([path, opts]) => !path.includes('?') && opts.signal && opts.redirect === 'error'));
  await p.click('toggle');
  assert.equal(p.urls.size, 0);
  assert.equal(p.img().hasAttribute('src'), false);
});

test('0x10 preserves whitespace, Chinese, Emoji and IME; rejects controls, invalid Unicode and oversized text without echo', async () => {
  const p = await manual(), input = p.get('kvm-text');
  const text = ' 繁简 👩‍💻 ';
  input.value = text;
  input.emit('compositionstart'); await p.click('send');
  input.emit('compositionend'); input.emit('keydown', {key:'Enter'});
  assert.equal(p.api.inputs.length, 0);
  for (const invalid of ['', 'a\nb', '\u0000', '\x7f', '\u0099', '\u2029', '\ud800', '🍪'.repeat(64) + 'a']) {
    input.value = invalid;
    await p.click('send');
    assert.match(p.get('kvm-note').textContent, /128/);
  }
  assert.equal(p.api.inputs.length, 0);
  input.value = text;
  p.api.reply = json({ok:true, action:'type', outcome_unknown:false, reply:text});
  await p.click('send');
  assert.deepEqual(p.api.inputs, [{action:'type', text, frame_id:'1'.padStart(32,'0'), control_epoch:epoch}]);
  assert.equal(input.value, '');
  input.value = '🍪'.repeat(64);
  p.api.reply = json({ok:false, error:text}, 400);
  await p.click('send');
  assert.equal(p.api.inputs[1].text.length, 128);
  for (const id of ['kvm-note','log-box','call-log']) assert.ok(!(p.get(id).textContent || '').includes(text));
  assert.equal(p.posts.length, 0);
});

test('no manual input before decode; only one frame request; late decode cannot restore paused or expired image', async () => {
  const p = await manual(false), wait = deferred();
  p.api.picture.delay = wait.promise;
  await p.click('toggle');
  await p.frame(); await p.frame();
  assert.equal(p.api.serial, 1);
  p.img().emit('pointerdown'); p.img().emit('pointerup');
  p.get('kvm-text').value = 'test'; await p.click('send');
  p.advance(3001); await tick(); wait.resolve(); await tick();
  assert.equal(p.urls.size, 0);
  assert.equal(p.img().hasAttribute('src'), false);
  assert.deepEqual(p.api.inputs, []);
  await p.refresh();
  assert.equal(p.urls.size, 1);
  const late = deferred();
  p.api.picture.delay = late.promise;
  const pending = p.frame();
  await tick(); await p.click('stop');
  late.resolve(); await pending;
  assert.equal(p.img().hasAttribute('src'), false);
  assert.equal(p.urls.size, 0);
  assert.deepEqual(p.api.stops, [{}]);
  const note = p.get('kvm-note');
  assert.match(note.textContent, /已请求停止.*不会挂断电话/);
  const stopping = active => json({job:{running:false}, audio:{call:{active}}});
  await p.poll(stopping(true));
  assert.match(note.textContent, /已请求停止/);
  await p.poll(stopping(false));
  assert.match(note.textContent, /已停止.*不会挂断电话/);
});

test('latched stop keeps preview read-only until explicit one-click local rearm', async () => {
  const p = await manual(), {api} = p;
  api.stop = json({ok:true, stopped:true, control_epoch:epoch2});
  await p.click('stop');
  api.status = {...api.status, ready:false, stopped:true, control_epoch:epoch2};
  await p.refresh();
  assert.equal(p.get('kvm-operator').hidden, false);
  assert.ok(p.img().src);
  await p.click('toggle');
  await p.click('home');
  p.img().emit('pointerdown'); p.img().emit('pointerup');
  assert.deepEqual(api.inputs, []);
  assert.equal(api.recovery, undefined);
  api.rearm = json({ok:false, error:'Operator access required'}, 403);
  await p.click('rearm');
  assert.equal(p.get('kvm-operator').hidden, false);
  api.status = {...api.status, ready:true, stopped:false, control_epoch:epoch};
  api.rearm = json({ok:true, stopped:false, control_epoch:epoch});
  await p.click('rearm');
  assert.deepEqual(api.recovery, {operator_token:'operator-page-token', control_epoch:epoch2});
  assert.equal(p.get('kvm-operator').hidden, true);
  assert.deepEqual(api.inputs, []);
  await p.click('home');
  assert.equal(api.inputs.length, 1);
  assert.equal(api.inputs[0].control_epoch, epoch);
});

test('press cannot cross expiry, image rotation, network loss or generation boundary', async () => {
  const p = await manual(), {api} = p;
  p.img().emit('pointerdown'); p.advance(2991); p.img().emit('pointerup');
  assert.equal(p.urls.size, 0);
  await p.refresh();
  p.img().emit('pointerdown'); api.picture = {width:200, height:100}; await p.frame();
  p.img().emit('pointerup');
  for (const bad of [
    {screen:{...session, generation:'16'}}, {screen:{...session, connected:false}},
    {screen:{...session, age_ms:3001}}, {screen:{...session, ready:false}}, {ble_connected:false},
    {busy:true}, {ok:false}, {ready:false},
  ]) {
    const before = p.img(), status = api.status;
    before.emit('pointerdown');
    api.status = {...status, ...bad}; await p.refresh();
    api.status = status; await p.refresh();
    assert.notEqual(p.img(), before);
    before.emit('pointerup'); p.img().emit('pointerup');
  }
  assert.deepEqual(api.inputs, []);
  assert.deepEqual(p.posts, []);
});

test('manual pointer must stay on the same bounds and cannot survive blur, hidden page, or capture loss', async () => {
  const p = await manual();
  const img = p.img();
  img.emit('pointerdown', {clientX:-1}); img.emit('pointerup');
  img.emit('pointerdown'); img.emit('pointerup', {clientY:202});
  img.emit('pointerdown'); img.emit('pointermove', {clientY:203}); img.emit('pointerup');
  img.emit('pointerdown'); p.bounds.width = 98; img.emit('pointerup');
  for (const e of ['lostpointercapture','pointercancel']) {
    img.emit('pointerdown'); img.emit(e); img.emit('pointerup');
  }
  img.emit('pointerdown'); p.blur(); await p.refresh(); p.img().emit('pointerup');
  p.img().emit('pointerdown'); p.visibility(true); await p.refresh();
  assert.equal(p.urls.size, 0);
  p.visibility(false); await tick(); p.img().emit('pointerup');
  assert.deepEqual(p.api.inputs, []);
});

test('black: no type or tap; Home needs fresh BLE, idle, epoch; changing epoch requires explicit re-entry', async () => {
  const p = await manual(), {api} = p;
  api.status.screen = {...session, ready:false, age_ms:null};
  api.status.ready = false;
  await p.refresh();
  assert.equal(p.urls.size, 0);
  p.get('kvm-text').value = 'a';
  await p.click('send'); await p.click('home');
  assert.deepEqual(api.inputs, [{action:'home', control_epoch:epoch}]);
  for (const blocked of [{busy:true}, {ble_connected:false}, {control_epoch:null}]) {
    const old = api.status;
    api.status = {...old, ...blocked}; await p.refresh(); await p.click('home'); api.status = old;
  }
  await p.refresh(); p.advance(3001); await p.click('home');
  api.status.control_epoch = epoch2; await p.refresh(); await p.refresh(); await p.click('home');
  assert.equal(api.inputs.length, 1);
  await p.click('toggle'); await p.click('home');
  assert.deepEqual(api.inputs[1], {action:'home', control_epoch:epoch2});
});

test('a 15 s server ticket does not keep a 3 s displayed frame or pinned gesture alive', async () => {
  const p = await manual();
  const old = p.img();
  old.emit('pointerdown');
  p.advance(2000);
  await p.refresh(); // Healthy poll cannot extend the old preview deadline.
  await p.frame(); // Same-size decoded JPEG cannot replace a pinned gesture.
  assert.equal(p.img(), old);
  p.advance(1001);
  assert.equal(p.urls.size, 0);
  assert.equal(p.get('kvm-send').disabled, true);
  await p.frame();
  assert.notEqual(p.img(), old);
  old.emit('pointerup');
  p.img().emit('pointerup');
  assert.equal(p.api.inputs.length, 0);
  p.img().emit('pointerdown');
  p.img().emit('pointerup');
  await tick();
  assert.equal(p.api.inputs[0].frame_id, '3'.padStart(32, '0'));
});

test('bad JPEG, mismatched metadata and stale headers invalidate preview and gesture', async () => {
  const p = await manual(), {api} = p;
  for (const bad of [
    {'Content-Type':'text/html'}, {'X-Frame-Id':null}, {'X-Frame-Generation':'14'}, {'X-Frame-Width':'200'},
    {'X-Frame-Age-Ms':null}, {'X-Frame-Age-Ms':'-10'}, {'X-Frame-Age-Ms':'3001'}, {corrupt:true},
  ]) {
    p.img().emit('pointerdown');
    api.picture.corrupt = !!bad.corrupt;
    api.headers = bad;
    await p.frame();
    assert.equal(p.urls.size, 0);
    api.picture.corrupt = false; api.headers = {};
    await p.refresh(); p.img().emit('pointerup');
  }
  assert.deepEqual(api.inputs, []);
});

test('stop beats a pending write even if stop fails; no legacy fallback or automatic resume', async () => {
  const p = await manual(), {api} = p, write = deferred(), stop = deferred();
  api.reply = write.promise;
  api.stop = stop.promise;
  p.img().emit('pointerdown'); p.img().emit('pointerup');
  await p.click('home'); await p.click('stop'); await p.click('toggle');
  assert.equal(p.urls.size, 0);
  assert.match(p.get('kvm-toggle').textContent, /恢复/);
  stop.resolve(json({ok:false}, 503));
  write.resolve(json({ok:true, action:'tap', outcome_unknown:false}));
  await tick(); await p.refresh(); await p.frame(); await p.click('home'); await p.ctx.hidAct({action:'home'});
  assert.match(p.get('kvm-note').textContent, /无法确认/);
  assert.equal(api.inputs.length, 1);
  assert.equal(api.serial, 1);
  assert.deepEqual(p.posts, []);
  await p.click('toggle');
  assert.equal(api.serial, 2);
});

test('unconfirmed result pauses without retry; a pre-write in-flight frame is never reused', async () => {
  const p = await manual(), {api} = p, delayed = deferred();
  api.picture.delay = delayed.promise;
  const pending = p.frame();
  await tick();
  p.img().emit('pointerdown'); p.img().emit('pointerup');
  await tick(); delayed.resolve(); await pending;
  assert.equal(p.urls.size, 0);
  await p.frame();
  api.reply = json({ok:false, outcome_unknown:true}, 400);
  p.img().emit('pointerdown'); p.img().emit('pointerup');
  await tick(); await p.refresh(); await p.frame(); await p.click('home');
  assert.equal(api.inputs.length, 2);
  assert.equal(api.inputs[1].frame_id, '3'.padStart(32,'0'));
  assert.match(p.get('kvm-note').textContent, /未自动重试/);
  assert.equal(p.urls.size, 0);
});

test('history beside manual controls renders goals and status literally', async () => {
  const goal = '备忘录 <草稿> “A & B”';
  const p = await page(undefined, [{goal, status:'<完成>', duration_s:2, kind:'call', rounds:3}]);
  const [row] = p.get('runs-list').children;
  assert.equal(row.children[0].textContent, goal);
  assert.equal(row.children[0].title, goal);
  assert.equal(row.children[1].textContent, '<完成> · 2s · 对话3句/搜0次');
  assert.equal(row.children[0].innerHTML, undefined);
});

test('a confirmed negative dispatch is not a timeout; malformed or ambiguous replies pause without retries', async () => {
  const p = await manual(), {api} = p;
  for (const code of [200, 409]) {
    api.reply = json({ok:false, action:'home', outcome_unknown:false}, code);
    await p.click('home');
    assert.match(p.get('kvm-note').textContent, /操作被拒/);
    assert.equal(p.urls.size, 1);
  }
  assert.equal(api.inputs.length, 2);
  for (const reply of [
    json({ok:false, action:'home', outcome_unknown:true}, 503),
    json({ok:true, action:'tap', outcome_unknown:false}),
    json({ok:true, action:'home'}),
    json({ok:false}),
    {ok:false, status:502, json:async () => { throw Error(); }},
  ]) {
    api.reply = reply;
    const before = api.inputs.length;
    await p.click('home'); await p.refresh(); await p.click('home');
    assert.match(p.get('kvm-note').textContent, /结果未知/);
    assert.equal(api.inputs.length, before + 1);
    await p.click('toggle');
  }
});

test('HFP shows host, selected link and each route independently; stale audio labels clear', async () => {
  const p = await page();
  const audio = {
    bt_audio_ready: true, hfp_link_ready: null,
    bluetooth: {connected_devices: [{name: 'unrelated-headset'}]},
    pipewire: {virtual_sinks_ready: true, hfp_call_active: false},
  };
  const probe = () => p.poll({ok: true, json: async () => ({screen: live, ready: true, audio})});
  await probe();
  assert.match(p.get('b-bt').textContent, /主机就绪 · 手机链路未知/);
  assert.doesNotMatch(p.get('b-bt').textContent, /unrelated/);
  audio.hfp_link_ready = true;
  Object.assign(audio.pipewire, {from_phone_ready: true, to_phone_ready: false});
  await probe();
  assert.match(p.get('bt-detail').textContent, /手机→主机:就绪 · 主机→手机:未就绪/);
  assert.notEqual(p.get('b-bt').className, 'badge ok');
  Object.assign(audio.pipewire, {to_phone_ready: true, hfp_call_active: true});
  await probe();
  assert.equal(p.get('b-bt').className, 'badge ok');
  assert.doesNotMatch(p.get('b-bt').textContent, /接听/);
  await p.poll({ok: false});
  for (const id of ['b-bt', 'bt-detail', 'call-badge']) assert.match(p.get(id).textContent, /未知/);
});

test('read-only task label uses text and permits viewing but not HID or stale pointer-up', async () => {
  const lease = {read_only:true, label:'资料 <img onerror=1>'};
  const p = await page(), badge = p.get('b-lease');
  p.img().emit('load'); p.img().emit('pointerdown');
  await p.poll(json({ready:true, screen:live, lease}));
  assert.equal(badge.textContent, '只读任务：' + lease.label);
  assert.equal(badge.hidden, false);
  assert.equal(badge.innerHTML, undefined);
  assert.equal(p.get('btn-run').disabled, true);
  await p.ctx.hidAct({action:'home'});
  await p.poll();
  assert.equal(badge.hidden, true);
  p.img().emit('pointerup');
  assert.deepEqual(p.posts, []);

  const k = await manual(false);
  k.api.status.lease = lease;
  await k.click('toggle');
  assert.equal(k.get('b-lease').textContent, '只读任务：' + lease.label);
  assert.equal(k.img().style.display, 'block');
  assert.match(k.get('kvm-note').textContent, /只读/);
  for (const id of ['kvm-send', 'kvm-text', 'kvm-home']) assert.equal(k.get(id).disabled, true);
  k.img().emit('pointerdown'); k.img().emit('pointerup');
  await k.click('home');
  assert.deepEqual(k.api.inputs, []);
  await k.click('stop');
  assert.deepEqual(k.api.stops, [{}]);
  assert.equal(k.get('b-lease').hidden, true);
});

test('Escape triggers emergency stop and connection_states refines BLE/HFP badges', async () => {
  const k = await manual();
  k.keydown({key: 'Escape', isComposing: true});
  await tick();
  assert.deepEqual(k.api.stops, []);
  k.keydown({key: 'Escape', repeat: false, isComposing: false});
  await tick();
  await tick();
  assert.deepEqual(k.api.stops, [{}]);
  assert.match(k.get('kvm-note').textContent, /已请求停止/);

  const p = await page();
  await p.poll(json({
    ready: false,
    control_epoch: epoch,
    screen: {...live, frame_generation: '15'},
    hid: {ok: false, ble_connected: false},
    audio: {bt_audio_ready: true, hfp_link_ready: true, pipewire: {hfp_call_active: true}},
    connection_states: {airplay: 'stale', ble: 'no_board', hfp: 'active'},
  }));
  assert.equal(p.get('b-ble').textContent, 'BLE HID: 未接开发板');
  assert.match(p.get('b-bt').textContent, /通话中/);
});


test('operator confirmation requires an advertised local audio bridge', async () => {
  const p = await consolePage();
  assert.equal(p.get('confirm-device').disabled, false);
  for (const caps of [{operator_device_confirmation:false}, undefined]) {
    await p.poll(consoleStatus({}, {control_capabilities:caps}));
    assert.equal(p.get('confirm-device').disabled, true);
    p.get('confirm-device').emit('click');
    await tick();
    assert.equal(p.api.confirmation, undefined);
  }
});

test('operator confirmation consumes only the displayed ticket without exposing the page token', async () => {
  const p = await consolePage();
  const key = 'operator-page-token';
  assert.equal(p.get('hub-operator-token').content, undefined);
  p.get('confirm-device').emit('click');
  await tick();
  assert.deepEqual(p.api.confirmation, {operator_token:key, control_epoch:epoch, frame_id:'1'.padStart(32, '0')});
  assert.equal(p.api.inputs.length, 0);
  for (const id of ['call-log','log-box','confirm-note','kvm-note']) {
    assert.ok(!p.get(id).textContent?.includes(key));
  }
  await p.ctx.hidAct({action:'enter'});
  assert.equal(p.api.inputs[0].frame_id, '2'.padStart(32, '0'));
});

test('call ownership stays in the local page and is retired on emergency stop', async () => {
  const p = await consolePage();
  const token = '4'.repeat(64);
  const original = p.ctx.fetch;
  const requests = [];
  p.ctx.fetch = async (path, options) => {
    requests.push([path, options]);
    if (path === '/api/call/start') {
      p.api.status.control_epoch = epoch2;
      return json({ok:true, call_id:'C', writer_token:token, control_epoch:epoch2});
    }
    if (path === '/api/status') return consoleStatus({}, {
      control_epoch:epoch2, writer:{scope:'call', held_by_client:true}, audio:{call:{active:true}},
    });
    if (path === '/api/call/nudge') return json({ok:true});
    return original(path, options);
  };
  p.get('call-brief').value = 'offline';
  p.get('call-target').value = '';
  p.get('call-channel').value = 'manual';
  await p.ctx.startCall();
  await tick();
  await p.ctx.hidAct({action:'enter'});
  p.get('nudge-input').value = 'offline';
  await p.ctx.sendNudge();
  await tick();
  for (const path of ['/api/status', '/api/kvm/frame', '/api/kvm/input', '/api/call/nudge']) {
    const headers = requests.find(([url]) => url === path)?.[1].headers;
    assert.equal(headers?.['X-Writer-Token'], token, path);
  }
  for (const id of ['call-log', 'log-box', 'kvm-note']) assert.ok(!p.get(id).textContent?.includes(token));
  await p.click('stop');
  await p.ctx.callRequest('nudge', {text:'offline'});
  assert.equal(requests.at(-1)[1].headers['X-Writer-Token'], undefined);
  assert.equal(requests.find(([path]) => path === '/api/kvm/stop')[1].headers['X-Writer-Token'], undefined);
});

test('a new observation after an unknown write is possible even when Home is blocked', async () => {
  const p = await manual(false);
  p.api.status = {...p.api.status, needs_observation:true, ready:false};
  await p.click('toggle');
  assert.equal(p.api.serial, 1);
  await p.click('home');
  assert.deepEqual(p.api.inputs, []);
  p.api.status = {...p.api.status, needs_observation:false, ready:true};
  await p.refresh();
  await p.click('home');
  assert.equal(p.api.inputs.length, 1);
});


test('an observer keeps video without getting a ticket or mutating through the preview', async () => {
  const p = await consolePage();
  p.api.status.control_epoch = epoch2;
  await p.poll(consoleStatus({}, {control_epoch:epoch2, ready:false, writer:{scope:'run', held_by_client:false},
    job:{running:true}}));
  await tick();
  const frame = p.api.reads.filter(([path]) => path === '/api/kvm/frame').at(-1);
  assert.equal(frame[1].headers['X-Ticket-Pool'], 'observer');
  assert.equal(p.img().style.display, 'block');
  assert.match(p.get('b-airplay').textContent, /只读/);
  p.img().emit('pointerdown');
  p.img().emit('pointerup');
  await p.ctx.hidAct({action:'home'});
  assert.equal(p.api.inputs.length, 0);
  await p.click('stop');
  assert.equal(p.api.stops.length, 1);
});
