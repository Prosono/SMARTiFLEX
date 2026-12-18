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
async function browser(status, callbacks = {}) {
  const elements = new Map();
  const create = () => ({
    dataset: {}, textContent: '', content: 'test', children: [], addEventListener() {},
    classList: {add() {}}, setAttribute() {}, removeAttribute() {}, focus() {}, scrollIntoView() {},
    reportValidity() { return true; }, get valueAsNumber() { return Number(this.value); },
    cloneNode() { return {...this}; }, querySelectorAll() { return []; },
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = items; },
    showModal() { this.open = true; }, close() { this.open = false; },
    set innerHTML(_) { throw Error('Storage errors must be rendered as text'); },
  });
  const element = key => {
    if (!elements.has(key)) elements.set(key, create());
    return elements.get(key);
  };
  let poll;
  const requests = [], posts = [];
  const context = vm.createContext({
    document: {querySelector: element, createElement: create, createElementNS: create, addEventListener() {},
      querySelectorAll: selector => selector === 'button' ? [element('#add'), element('#disconnect'), element('#recover')] : []},
    window: {addEventListener() {}}, AbortSignal, confirm: text => callbacks.confirm?.(text),
    setInterval(fn) { poll = fn; },
    async fetch(url, options) {
      requests.push([url, options.method, options.cache]);
      if (options.method === 'POST') {
        posts.push({url, body: JSON.parse(options.body), csrf: options.headers['X-CSRF-Token']});
        if (callbacks.postError) return {ok: false, json: async () => ({detail: callbacks.postError})};
        status = callbacks.afterPost || status;
        return {ok: true, json: async () => ({ok: true})};
      }
      if (url === './entities') return {ok: true, json: async () => callbacks.entities};
      if (url.startsWith('./sensor-insight')) return {ok: true, json: async () => ({message: 'Effekt'})};
      if (status instanceof Error) throw status;
      return {ok: true, json: async () => status};
    },
  });
  const run = code => vm.runInContext(code, context);
  run(fs.readFileSync(script, 'utf8'));
  await new Promise(setImmediate);
  return {element, requests, posts, run, async tick(next) {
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
  assert.equal(element('#recovery').hidden, true);
  assert.equal(element('#recover').disabled, true);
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

const candidate = {name: 'Ovn <test>', entity_id: 'switch.ovn', power_entity: 'sensor.effekt'};
const offer = {...blocked, storage_diagnostic: 'Filskade <test>', recovery: {key: 'first', partial: true, devices: [candidate]}};
const held = {...candidate, local_id: 'one', device_id: 'server-id', kind: 'OVEN', estimated_w: 1000,
  max_duration_seconds: 3600, control_consent: true, recovery_hold: true, local_enabled: true,
  control_status: {color: 'green', label: 'Klar'}, measurement_status: 'Målinger deles.'};
const text = el => [el.textContent, ...el.children.map(text)].join(' ');

test('Only the confirmed current preview can recover, with CSRF and no device data in the request', async () => {
  let approved = false;
  const {element, tick, posts} = await browser(offer, {confirm: () => approved,
    afterPost: {paired: false, bindings: [held], controls: []}});
  assert.equal(element('#storage-diagnostic').textContent, offer.storage_diagnostic);
  assert.equal(element('#recovery').hidden, false);
  assert.equal(element('#recovery-partial').hidden, false);
  const preview = text(element('#recovery-devices'));
  for (const value of Object.values(candidate)) assert.ok(preview.includes(value));
  const oldClick = element('#recover').onclick;
  assert.equal(element('#recover').disabled, false);
  await oldClick();
  assert.equal(posts.length, 0);
  approved = true;
  await tick({...offer, recovery: {...offer.recovery, key: 'second', partial: false}});
  assert.equal(element('#recovery-partial').hidden, true);
  await oldClick();
  assert.equal(posts.length, 0);
  const currentClick = element('#recover').onclick;
  const result = currentClick();
  assert.equal(element('#recover').disabled, true);
  await currentClick();
  await result;
  await currentClick();
  assert.deepEqual(posts, [{url: './recover', body: {key: 'second'}, csrf: 'test'}]);
  assert.equal(element('#recovery').hidden, true);
  assert.equal(element('#storage-diagnostic').hidden, true);
  assert.equal(element('#setup').hidden, false);
  assert.equal(element('#retained-devices').hidden, false);
  assert.match(element('#retained-devices').textContent, /ny engangskode for samme hjem/);
  assert.equal(element('#recover').disabled, true);
});

test('Polling failure invalidates the preview. A rejected POST keeps the original error and the diagnostic visible', async () => {
  const {element, tick, posts} = await browser(offer, {confirm: () => true, postError: 'Listen er endret'});
  const staleClick = element('#recover').onclick;
  await tick(new Error('offline'));
  await staleClick();
  assert.equal(posts.length, 0);
  await tick(offer);
  assert.equal(element('#recovery-feedback').hidden, true);
  await element('#recover').onclick();
  assert.equal(element('#recover').disabled, true);
  assert.equal(element('#recovery-feedback').textContent, 'Listen er endret');
  assert.equal(element('#error').textContent, blocked.error);
  await tick({...blocked, storage_diagnostic: 'Ingen koblinger funnet'});
  assert.equal(element('#storage-diagnostic').textContent, 'Ingen koblinger funnet');
  assert.equal(element('#storage-diagnostic').hidden, false);
  assert.equal(element('#recovery').hidden, true);
  assert.equal(element('#recovery-devices').children.length, 0);
});

test('Held devices cannot use stale permissions or green status. The edit wizard requires fresh approval', async () => {
  const {element, tick, posts} = await browser({...paired, bindings: [{...held, recovery_hold: false}]}, {
    entities: [{entity_id: candidate.entity_id, name: 'Ovn', domain: 'switch'},
      {entity_id: candidate.power_entity, name: 'Effekt', domain: 'sensor', unit: 'W', power_w: 40}],
    afterPost: {...paired, bindings: [{...held, needs_sync: true}]},
  });
  const actions = () => element('#device-details').children[0].children[1].children;
  element('#bindings').children[0].onclick();
  const stalePermission = actions()[0].onclick;
  await tick({...paired, bindings: [held], controls: [{local_id: 'one', market_active: true,
    expires_at: new Date(Date.now() + 60000).toISOString()}]});
  assert.equal(element('#review-hint').hidden, false);
  assert.equal(element('#bindings').children[0].dataset.control, 'orange');
  assert.doesNotMatch(text(element('#bindings')), /Klar|Styres nå/);
  assert.doesNotMatch(text(element('#device-details')), /Målinger deles|styringstillatelse|tillatelse til styring/);
  stalePermission();
  assert.equal(posts.length, 0);
  assert.equal(actions()[0].textContent, 'Kontroller kobling');
  await actions()[0].onclick();
  assert.equal(element('#wizard').hidden, false);
  assert.equal(element('#control-consent').checked, false);
  assert.equal(element('#review-consent').hidden, false);
  element('#next').onclick();
  element('#next').onclick();
  await new Promise(setImmediate);
  assert.equal(element('#next').textContent, 'Godkjenn kobling');
  assert.equal(element('#next').disabled, true);
  element('#confirm').checked = true;
  element('#confirm').onchange();
  assert.equal(element('#next').disabled, false);
  element('#next').onclick();
  await new Promise(setImmediate);
  assert.equal(posts.length, 1);
  assert.equal(posts[0].url, './bindings/one/edit');
  assert.equal(posts[0].body.control_consent, false);
  assert.equal(posts[0].body.confirm_recovery, true);
  assert.equal(element('#wizard').hidden, true);
  assert.match(text(element('#bindings')), /Venter på synkronisering/);
});
