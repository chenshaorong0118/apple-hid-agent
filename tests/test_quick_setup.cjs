// Exercise the shipped card without a browser, network or npm dependencies.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {execFileSync} = require('node:child_process');

const html = execFileSync('python3', ['-I', '-X', 'utf8', '-c',
  "import runpy,sys; print(runpy.run_path(sys.argv[1])['WEB_UI_HTML'])",
  require.resolve('../src/iphone_hub/web_ui.py')], {encoding: 'utf8'});
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];

test('Quick Setup saves Grid overrides and never resubmits a saved key', async () => {
  const fields = new Map(), requests = [];
  function field(id) {
    assert.ok(html.includes('id="' + id + '"'));
    if (!fields.has(id)) fields.set(id, {value:'', addEventListener(event, fn) { this[event] = fn; }});
    return fields.get(id);
  }
  assert.match(html, /type="password" id="setup-grid-key" autocomplete="new-password"/);
  const settings = {vision_backend:'openai_grid', serial_port:'', openai_key_configured:false,
    openai_grid_key_configured:true, openai_grid_base_url:'http://localhost:11434/v1', openai_grid_model:'old'};
  const ctx = vm.createContext({
    document:{getElementById:field},
    async fetch(path, options) {
      assert.equal(path, '/api/settings');
      if (options.body) {
        const body = JSON.parse(options.body);
        requests.push(body);
        settings.openai_grid_base_url = body.openai_grid_base_url;
        settings.openai_grid_model = body.openai_grid_model;
      }
      return {ok:true, json:async () => settings};
    },
  });
  const start = script.indexOf('function setupField(');
  vm.runInContext(script.slice(start, script.indexOf('syncSettings(false);', start)), ctx);
  await ctx.syncSettings(false);
  assert.equal(field('setup-status').className, 'badge ok');
  assert.equal(field('setup-grid-url').value, settings.openai_grid_base_url);
  assert.equal(field('setup-grid-model').value, 'old');
  field('setup-grid-url').value = 'https://vision.invalid/v1';
  field('setup-grid-model').value = 'vendor/vision';
  field('setup-grid-key').value = 'GRID_SENTINEL';
  await field('setup-save').click();
  assert.deepEqual(requests[0], {vision_backend:'openai_grid', serial_port:'',
    openai_grid_base_url:'https://vision.invalid/v1', openai_grid_model:'vendor/vision',
    openai_grid_api_key:'GRID_SENTINEL'});
  assert.equal(field('setup-grid-key').value, '');
  settings.cleared_keys = ['openai_grid_api_key'];
  settings.openai_grid_key_configured = false;
  field('setup-grid-url').value = '';
  await field('setup-save').click();
  assert.equal(requests[1].openai_grid_base_url, '');
  assert.ok(!('openai_grid_api_key' in requests[1]));
  assert.match(field('setup-result').textContent, /旧 Key 已清除.*请填写新 Key/);
  settings.openai_grid_key_configured = true;
  field('setup-grid-url').value = 'http://localhost:11434/v1';
  await field('setup-save').click();
  assert.match(field('setup-result').textContent, /旧 Key 已清除/);
  assert.doesNotMatch(field('setup-result').textContent, /请填写新 Key/);
});

test('Quick Setup keeps saved keys blank and submits only new keys', async () => {
  const fields = new Map(), requests = [];
  function field(id) {
    assert.ok(html.includes('id="' + id + '"'));
    if (!fields.has(id)) fields.set(id, {value:'', addEventListener(event, fn) { this[event] = fn; }});
    return fields.get(id);
  }
  const ctx = {
    document: {getElementById:field},
    async fetch(path, options) {
      assert.equal(path, '/api/settings');
      requests.push(options);
      return {ok:true, json:async () => ({
        vision_backend:'live', gemini_key_configured:true, serial_port:'/dev/mock',
        restart_required:options.method === 'POST',
      })};
    },
  };
  const start = script.indexOf('function setupField(');
  const end = script.indexOf('syncSettings(false);', start);
  assert.ok(start >= 0 && end > start);
  await vm.runInNewContext(script.slice(start, end) + 'syncSettings(false);', ctx);
  assert.equal(field('setup-gemini').value, '');
  assert.equal(field('setup-openai').value, '');
  assert.equal(field('setup-backend').value, 'live');
  assert.equal(field('setup-fields').disabled, false);
  field('setup-openai').value = 'NEW_SENTINEL';
  await field('setup-save').click();
  assert.equal(requests.length, 2);
  assert.equal(requests[1].method, 'POST');
  assert.equal(requests[1].headers['Content-Type'], 'application/json');
  assert.deepEqual(JSON.parse(requests[1].body), {
    vision_backend:'live', serial_port:'/dev/mock', openai_api_key:'NEW_SENTINEL',
  });
  assert.equal(field('setup-openai').value, '');
  assert.match(field('setup-result').textContent, /重启/);
});

test('Quick Setup selects the vision key and OCR hint independently of Decisions', async () => {
  const fields = new Map(), requests = [];
  function field(id) {
    assert.ok(html.includes('id="' + id + '"'));
    if (!fields.has(id)) fields.set(id, {value:'', addEventListener(event, fn) { this[event] = fn; }});
    return fields.get(id);
  }
  const settings = {decisions_provider:'auto', serial_port:'', gemini_key_configured:true,
    openai_key_configured:false, jev_key_configured:true, ocr_installed:false};
  const ctx = vm.createContext({
    document: {getElementById:field},
    async fetch(path, options) {
      if (options.body) requests.push(JSON.parse(options.body));
      return {ok:true, json:async () => settings};
    },
  });
  const start = script.indexOf('function setupField(');
  vm.runInContext(script.slice(start, script.indexOf('syncSettings(false);', start)), ctx);
  for (const backend of ['openai_ocr', 'gemini_ocr', 'openai_grid', 'flash_grid', 'live']) {
    assert.ok(html.includes('value="' + backend + '"'));
    settings.vision_backend = backend;
    await ctx.syncSettings(false);
    assert.equal(field('setup-status').className, backend.startsWith('openai') ? 'badge warn' : 'badge ok');
    assert.equal(field('setup-result').textContent.includes('请安装 OCR'), backend.endsWith('_ocr'));
    assert.equal(field('setup-jev').value, '');
  }
  field('setup-decisions').value = 'jev';
  field('setup-jev').value = 'SECRET_SENTINEL';
  await field('setup-save').click();
  assert.equal(requests[0].decisions_provider, 'jev');
  assert.equal(requests[0].jev_api_key, 'SECRET_SENTINEL');
  assert.equal(field('setup-jev').value, '');
  await field('setup-save').click();
  assert.ok(!('jev_api_key' in requests[1]));
});
