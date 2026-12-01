const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function app() {
  const elements = new Map();
  const create = () => ({children: [], attributes: {}, content: 'test', textContent: '',
    append(...items) { this.children.push(...items); }, replaceChildren(...items) { this.children = items; },
    setAttribute(name, value) { this.attributes[name] = value; }, addEventListener() {}, dataset: {},
    set innerHTML(_) { throw Error('Notices must render as text, never HTML'); },
  });
  const element = key => { if (!elements.has(key)) elements.set(key, create()); return elements.get(key); };
  const context = vm.createContext({document: {querySelector: element, createElement: create, addEventListener() {}},
    window: {addEventListener() {}}, AbortSignal, setInterval() {}, fetch: () => new Promise(() => {})});
  vm.runInContext(fs.readFileSync(process.env.SMARTIFLEX_HA_JS_TEST_PATH || path.join(__dirname, '../smartiflex/app.js'), 'utf8'), context);
  return {context, element, items: (snapshot, now) => JSON.parse(JSON.stringify(vm.runInContext(
    `executionNoticeItems(${JSON.stringify(snapshot)}, ${now})`, context)))};
}
const now = Date.parse('2026-12-01T12:00:00Z');
const notice = {id: 'trade-one', state: 'ACTIVE', title: 'Styring pågår', message: 'Enheten har kvittert.',
  period_from: '2026-12-01T11:00:00Z', period_to: '2026-12-01T13:00:00Z', devices: [{device_name: 'Ovn'}]};
const state = {paired: true, connection: 'ONLINE', execution_notifications_checked_at: new Date(now).toISOString(), execution_notifications: [notice]};

test('paired installation gets bounded, deduplicated, valid notices only', () => {
  const ui = app();
  assert.equal(ui.items({...state, paired: false}, now).length, 0);
  assert.equal(ui.items({...state, execution_notifications: [null, {}, notice, notice]}, now).length, 1);
  assert.equal(ui.items({...state, execution_notifications: Array.from({length: 40}, (_, i) => ({...notice, id: String(i)}))}, now).length, 20);
  assert.equal(ui.items(state, now)[0].devices, 'Ovn');
});
test('offline, stale and completed periods never present current active control', () => {
  const ui = app();
  assert.equal(ui.items(state, now)[0].current, true);
  for (const candidate of [{...state, connection: 'OFFLINE'}, {...state, execution_notifications_checked_at: '2026-12-01T11:59:00Z'},
    {...state, execution_notifications_checked_at: '2026-12-01T12:01:00Z'}, {...state, execution_notifications: [{...notice, period_to: '2026-12-01T12:00:00Z'}]}]) {
    const row = ui.items(candidate, now)[0]; assert.equal(row.current, false); assert.match(row.title, /^Sist kjent:/);
  }
  assert.equal(ui.items({...state, execution_notifications: [{...notice, state: 'MISSED', period_to: '2026-12-01T11:00:00Z'}]}, now)[0].current, true);
});
test('server text is never interpreted as markup and repeated refresh avoids replacing the live region', () => {
  const ui = app(); const payload = {...state, execution_notifications: [{...notice, title: '<img src=x onerror=alert(1)>', message: '<script>no()</script>'}]};
  vm.runInContext(`snapshot=${JSON.stringify(payload)}; renderExecutionNotices()`, ui.context);
  const list = ui.element('#execution-notifications-list'); const row = list.children[0];
  assert.match(row.children[0].textContent, /<img/); assert.equal(row.children[1].textContent, '<script>no()</script>');
  vm.runInContext('renderExecutionNotices()', ui.context); assert.equal(list.children[0], row);
});

test('a failed status poll immediately marks even a recent active notice as last known', async () => {
  const ui = app();
  const payload = {...state, execution_notifications_checked_at: new Date().toISOString(),
    execution_notifications: [{...notice, period_to: new Date(Date.now() + 60000).toISOString()}]};
  vm.runInContext(`snapshot=${JSON.stringify(payload)}; renderExecutionNotices()`, ui.context);
  const list = ui.element('#execution-notifications-list');
  assert.equal(list.children[0].children[0].textContent, 'Styring pågår');
  await vm.runInContext("fetch=()=>Promise.reject(Error('offline')); updateVisibleStatus()", ui.context);
  assert.equal(list.children[0].children[0].textContent, 'Sist kjent: Styring pågår');
});

test('projection failure displays an unavailable status, even without previous notices', () => {
  const ui = app();
  assert.equal(ui.items({...state, execution_notifications_available: false}, now)[0].current, false);
  const unavailable = {...state, execution_notifications_available: false, execution_notifications: []};
  vm.runInContext(`snapshot=${JSON.stringify(unavailable)}; renderExecutionNotices()`, ui.context);
  assert.equal(ui.element('#execution-notifications').hidden, false);
  assert.match(ui.element('#execution-notifications-list').children[0].textContent, /Status kan ikke oppdateres/);
});
