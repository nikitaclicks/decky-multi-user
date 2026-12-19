import { callable, toaster } from '@decky/api';
import { Navigation, Router } from '@decky/ui';

type Request = {
  id: string; source: string; target: string; appid: string; offline: boolean;
  phase: 'login' | 'offline';
};
type Prepared = { error: string } | { request: Request; name: string };
const prepare = callable<[string, string, string, boolean], Prepared>('prepare_switch');
export const pendingSwitch = callable<[], Request | null>('pending_switch');
export const cancelSwitch = callable<[string], boolean>('cancel_switch');
const advance = callable<[string, Request['phase'], string, boolean], 'offline' | 'finish' | null>('advance_switch');
const notify = (body: string) => { toaster.toast({ title: 'Quick User Switcher', body }); };
const unavailable = '无法确认切换结果，请查看 Steam 当前状态。不会自动重试或切回。';

// These are Steam UI actions, not password or token APIs. Steam performs the login.
type UserActions = typeof SteamClient.User & { RestartAsUser?(accountName: string): void };
type LoginStore = { secureComputer: boolean; GetLoginUsers(): { accountName: string }[] };
function selectable(name: string) {
  const store = (window as Window & { loginStore?: LoginStore }).loginStore;
  if (store?.secureComputer !== true) return false;
  const current = window.App?.m_CurrentUser?.strAccountName;
  return store.GetLoginUsers?.().filter(u => u.accountName !== current).slice(0, 8)
    .some(u => u.accountName === name) === true;
}

export function currentPlayer() {
  const app = window.App as Window['App'] & { BHasCurrentUser?(): boolean; GetServicesInitialized?(): boolean };
  const user = app?.m_CurrentUser;
  if (app?.BHasCurrentUser?.() !== true || app.GetServicesInitialized?.() !== true ||
      typeof user?.strSteamID !== 'string' || !/^\d{17}$/.test(user.strSteamID) ||
      typeof user.bIsOfflineMode !== 'boolean') return null;
  return { id: user.strSteamID, offline: user.bIsOfflineMode };
}

function idle() {
  const router = Router as typeof Router & { IsAnyAppRunning?(): boolean };
  return router?.IsAnyAppRunning ? router.IsAnyAppRunning() === false :
    router?.RunningApps?.length === 0 && !router.MainRunningApp;
}

export function switchPrompt(name: string, offline: boolean, play = false) {
  return `切换到 ${name}？` + (offline ? '系统保持联网。目标账号可能先上线，再自动请求 Steam 离线模式。若切换失败，账号可能保持在线。' : '本次不请求离线模式。') +
    (play ? `确认目标账号${offline ? '离线' : '在线'}后启动游戏。` : '');
}

let active: AbortController | undefined;
let opening = false;
export async function switchUser(target: string, appid: string, offline: boolean) {
  if (opening) return;
  const signal = active?.signal;
  const source = currentPlayer()?.id;
  if (!signal || signal.aborted || !source || source === target) return notify('账号尚未就绪或已经选中，请刷新。');
  if (!idle()) return notify('请先退出正在运行的游戏，并等 Steam 加载完成。');
  const api = globalThis.SteamClient?.User as UserActions | undefined;
  if (!api?.RestartAsUser || (offline && !api.GoOffline)) return notify('Steam 切号或离线接口不可用，未切换。');
  opening = true;
  let request: Request | undefined;
  try {
    const result = await prepare(source, target, appid, offline);
    if ('error' in result) return notify(result.error);
    request = result.request;
    if (signal.aborted || currentPlayer()?.id !== source || !idle() || !selectable(result.name)) {
      await cancelSwitch(request.id);
      return notify('当前状态已变化，或 Steam 未提供该账号的切换选项。');
    }
    Navigation?.CloseSideMenus?.();
    // Only a user click may initiate a switch. UI reloads only resume the follow-up.
    api.RestartAsUser(result.name);
    watchSwitch(request);
  } catch {
    if (request) await cancelSwitch(request.id).catch(() => false);
    notify(unavailable);
  } finally { opening = false; }
}

// Decky can reconnect after the UI mounts. Only retry reads, never Steam actions.
async function readPending(signal: AbortSignal) {
  for (let attempt = 0; !signal.aborted; attempt++) {
    try { return await pendingSwitch(); }
    catch (error) {
      if (attempt >= 4) throw error;
      await new Promise(resolve => setTimeout(resolve, 1000));
    }
  }
  return null;
}

async function resume(signal: AbortSignal, initial?: Request) {
  const first = initial ?? await readPending(signal);
  if (!first) return;
  let request = first;
  let last = '';
  while (!signal.aborted) {
    const user = currentPlayer();
    const { id, source, target, phase, offline, appid } = request;
    if (user && user.id !== target && (phase !== 'login' || user.id !== source)) {
      await cancelSwitch(id);
      return notify('不是目标账号，已取消后续操作。');
    }
    const ready = user?.id === target && (user.offline === offline || (phase === 'login' && offline));
    const state = ready ? `${phase}:${user.offline}` : '';
    // Require two consecutive ready samples, including after a UI reload.
    if (user && state && state === last) {
      if (!idle()) {
        await cancelSwitch(id);
        return notify('有游戏运行或状态未就绪，已停止后续操作。');
      }
      const action = await advance(id, phase, user.id, user.offline);
      if (signal.aborted || !action) return;
      const live = currentPlayer();
      if (live?.id !== target || live.offline !== user.offline || !idle()) {
        await cancelSwitch(id);
        return notify('账号、模式或游戏状态变化，已停止后续操作。');
      }
      if (action === 'offline') {
        const api = globalThis.SteamClient?.User;
        if (phase !== 'login' || !offline || live.offline || !api?.GoOffline) {
          await cancelSwitch(id);
          return notify('无法请求离线模式，未启动游戏。');
        }
        try {
          api.GoOffline();
        } catch {
          await cancelSwitch(id);
          return notify('Steam 未能进入离线模式，未启动游戏。');
        }
      } else if (action === 'finish' && live.offline === offline) {
        if (!appid) return notify(offline ? '已确认目标账号处于离线模式。' : '目标账号已在线登录。');
        const apps = globalThis.SteamClient?.Apps;
        if (!apps?.RunGame) return notify('Steam 启动游戏接口不可用。');
        apps.RunGame(appid, '', -1, 404);
        return;
      }
    }
    last = state;
    await new Promise(resolve => setTimeout(resolve, 1000));
    if (signal.aborted) return;
    const next = await readPending(signal);
    if (signal.aborted) return;
    if (!next || next.id !== first.id) return notify('切换请求已结束，未执行更多操作。');
    request = next;
  }
}

export function watchSwitch(request?: Request) {
  active?.abort();
  active = new AbortController();
  const signal = active.signal;
  void resume(signal, request).catch(() => { if (!signal.aborted) notify(unavailable); });
  return () => active?.abort();
}
