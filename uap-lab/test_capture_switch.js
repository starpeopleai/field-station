const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(__dirname + '/static/app-shell.js', 'utf8');
const start = source.indexOf('// The operator camera switch');
assert.notEqual(start, -1);
const controller = source.slice(start, source.indexOf('\n})();', start) + '\n})();'.length);

function station(readOnly = false) {
  const toggle = {checked: false, disabled: true, setAttribute() {}};
  const row = {hidden: true};
  const feedback = {};
  const state = {paused: true, pending: false, fail: false};
  const writes = [], notices = [];
  let poll;
  const elements = {autoCaptureToggle: toggle, autoCaptureControl: row, autoCaptureFeedback: feedback};
  const ok = value => ({ok: true, json: async () => value});
  const fetch = async (path, options) => {
    if (path === '/api/live/capture') {
      const value = {capture_paused: state.paused, pending: state.pending};
      if (state.delayRead) {
        const delay = state.delayRead;
        state.delayRead = null;
        await delay;
      }
      return ok(value);
    }
    if (path === '/api/labeled-frames/token') return ok({token: 'fixture'});
    assert.equal(path, '/api/live/pause');
    assert.equal(options.headers['X-Lab-Token'], 'fixture');
    const {paused} = JSON.parse(options.body);
    writes.push(paused);
    if (state.fail) return {ok: false, json: async () => ({error: 'Station unavailable'})};
    state.paused = paused;
    state.pending = !!state.defer;
    if (state.loseReply) throw new TypeError('Connection reset by peer');
    return ok({paused, pending: state.pending});
  };
  vm.runInNewContext(controller, {
    window: {FIELD_PUBLIC_READ_ONLY: readOnly, stationNotifications: {set: (...args) => notices.push(args)}},
    document: {getElementById: id => elements[id]}, location: {pathname: '/'},
    fetch, AbortSignal, pollWhileVisible: fn => {poll = fn;}
  });
  return {toggle, row, feedback, state, writes, notices, poll};
}

test('Auto capture resumes when switched on, pauses when switched off, and rejects stale reads', async () => {
  const {toggle, row, state, writes, poll} = station();
  assert.equal(row.hidden, false);
  assert.equal(toggle.disabled, true);
  await poll();
  assert.equal(toggle.disabled, false);
  assert.equal(toggle.checked, false);
  let release;
  state.delayRead = new Promise(done => {release = done;});
  const stale = poll();
  toggle.checked = true;
  await toggle.onchange();
  release();
  await stale;
  assert.equal(toggle.checked, true);
  toggle.checked = false;
  await toggle.onchange();
  assert.deepEqual(writes, [false, true]);
  assert.equal(toggle.checked, false);
});

test('a pending worker change disables the switch and a failed write restores confirmed state', async () => {
  const {toggle, feedback, state, writes, notices, poll} = station();
  await poll();
  state.defer = true;
  toggle.checked = true;
  await toggle.onchange();
  assert.equal(toggle.disabled, true);
  assert.equal(feedback.textContent, 'Resuming…');
  await toggle.onchange();
  assert.deepEqual(writes, [false]);
  state.pending = false;
  await poll();
  assert.equal(toggle.disabled, false);
  assert.equal(notices.at(-1)[1], 'Auto capture resumed.');
  state.fail = true;
  toggle.checked = false;
  await toggle.onchange();
  assert.equal(toggle.checked, true);
  assert.equal(notices.at(-1)[2], true);
});

test('a lost reply confirms the actual state without sending a second browser write', async () => {
  const {toggle, state, writes, notices, poll} = station();
  await poll();
  state.loseReply = true;
  toggle.checked = true;
  await toggle.onchange();
  assert.deepEqual(writes, [false]);
  assert.equal(toggle.checked, true);
  assert.equal(toggle.disabled, false);
  assert.equal(notices.at(-1)[1], 'Auto capture resumed.');
  assert(!notices.some(entry => /reset by peer/i.test(entry[1])));
});

test('the public read-only camera does not activate the capture control', () => {
  const {row, toggle, poll} = station(true);
  assert.equal(row.hidden, true);
  assert.equal(toggle.onchange, undefined);
  assert.equal(poll, undefined);
});
