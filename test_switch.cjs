const {test} = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const vm = require('node:vm');
const script = new vm.Script(ts.transpileModule(require('node:fs').readFileSync('src/switch.tsx', 'utf8'), {
  compilerOptions: {jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS}
}).outputText);
const source = '76561197960265771', target = '76561197960265770';
const flush = () => new Promise(resolve => setImmediate(resolve));
function setup() {
  const actions = [], timers = [], notices = [], exports = {};
  const user = {strSteamID: source, strAccountName: 'one', bIsOfflineMode: false};
  const app = {m_CurrentUser: user, BHasCurrentUser: () => true, GetServicesInitialized: () => true};
  const store = {secureComputer: true, GetLoginUsers: () => [{accountName:'one'}, {accountName:' two'}]};
  const router = {RunningApps: []};
  let pending = null;
  const rpc = {
    pending_switch: () => pending,
    prepare_switch: (source, target, appid, offline) => {
      if (pending) return {error: 'busy'};
      pending = {id:'1', source, target, appid, offline, phase:'login'};
      return {request:pending, name:' two'};
    },
    cancel_switch: id => {if (pending?.id === id) pending = null;},
    advance_switch: (id, phase, player, mode) => {
      if (pending?.id !== id || phase !== pending.phase || player !== pending.target) return null;
      if (pending.offline === mode) { pending = null; return 'finish'; }
      if (phase !== 'login' || !pending.offline) return null;
      pending = {...pending, phase:'offline'};
      return 'offline';
    }
  };
  const modules = {
    '@decky/api': {callable: name => async (...args) => rpc[name](...args), toaster: {toast: x => notices.push(x.body)}},
    '@decky/ui': {Router: router, Navigation: {}}
  };
  const api = {RestartAsUser: name => actions.push(name), GoOffline: () => actions.push('offline')};
  script.runInNewContext({require: key => modules[key], exports, window: {App:app, loginStore:store}, AbortController,
    setTimeout: cb => timers.push(cb), SteamClient: {Apps: {RunGame: id => actions.push(id)}, User:api}});
  let stop = exports.watchSwitch();
  return {actions, user, app, router, rpc, store, api, notices,
    async reload() { stop(); stop = exports.watchSwitch(); await flush(); },
    start: (id='42', offline=true) => exports.switchUser(target, id, offline),
    async tick(n=1) { for (let i=0;i<n;i++) { timers.splice(0).forEach(cb => cb()); await flush(); } },
    async login(offline=false) {user.strSteamID = target; user.bIsOfflineMode = offline; await this.tick(2);}
  };
}
for (const [name, seconds] of [['11:36:41',10],['11:37:29',19],['slow',65]]) {
  test(`panel switch: ${name}, ready after ${seconds}s, no process arguments`, async () => {
    const f = setup(); await f.start(''); f.app.BHasCurrentUser = () => false;
    f.user.strSteamID = target; await f.tick(seconds); assert.deepEqual(f.actions, [' two']);
    f.app.BHasCurrentUser = () => true; f.app.GetServicesInitialized = () => false;
    await f.tick(2); assert.deepEqual(f.actions, [' two']);
    f.app.GetServicesInitialized = () => true; await f.tick(2);
    assert.deepEqual(f.actions, [' two','offline']);
    f.user.bIsOfflineMode = true; await f.tick(2); assert.equal(f.rpc.pending_switch(), null);
    assert.deepEqual(f.actions, [' two','offline']);
  });
}
test('Switch & Play: UI reloads at both stages; one switch, one offline, one launch', async () => {
  const f = setup(); await Promise.all([f.start(),f.start()]); await f.reload(); await f.login();
  assert.deepEqual(f.actions, [' two','offline']); await f.reload(); await f.tick(10);
  assert.deepEqual(f.actions, [' two','offline']);
  f.user.bIsOfflineMode = true; await f.tick(2); await f.reload(); await f.tick();
  assert.deepEqual(f.actions, [' two','offline','42']);
});
test('temporary read failures during both UI reloads do not replay actions', async () => {
  const f = setup(); await f.start();
  const pending = f.rpc.pending_switch;
  let failures = 2;
  f.rpc.pending_switch = () => {
    if (failures-- > 0) throw Error('reconnecting');
    return pending();
  };
  await f.reload(); await f.tick(2); await f.login();
  assert.deepEqual(f.actions, [' two','offline']);
  failures = 1; await f.reload(); await f.tick(); await f.login(true);
  assert.deepEqual(f.actions, [' two','offline','42']);
});
test('a persistent read failure stops polling without relaunching', async () => {
  const f = setup(); await f.start(); let reads = 0;
  f.rpc.pending_switch = () => { reads++; throw Error('disconnected'); };
  await f.tick(12);
  assert.equal(reads, 5); assert.equal(f.notices.length, 1);
  assert.deepEqual(f.actions, [' two']);
});
test('already offline skips second mode change', async () => {
  const f = setup(); await f.start(); await f.login(true); assert.deepEqual(f.actions, [' two','42']);
});
test('offline toggle off leaves online user online', async () => {
  const f = setup(); await f.start('42', false); await f.login(); assert.deepEqual(f.actions, [' two','42']);
});
test('failed mode change never starts game or retries', async () => {
  const f = setup(); await f.start(); await f.login(); await f.tick(40);
  f.rpc.cancel_switch('1'); await f.tick(); await f.login(true);
  assert.deepEqual(f.actions, [' two','offline']);
});
for (const reason of ['busy','unavailable','unlisted','insecure','missing offline']) {
  test(`no switch: ${reason}`, async () => {
    const f = setup();
    if (reason === 'busy') f.router.RunningApps.push({});
    if (reason === 'unavailable') delete f.api.RestartAsUser;
    if (reason === 'unlisted') f.store.GetLoginUsers = () => [];
    if (reason === 'insecure') f.store.secureComputer = false;
    if (reason === 'missing offline') delete f.api.GoOffline;
    await f.start(); assert.deepEqual(f.actions, []); assert.equal(f.rpc.pending_switch(), null);
  });
}
for (const reason of ['cancel','different account','game running','mode changed during RPC','account changed during RPC']) {
  test(`no launch or rollback: ${reason}`, async () => {
    const f = setup(); await f.start(); await f.login();
    if (reason === 'cancel') f.rpc.cancel_switch('1');
    if (reason === 'different account') f.user.strSteamID = source;
    if (reason === 'game running') f.router.RunningApps.push({});
    if (reason.endsWith('RPC')) {
      const original = f.rpc.advance_switch;
      f.rpc.advance_switch = (...args) => {
        const result = original(...args);
        if (reason.startsWith('mode')) f.user.bIsOfflineMode = false;
        else f.user.strSteamID = source;
        return result;
      };
    }
    f.user.bIsOfflineMode = true; await f.tick(3);
    assert.deepEqual(f.actions, [' two','offline']);
  });
}
