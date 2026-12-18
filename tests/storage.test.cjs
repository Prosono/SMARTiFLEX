const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = process.env.SMARTIFLEX_HA_JS_TEST_PATH || path.join(__dirname, '../smartiflex/app.js');
const html = fs.readFileSync(path.join(path.dirname(script), 'index.html'), 'utf8');
const blocked = {paired: false, bindings: [], controls: [], storage_error: true,
  error: 'Gjenopprett en fungerende sikkerhetskopi i Home Assistant.'};
const paired = {paired: true, bindings: [], controls: [], connection: 'ONLINE', last_sync: new Date().toISOString()};

// Exercise the initial GET and the actual timer callback, including network failures.
async function browser(status) {
  const elements = new Map();
  const create = () => ({
    dataset: {}, textContent: '', content: 'test', children: [], addEventListener() {},
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = items; },
    close() { this.open = false; },
    set innerHTML(_) { throw Error('Storage errors must be rendered as text'); },
  });
  const element = key => {
    if (!elements.has(key)) elements.set(key, create());
    return elements.get(key);
  };
  let poll;
  const requests = [];
  const context = vm.createContext({
    document: {querySelector: element, createElement: create, addEventListener() {},
      querySelectorAll: selector => selector === 'button' ? [element('#add'), element('#disconnect')] : []},
    window: {addEventListener() {}}, AbortSignal,
    setInterval(fn) { poll = fn; },
    async fetch(url, options) {
      requests.push([url, options.method, options.cache]);
      if (status instanceof Error) throw status;
      return {ok: true, json: async () => status};
    },
  });
  const run = code => vm.runInContext(code, context);
  run(fs.readFileSync(script, 'utf8'));
  await new Promise(setImmediate);
  return {element, requests, run, async tick(next) {
    status = next;
    poll();
    await new Promise(setImmediate);
  }};
}

test('Unreadable settings never offer setup, and polling restores the normal UI', async () => {
  assert.match(html, /id="storage-recovered"[^>]*role="status"[^>]*hidden>[^<]*Kontroller enhetene/);
  const {element, requests, tick} = await browser(blocked);
  for (const id of ['#loading', '#setup', '#connected', '#wizard', '#storage-recovered']) {
    assert.equal(element(id).hidden, true, id);
  }
  assert.equal(element('#error').hidden, false);
  assert.equal(element('#error').textContent, blocked.error);
  await tick(new Error('offline'));
  assert.equal(element('#error').textContent, blocked.error);
  await tick({...paired, storage_recovered: true});
  assert.equal(element('#error').hidden, true);
  assert.equal(element('#error').textContent, '');
  assert.equal(element('#connected').hidden, false);
  assert.equal(element('#add').disabled, false);
  assert.equal(element('#storage-recovered').hidden, false);
  await tick({...paired, storage_recovered: true, controls: [{error: 'Tilbakeføring feilet'}]});
  assert.equal(element('#storage-recovered').hidden, false);
  assert.equal(element('#error').textContent, 'Tilbakeføring feilet');
  assert.deepEqual(requests, Array(4).fill(['./status', 'GET', 'no-store']));
});

test('A new storage failure closes stale device actions while retaining restoration warnings', async () => {
  const {element, requests, run, tick} = await browser({...paired, storage_recovered: true,
    execution_notifications_available: false});
  assert.equal(element('#execution-notifications').hidden, false);
  element('#wizard').hidden = false;
  element('#device-dialog').open = true;
  element('#device-details').append('stale action');
  run("openedDevice='old';message('Lagret')");
  await tick({...blocked, controls: [{error: 'Styring må tilbakeføres'}]});
  assert.equal(element('#device-dialog').open, false);
  assert.equal(element('#device-details').children.length, 0);
  assert.equal(element('#disconnect').disabled, true);
  for (const id of ['#notice', '#execution-notifications', '#setup', '#connected', '#wizard', '#storage-recovered']) {
    assert.equal(element(id).hidden, true, id);
  }
  run("message('Lagret')");
  assert.equal(element('#notice').hidden, true);
  assert.equal(element('#error').textContent, blocked.error + ' Styring må tilbakeføres');
  await element('#add').onclick();
  assert.equal(requests.length, 2);
  await tick({paired: false, bindings: [], controls: []});
  assert.equal(element('#setup').hidden, false);
  assert.equal(element('#connected').hidden, true);
  assert.equal(element('#error').hidden, true);
  assert.equal(element('#storage-recovered').hidden, true);
});
