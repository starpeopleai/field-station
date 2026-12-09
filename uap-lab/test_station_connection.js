const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const shell = fs.readFileSync(__dirname + '/static/app-shell.js', 'utf8');
const helpers = shell.slice(0, shell.indexOf("(()=>{\n const titles="));
const recovery = shell.slice(shell.indexOf('// Preserve the review document'), shell.indexOf('// Manual requests share'));
const settle = () => new Promise(resolve => setImmediate(resolve));
const ready = instance => ({ok:true, json:async () => ({available:true, instance})});

function browser(fetch, hidden = false) {
 const timers = new Map(), messages = new Map(), events = [];
 let next = 0;
 const document = Object.assign(new EventTarget(), {hidden});
 const window = {stationNotifications:{
  set:(key, value) => messages.set(key, value), clear:key => messages.delete(key)
 }, dispatchEvent:e => events.push(e)};
 const context = vm.createContext({fetch, document, window, AbortSignal, CustomEvent,
  setTimeout:cb => { timers.set(++next, cb); return next; },
  clearTimeout:key => timers.delete(key)
 });
 vm.runInContext(helpers, context);
 return {window, messages, events, start:() => vm.runInContext(recovery, context),
  visibility(value) { document.hidden = value; document.dispatchEvent(new Event('visibilitychange')); },
  async tick() {
   assert.equal(timers.size, 1);
   const [[key, callback]] = timers;
   timers.delete(key);
   await callback();
   await settle();
  }
 };
}

test('concurrent reads share a request, and later reads get fresh data after success or failure', async () => {
 let calls = 0, reply;
 const b = browser(() => { calls++; return new Promise(resolve => { reply = resolve; }); });
 const read = b.window.stationTelemetry.read;
 const a = read('/api/live/status'), bRead = read('/api/live/status');
 assert.equal(calls, 1);
 reply(ready('first'));
 assert.deepEqual(await a, await bRead);
 const failed = read('/api/live/status');
 reply({ok:false});
 await assert.rejects(failed);
 const fresh = read('/api/live/status');
 reply(ready('last'));
 assert.equal((await fresh).instance, 'last');
 assert.equal(calls, 3);
});

test('reachable busy, interrupted transport and token renewal have distinct recovery paths', async () => {
 const responses = [ready('a'), {ok:true,json:async () => ({available:false,phase:'cleanup'})},
  {ok:true,json:async () => ({available:false,phase:'reconnecting'})},ready('b'),ready('b'),
  null,null,ready('b')];
 let auth = 0;
 const b = browser(async path => {
  if (path.endsWith('/token')) return {ok:++auth > 1,json:async () => ({token:'new'})};
  const response = responses.shift();
  if (!response) throw Error('offline');
  return response;
 });
 b.start(); await settle();
 await b.tick(); assert.match(b.messages.get('stationConnectionNotice'), /cleanup/i);
 await b.tick(); assert.match(b.messages.get('stationConnectionNotice'), /review service/i);
 await b.tick(); assert.equal(b.messages.has('stationConnectionNotice'), false);
 assert.match(b.messages.get('stationReviewAccessNotice'), /review access/i);
 await b.tick(); assert.equal(b.messages.size, 0); assert.equal(b.events[0].detail.token, 'new');
 await b.tick(); assert.equal(b.messages.size, 0);
 await b.tick(); assert.match(b.messages.get('stationConnectionNotice'), /Reconnecting/);
 await b.tick(); assert.equal(b.messages.size, 0);
});

test('hidden tabs suspend checks and discard stale in-flight results on wake', async () => {
 let calls = 0, reply;
 const b = browser(() => { calls++; return new Promise(resolve => { reply = resolve; }); }, true);
 b.start(); assert.equal(calls, 0);
 b.visibility(false); assert.equal(calls, 1);
 b.visibility(true); b.visibility(false); assert.equal(calls, 1);
 reply({ok:false}); await settle(); assert.equal(b.messages.size, 0);
 const wake = b.tick(); assert.equal(calls, 2);
 reply(ready('same')); await wake; assert.equal(b.messages.size, 0);
});

test('isolated upstream delays do not notify or renew access, sustained delays still notify', async () => {
 const busy = {ok:true, json:async () => ({available:false, phase:'reconnecting'})};
 const replies = [ready('same'), busy, ready('same'), busy, busy, ready('same')];
 const b = browser(async path => { assert.equal(path, '/api/service-status'); return replies.shift(); });
 b.start(); await settle();
 for (let i=0; i<3; i++) { await b.tick(); assert.equal(b.messages.size, 0); }
 await b.tick(); assert.match(b.messages.get('stationConnectionNotice'), /review service/i);
 await b.tick(); assert.equal(b.messages.size, 0); assert.equal(b.events.length, 0);
});
