import os
import pwd
import re
import time
import uuid
from pathlib import Path

import decky
from settings import SettingsManager

settingsDir = os.environ.get('DECKY_PLUGIN_SETTINGS_DIR', '/tmp')
settings = SettingsManager(name='settings', settings_directory=settingsDir)
settings.read()


def get_steam_user():
    user = os.environ.get('DECKY_USER')
    if user:
        return user
    for path in (Path('/home/deck/.steam'), Path.home() / '.steam'):
        if path.exists():
            try:
                return path.owner()
            except (KeyError, OSError):
                pass
    return 'deck'


STEAM_USER = get_steam_user()
try:
    STEAM_HOME = Path(pwd.getpwnam(STEAM_USER).pw_dir)
except KeyError:
    STEAM_HOME = Path(f'/home/{STEAM_USER}')


def _running_game_processes(uid: int, proc_root: str = '/proc'):
    """Detect game runtimes that Steam's UI may not list (e.g. external Proton games)."""
    try:
        entries = list(Path(proc_root).iterdir())
    except OSError:
        return ['process-list-unavailable']
    found = []
    for entry in entries:
        if not entry.name.isdecimal():
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            comm = (entry / 'comm').read_text(errors='ignore').strip().lower()
        except OSError:
            continue
        if comm.startswith('wine') or comm.endswith('.exe'):
            found.append(comm)
            continue
        try:
            cmdline = (entry / 'cmdline').read_bytes().lower()
        except OSError:
            continue
        if any(marker in cmdline for marker in (b'/steamapps/common/', b'/compatdata/', b'/steamapps/proton')):
            found.append(comm or entry.name)
    return found


class Plugin:
    STEAM_CONFIG_PATH = STEAM_HOME / '.local/share/Steam/config'
    LOGINUSERS_VDF = STEAM_CONFIG_PATH / 'loginusers.vdf'
    USERDATA_PATH = STEAM_HOME / '.local/share/Steam/userdata'
    _pending = None

    async def _main(self):
        decky.logger.info('Quick User Switcher loaded')

    async def _unload(self):
        self._pending = None

    def _running_games(self):
        try:
            uid = pwd.getpwnam(STEAM_USER).pw_uid
        except KeyError:
            return ['steam-user-unavailable']
        return _running_game_processes(uid)

    async def get_setting(self, key: str, default):
        return settings.getSetting(key, default)

    async def set_setting(self, key: str, value):
        if key not in ('show_switch_confirmation', 'switch_offline') or not isinstance(value, bool):
            return False
        settings.setSetting(key, value)
        settings.commit()
        return True

    async def get_users(self):
        try:
            text = self.LOGINUSERS_VDF.read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            return []
        users = []
        for steamid, block in re.findall(r'"([0-9]{17})"\s*\{([^}]*)\}', text):
            fields = {key.lower(): value for key, value in re.findall(
                r'"(AccountName|PersonaName|MostRecent|AutoLogin|Timestamp)"\s+"([^"]*)"', block, re.I)}
            name = fields.get('accountname')
            if name:
                stamp = fields.get('timestamp', '')
                users.append(dict(steamid=steamid, accountName=name,
                                  personaName=fields.get('personaname') or name,
                                  mostRecent=fields.get('mostrecent', fields.get('autologin')) == '1',
                                  timestamp=int(stamp) if stamp.isdecimal() else 0))
        return sorted(users, key=lambda user: user['timestamp'], reverse=True)

    async def get_current_user(self):
        users = await self.get_users()
        return next((user for user in users if user['mostRecent']), None)

    async def get_game_owner(self, appid: str):
        if not re.fullmatch(r'[1-9][0-9]{0,9}', appid):
            return None
        libraries = [self.STEAM_CONFIG_PATH.parent / 'steamapps']
        try:
            text = (self.STEAM_CONFIG_PATH / 'libraryfolders.vdf').read_text(encoding='utf-8')
            libraries.extend(Path(path) / 'steamapps' for path in re.findall(r'"path"\s+"([^"]+)"', text))
        except (OSError, UnicodeError):
            pass
        for folder in libraries:
            try:
                text = (folder / f'appmanifest_{appid}.acf').read_text(encoding='utf-8')
            except (OSError, UnicodeError):
                continue
            result = {}
            for field, key in [('LastOwner', 'last_owner'), ('InstalledBy', 'installed_by')]:
                match = re.search(rf'"{field}"\s+"([0-9]+)"', text, re.I)
                if match:
                    result[key] = match[1]
            return result or None
        return None

    async def get_local_owners(self, appid: str):
        owners = []
        if not re.fullmatch(r'[1-9][0-9]{0,9}', appid) or not self.USERDATA_PATH.is_dir():
            return owners
        for directory in self.USERDATA_PATH.iterdir():
            if not directory.name.isdecimal():
                continue
            try:
                text = (directory / 'config/localconfig.vdf').read_text(encoding='utf-8', errors='ignore')
            except OSError:
                continue
            match = re.search(rf'"{appid}"\s*({{)', text)
            if not match:
                continue
            depth = 0
            quoted = False
            for i in range(match.start(1), len(text)):
                char = text[i]
                if char == '"' and text[i-1] != '\\':
                    quoted = not quoted
                elif not quoted and char == '{':
                    depth += 1
                elif not quoted and char == '}':
                    depth -= 1
                    if depth == 0:
                        played = re.search(r'"PlayTime"\s+"(\d+)"', text[match.start(1):i], re.I)
                        if played and int(played[1]) > 0:
                            owners.append(str(76561197960265728 + int(directory.name)))
                        break
        return owners

    # Both account selection and GoOffline may replace the Steam UI. The backend
    # remembers only the intent; it never signs in, restarts Steam or edits VDFs.
    async def pending_switch(self):
        if self._pending and time.monotonic() >= self._pending['expires']:
            decky.logger.warn('Switch expired during %s; no further action' % self._pending['phase'])
            self._pending = None
        return self._pending

    async def prepare_switch(self, source, target, appid, offline):
        if (not isinstance(offline, bool) or not isinstance(appid, str)
                or (appid and not re.fullmatch(r'[1-9][0-9]{0,9}', appid))
                or not isinstance(source, str) or not re.fullmatch(r'[0-9]{17}', source)
                or source == target):
            return {'error': '无效的切换请求，请刷新后重试。'}
        names = [u['accountName'] for u in await self.get_users() if u['steamid'] == target]
        if len(names) != 1:
            return {'error': '账号列表已变化，请刷新后重试。'}
        if offline is not settings.getSetting('switch_offline', True):
            return {'error': '离线开关已变化，请重新打开页面。'}
        if await self.pending_switch():
            return {'error': '已有切换请求，可在插件面板取消。'}
        if self._running_games():
            return {'error': '检测到游戏仍在运行。请先完全退出游戏，并等 Steam 加载完成再切换。'}
        self._pending = dict(id=uuid.uuid4().hex, source=source, target=target, phase='login',
                             appid=appid, offline=offline, expires=time.monotonic() + 120)
        decky.logger.info(f'Switch prepared: offline={offline}, play={bool(appid)}')
        return {'request': self._pending, 'name': names[0]}

    async def cancel_switch(self, request_id):
        request = await self.pending_switch()
        if not request or request['id'] != request_id:
            return False
        self._pending = None
        decky.logger.info('Switch follow-up cancelled; leaving Steam as-is')
        return True

    async def advance_switch(self, request_id, phase, steamid, offline):
        # Compare and advance in one event-loop turn. A stale UI must not repeat
        # the mode change, consume a newer request or launch a second copy.
        request = await self.pending_switch()
        if not request or request['id'] != request_id or phase != request['phase']:
            return None
        if request['target'] != steamid or not isinstance(offline, bool):
            await self.cancel_switch(request_id)
            return None
        if offline != request['offline']:
            if phase != 'login' or not request['offline']:
                return None
            self._pending = dict(request, phase='offline', expires=time.monotonic() + 60)
            decky.logger.info('Target login confirmed; requesting Steam Offline Mode')
            return 'offline'
        self._pending = None
        decky.logger.info(f'Target account and mode confirmed: offline={offline}, play={bool(request["appid"])}')
        return 'finish'
