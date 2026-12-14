// node --test tests/test_screen_preview.cjs — exercise the shipped script, no network or npm.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {execFileSync} = require('node:child_process');
const html = execFileSync('python3', ['-I', '-c',
  "import runpy,sys; print(runpy.run_path(sys.argv[1])['WEB_UI_HTML'])",
  require.resolve('../src/iphone_hub/web_ui.py')], {encoding: 'utf8'});
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const live = {airplay_connected: true, has_frame: true, frame_state: 'live', frame_age_ms: 20};
const status = (screen = live, ready = true) => ({ok: true, json: async () => ({screen, ready})});

async function page() {
  const elements = new Map(), posts = [], timers = new Map();
  let now = 0, response = status(), polls = 0;
  function element(id) {
    const handlers = {};
    return {
      id, style: {}, naturalWidth: 0,
      hasAttribute(key) { return Object.hasOwn(this, key); },
      removeAttribute(key) { delete this[key]; },
      cloneNode() { return element(id); }, replaceWith(node) { elements.set(id, node); },
      setPointerCapture() {}, appendChild() {}, remove() {},
      getBoundingClientRect() { return {top: 0, left: 0, width: 100, height: 200}; },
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
    document: {getElementById: get, createElement: element}, location: {search: ''},
    URLSearchParams, AbortSignal, performance: {now: () => now},
    setInterval() {},
    setTimeout(cb, ms) { timers.set(cb, now + ms); return cb; },
    clearTimeout(cb) { timers.delete(cb); },
    async fetch(path, opts) {
      if (path === '/api/status') { polls++; return response; }
      if (path === '/api/hid') posts.push(JSON.parse(opts.body));
      return {ok: true, json: async () => path === '/api/runs' ? [] : {ok: true}};
    },
  };
  const initial = html.match(/<img id="screen" src="([^"]+)"/);
  if (initial) get("screen").src = initial[1];
  vm.runInNewContext(script, ctx);
  await new Promise(setImmediate);
  return {
    get, posts, img: () => get('screen'), polls: () => polls,
    poll(next = status()) { response = next; return ctx.pollStatus(); },
    advance(ms) {
      now += ms;
      for (const [cb, due] of timers) if (due <= now) { timers.delete(cb); cb(); }
    },
  };
}

test('one stream through repeated healthy status; no input until loaded; HID loss cancels drag only', async () => {
  const p = await page(), img = p.img(), url = img.src;
  assert.match(url, /^\/api\/stream\.mjpg\?/);
  img.emit('pointerdown'); img.emit('pointerup');
  img.emit('load');
  await p.poll(status({airplay_connected: true, has_frame: true})); // MockScreen
  assert.equal(p.img(), img);
  assert.equal(img.src, url);
  assert.equal(img.style.display, 'block');
  img.emit('pointerdown'); await p.poll(status(live, false));
  await p.poll(); img.emit('pointerup');
  img.emit('pointerdown'); img.emit('pointercancel'); img.emit('pointerup');
  assert.deepEqual(p.posts, []);
  img.emit('pointerdown'); img.emit('pointerup', {pointerId: 4});
  assert.deepEqual(p.posts, []);
  img.emit('pointerup', {clientY: 90});
  assert.deepEqual(p.posts, [{action: 'swipe', x1: 100, y1: 200, x2: 100, y2: 450, ms: 180}]);
});

test('untrusted status retires the old image; release after reconnect never replays input', async () => {
  const p = await page();
  for (const bad of [
    status({...live, airplay_connected: false}), status({...live, airplay_connected: null}),
    status({...live, has_frame: false}), status({...live, frame_state: 'black'}),
    status({...live, frame_state: 'waiting_new_frame'}), status({...live, frame_age_ms: 3100}),
    status({...live, frame_age_ms: -10}), {...status(), ok: false},
    {ok: true, json: async () => { throw Error('network'); }},
  ]) {
    const old = p.img(), src = old.src;
    old.emit('load'); old.emit('pointerdown');
    await p.poll(bad);
    assert.equal(old.hasAttribute('src'), false);
    assert.equal(p.get('offline').style.display, 'block');
    await p.poll();
    const fresh = p.img();
    assert.notEqual(fresh, old); assert.notEqual(fresh.src, src);
    fresh.emit('load'); old.emit('error'); old.emit('pointerup'); fresh.emit('pointerup');
    assert.equal(fresh.style.display, 'block');
    assert.equal(p.img(), fresh); assert.deepEqual(p.posts, []);
  }
});

test('image error invalidates an in-flight good poll; only a subsequent poll reconnects', async () => {
  const p = await page(), old = p.img();
  old.emit('load'); old.emit('pointerdown');
  let resolve;
  const delayed = p.poll(new Promise(r => { resolve = r; }));
  await p.poll(); assert.equal(p.polls(), 2);
  old.emit('error');
  resolve(status()); await delayed;
  assert.equal(p.img().hasAttribute('src'), false);
  await p.poll();
  assert.ok(p.img().src);
  p.img().emit('load'); p.img().emit('pointerup');
  assert.deepEqual(p.posts, []);
});

test('freshness expires even while a status request is stuck', async () => {
  const p = await page();
  p.img().emit('load'); p.img().emit('pointerdown');
  await p.poll(status({...live, frame_age_ms: 2500}));
  let resolve;
  const delayed = p.poll(new Promise(r => { resolve = r; }));
  p.advance(510); p.img().emit('pointerup');
  resolve(status()); await delayed;
  assert.equal(p.img().hasAttribute('src'), false);
  assert.deepEqual(p.posts, []);
});

test('an observed interruption between healthy polls cannot inherit a gesture', async () => {
  const p = await page();
  await p.poll(status({...live, frame_generation: '1797220900000000001'}));
  const old = p.img();
  old.emit('load'); old.emit('pointerdown');
  await p.poll(status({...live, frame_generation: '1797220900000000002'}));
  assert.notEqual(p.img(), old);
  assert.equal(old.hasAttribute('src'), false);
  old.emit('load');
  assert.equal(p.get('offline').style.display, 'block');
  p.img().emit('load'); p.img().emit('pointerup');
  assert.deepEqual(p.posts, []);
});

test('a stream that never produces its first frame retries even while status stays live', async () => {
  const p = await page(), old = p.img();
  p.advance(2000); await p.poll();
  p.advance(1010); await p.poll();
  assert.notEqual(p.img(), old);
  assert.equal(old.hasAttribute('src'), false);
  assert.ok(p.img().src);
});
