import asyncio
import hashlib
import json
import os
import pwd
import re
import subprocess
import tempfile
import time
from pathlib import Path

# The decky plugin module is located at decky-loader/plugin
# For easy intellisense checkout the decky-loader code repo
# and add the `decky-loader/plugin/imports` path to `python.analysis.extraPaths` in `.vscode/settings.json`
import decky

# Initialize decky-loader settings manager
from settings import SettingsManager
settingsDir = os.environ.get("DECKY_PLUGIN_SETTINGS_DIR", "/tmp")
settings = SettingsManager(name="settings", settings_directory=settingsDir)
settings.read()


def get_steam_user():
    """Get the username of the user running Steam (typically 'deck' on Steam Deck)."""
    # Try DECKY_USER environment variable first (set by decky-loader)
    decky_user = os.environ.get("DECKY_USER")
    if decky_user:
        return decky_user
    # Fallback: check who owns the Steam directory
    steam_paths = [
        Path("/home/deck/.steam"),
        Path.home() / ".steam"
    ]
    for steam_path in steam_paths:
        if steam_path.exists():
            try:
                return steam_path.owner()
            except (KeyError, OSError):
                pass
    # Default fallback for Steam Deck
    return "deck"


# Get the Steam user dynamically
STEAM_USER = get_steam_user()
try:
    STEAM_HOME = Path(pwd.getpwnam(STEAM_USER).pw_dir)
except KeyError:
    STEAM_HOME = Path(f"/home/{STEAM_USER}")


def _insert_vdf_fields(block: str, fields: dict) -> str:
    """Insert key/value fields before the closing brace of a VDF block."""
    close = block.rfind("}")
    if close == -1:
        return block

    indent = "\t\t\t"
    for line in reversed(block[:close].splitlines()):
        if line.strip():
            match = re.match(r'^(\s*)"', line)
            if match:
                indent = match.group(1)
            break

    additions = "".join(f'\n{indent}"{key}"\t\t"{value}"' for key, value in fields.items())
    return block[:close].rstrip() + additions + "\n" + block[close:]


def _set_offline_fields(block: str, offline: bool) -> str:
    """Set WantsOfflineMode/SkipOfflineModeWarning on one loginusers.vdf block."""
    value = "1" if offline else "0"
    missing = {}

    for key in ("WantsOfflineMode", "SkipOfflineModeWarning"):
        pattern = rf'("{key}"\s+)"[^"]*"'
        if re.search(pattern, block, re.IGNORECASE):
            block = re.sub(pattern, rf'\g<1>"{value}"', block, flags=re.IGNORECASE)
        elif offline:
            missing[key] = value

    if missing:
        block = _insert_vdf_fields(block, missing)

    return block


def _log_anchor(handle, offset):
    # Detect copy-truncate followed by regrowth past the old offset.
    size = min(offset, 64)
    handle.seek(offset - size)
    return hashlib.sha256(handle.read(size)).hexdigest()


def _log_cursor(path: Path):
    try:
        with path.open('rb') as handle:
            stat = os.fstat(handle.fileno())
            return stat.st_dev, stat.st_ino, stat.st_size, _log_anchor(handle, stat.st_size)
    except OSError:
        return None


def _read_log_since(path: Path, cursor) -> str:
    if not cursor:
        return ""
    try:
        device, inode, offset, anchor = cursor
        with path.open('rb') as handle:
            stat = os.fstat(handle.fileno())
            if (stat.st_dev, stat.st_ino) != (device, inode) or not 0 <= offset <= stat.st_size:
                return ""
            if _log_anchor(handle, offset) != anchor:
                return ""
            data = handle.read()
            # A writer can still be in the middle of a state change.
            return data[:data.rfind(b'\n') + 1].decode('utf-8', errors='replace')
    except OSError:
        return ""


def _steam3_account_id(steamid: str):
    try:
        account_id = int(steamid) - 76561197960265728
    except (TypeError, ValueError):
        return None
    return account_id if 0 < account_id < 2**32 else None


def _has_online_login(log_text: str, steamid: str) -> bool:
    account_id = _steam3_account_id(steamid)
    if account_id is None:
        return False
    for line in reversed(log_text.splitlines()):
        event = re.search(r'\[([^,\]]+),[^\]]+\]\s+\[U:1:(\d+)\]\s+(.+)$', line)
        if not event:
            continue
        state, user, message = event.groups()
        # LogOff() itself still carries the old [Logged On] prefix.
        if state != 'Logged On' or message.startswith(('LogOff(', 'ConnectionDisconnected(')):
            return False
        if user != str(account_id):
            return False
        if re.fullmatch(r'RecvMsgClientLogOnResponse\(\)\s*:\s*processing complete\s*', message):
            return True
    return False


def _ui_login_complete(login_log: str, offline: bool) -> bool:
    in_mode = False
    complete = False
    for line in login_log.splitlines():
        if 'Start offline' in line or 'Starting login' in line:
            in_mode = (line.rstrip().endswith('Start offline - 1') if offline else
                       'Starting login' in line or line.rstrip().endswith('Start offline - 0'))
            complete = False
        elif 'SetLoginState:' in line:
            complete = in_mode and line.rstrip().endswith('SetLoginState: Success - OK')
    return complete


def _has_offline_login(steamui_log: str, webhelper_log: str, username: str) -> bool:
    if not username or not username.strip() or not _ui_login_complete(steamui_log, offline=True):
        return False
    starts = [line for line in steamui_log.splitlines() if 'Start offline' in line or 'Starting login' in line]
    for line in reversed(webhelper_log.splitlines()):
        if 'Login: Signing in ' in line:
            return False
        if 'Login: OnLoginStateChange ' not in line:
            continue
        # Steam prints one separator before the raw AccountName, which may itself start with a space.
        if line.partition('Login: OnLoginStateChange ')[2].rstrip() != f'{username} 5 1 0 0':
            return False
        timestamp = r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]'
        start = re.match(timestamp, starts[-1])
        state = re.match(timestamp, line)
        if start and state:
            return state[1] >= start[1]
        return len(starts) == 1 and not start and not state
    return False


def _save_marker(path, data):
    # Both markers are shared across reloads. Publish only a complete, private file.
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as temp:
        try:
            json.dump(data, temp)
            temp.close()
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


class Plugin:
    # Paths are determined dynamically based on the Steam user
    STEAM_CONFIG_PATH = STEAM_HOME / ".local/share/Steam/config"
    LOGINUSERS_VDF = STEAM_CONFIG_PATH / "loginusers.vdf"
    USERDATA_PATH = STEAM_HOME / ".local/share/Steam/userdata"
    # Registry file contains AutoLoginUser - key for account switching!
    REGISTRY_VDF = STEAM_HOME / ".steam/registry.vdf"
    # Steam client settings (AlwaysShowUserChooser lives in WebStorage/Auth)
    CONFIG_VDF = STEAM_CONFIG_PATH / "config.vdf"
    # File to store pending game launch after account switch
    PENDING_LAUNCH_FILE = Path("/tmp/decky_multiuser_pending_launch.json")
    # Saved "always ask which account at startup" preference for the running switch
    CHOOSER_RESTORE_FILE = Path("/tmp/decky_multiuser_chooser_restore.json")
    CONNECTION_LOG = STEAM_HOME / ".local/share/Steam/logs/connection_log.txt"
    LOGIN_LOG = STEAM_HOME / ".local/share/Steam/logs/steamui_login.txt"
    WEBHELPER_LOG = STEAM_HOME / ".local/share/Steam/logs/webhelper_js.txt"
    SWITCH_LOCK = asyncio.Lock()
    
    # Asyncio-compatible long-running code, executed in a task when the plugin is loaded
    async def _main(self):
        decky.logger.info("Quick User Switcher loaded")

    # Settings management
    async def get_setting(self, key: str, default):
        """Get a setting value"""
        return settings.getSetting(key, default)
    
    async def set_setting(self, key: str, value):
        """Set a setting value"""
        settings.setSetting(key, value)
        settings.commit()
        return True

    # --- Steam account chooser ("ask which account each time Steam starts") ---
    def _get_user_chooser_value(self):
        """Return AlwaysShowUserChooser from config.vdf as '0'/'1', or None."""
        try:
            if not self.CONFIG_VDF.exists():
                return None
            with open(self.CONFIG_VDF, 'r', encoding='utf-8') as f:
                content = f.read()
            match = re.search(r'"AlwaysShowUserChooser"\s+"([^"]*)"', content, re.IGNORECASE)
            if match and match.group(1) in ("0", "1"):
                return match.group(1)
        except Exception as e:
            decky.logger.warn(f"Failed to read AlwaysShowUserChooser: {e}")
        return None

    def _set_user_chooser_value(self, value: str) -> bool:
        """Write AlwaysShowUserChooser to config.vdf. Only call while Steam is stopped."""
        try:
            if not self.CONFIG_VDF.exists():
                decky.logger.warn(f"config.vdf not found at {self.CONFIG_VDF}")
                return False
            # Change just the existing one-byte preference, not the rest of config.vdf.
            with self.CONFIG_VDF.open('r+b') as handle:
                matches = list(re.finditer(rb'"AlwaysShowUserChooser"\s+"([01])"', handle.read(), re.I))
                if len(matches) != 1 or value not in ('0', '1'):
                    return False
                entry = matches[0]
                if entry[1] != value.encode('ascii'):
                    handle.seek(entry.start(1))
                    handle.write(value.encode('ascii'))
            return True
        except Exception as e:
            decky.logger.error(f"Failed to set AlwaysShowUserChooser={value}: {e}")
            return False

    def _write_chooser_restore(self, value: str, ready: bool = False):
        """Persist the user's chooser preference across Steam restarts."""
        try:
            _save_marker(self.CHOOSER_RESTORE_FILE, {
                'value': value, 'ready': ready, 'created': time.time(),
            })
            return True
        except OSError as e:
            decky.logger.warn(f"Failed to write chooser restore marker: {e}")
            return False

    def _read_chooser_restore(self):
        """Return {'value': '0'/'1', 'ready': bool}, or None."""
        try:
            if not self.CHOOSER_RESTORE_FILE.exists():
                return None
            with open(self.CHOOSER_RESTORE_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            value = str(data.get("value", ""))
            if value not in ("0", "1"):
                return None
            ready = bool(data.get("ready", False))
            created = float(data.get("created", 0) or 0)
            # A switch that never reached its final phase must not leave the
            # chooser disabled forever; allow restoration after 10 minutes.
            if not ready and created and time.time() - created > 600:
                decky.logger.warn("Chooser restore marker is stale; allowing restore")
                self._write_chooser_restore(value, ready=True)
                ready = True
            return {"value": value, "ready": ready}
        except Exception as e:
            decky.logger.warn(f"Failed to read chooser restore marker: {e}")
            return None

    def _mark_chooser_restore_ready(self):
        """Allow the frontend to restore the chooser after the final login."""
        data = self._read_chooser_restore()
        if not data:
            return
        self._write_chooser_restore(data["value"], ready=True)

    def _clear_chooser_restore(self):
        try:
            if self.CHOOSER_RESTORE_FILE.exists():
                self.CHOOSER_RESTORE_FILE.unlink()
        except Exception as e:
            decky.logger.warn(f"Failed to clear chooser restore marker: {e}")

    async def get_user_chooser_restore(self):
        if self.SWITCH_LOCK.locked():
            return 'pending'
        data = self._read_chooser_restore()
        if not data:
            return None
        return data['value'] if data['ready'] else 'pending'

    async def clear_user_chooser_restore(self):
        """Don't let a late acknowledgement discard a subsequent switch's marker."""
        data = self._read_chooser_restore()
        if self.SWITCH_LOCK.locked() or not data or not data['ready']:
            return False
        self._clear_chooser_restore()
        return not self.CHOOSER_RESTORE_FILE.exists()

    async def _check_pending_launch(self):
        if not self.PENDING_LAUNCH_FILE.exists():
            return
        try:
            data = json.loads(self.PENDING_LAUNCH_FILE.read_text(encoding='utf-8'))
            self.PENDING_LAUNCH_FILE.unlink()
            # A delayed frontend reload must not launch an old request under another account.
            if not 0 <= time.time() - data.get('timestamp', 0) <= 60:
                return
            appid = str(data.get('appid', ''))
            user = await self.get_current_user()
            if (not re.fullmatch(r'[1-9][0-9]{0,9}', appid) or not user
                    or user['steamid'] != data.get('steamid')
                    or not self._login_confirmed(user, data['offline'], data['cursors'])):
                decky.logger.warn('Discarded unconfirmed game launch')
                return
            subprocess.run(
                ['sudo', '-u', STEAM_USER, 'steam', f'steam://rungameid/{appid}'],
                capture_output=True, text=True, timeout=10, check=True,
            )
            decky.logger.info(f'Game {appid} launch triggered')
        except Exception as e:
            decky.logger.error(f'Error checking pending launch: {e}')
            self._clear_pending_launch()

    def _save_pending_launch(self, appid, steamid, offline, cursors):
        try:
            _save_marker(self.PENDING_LAUNCH_FILE, {
                'appid': appid, 'steamid': steamid, 'offline': offline,
                'cursors': cursors, 'timestamp': time.time(),
            })
        except OSError as e:
            decky.logger.error(f'Error saving pending launch: {e}')

    # Function called first during the unload process, utilize this to handle your plugin being stopped, but not
    # completely removed
    async def _unload(self):
        decky.logger.info("Quick User Switcher unloaded")

    # Function called after `_unload` during uninstall, utilize this to clean up processes and other remnants of your
    # plugin that may remain on the system
    async def _uninstall(self):
        decky.logger.info("Quick User Switcher uninstalled")

    # Migrations that should be performed before entering `_main()`.
    async def _migration(self):
        decky.logger.info("Migrating Quick User Switcher")
    
    async def trigger_pending_launch(self):
        """The frontend can load while the last login is still being verified."""
        async with self.SWITCH_LOCK:
            await self._check_pending_launch()

    async def get_users(self):
        """Get list of all Steam users from loginusers.vdf"""
        try:
            if not self.LOGINUSERS_VDF.exists():
                decky.logger.error(f"loginusers.vdf not found at {self.LOGINUSERS_VDF}")
                return []
            
            with open(self.LOGINUSERS_VDF, 'r', encoding='utf-8') as f:
                content = f.read()
            
            users = []
            user_blocks = list(re.finditer(r'"(\d+)"\s*\{([^}]+)\}', content, re.DOTALL))

            for match in user_blocks:
                steamid = match.group(1)
                user_data = match.group(2)
                
                account_match = re.search(r'"AccountName"\s+"([^"]+)"', user_data, re.IGNORECASE)
                persona_match = re.search(r'"PersonaName"\s+"([^"]+)"', user_data, re.IGNORECASE)
                recent_match = re.search(
                    r'"(?:mostrecent|AutoLogin)"\s+"([^"]+)"',
                    user_data,
                    re.IGNORECASE,
                )
                timestamp_match = re.search(r'"Timestamp"\s+"([^"]+)"', user_data, re.IGNORECASE)
                
                if account_match:
                    users.append({
                        'steamid': str(steamid).strip(),
                        'accountName': account_match.group(1),
                        'personaName': persona_match.group(1) if persona_match else account_match.group(1),
                        'mostRecent': (recent_match.group(1) == "1") if recent_match else False,
                        'timestamp': int(timestamp_match.group(1)) if timestamp_match else 0
                    })
            
            users.sort(key=lambda x: x['timestamp'], reverse=True)
            return users
            
        except Exception as e:
            decky.logger.error(f"Error reading users: {e}")
            return []
    
    async def get_current_user(self):
        """Get the currently logged-in Steam user"""
        try:
            users = await self.get_users()
            for user in users:
                if user['mostRecent']:
                    return user
            return users[0] if users else None
        except Exception as e:
            decky.logger.error(f"Error getting current user: {e}")
            return None
    
    async def get_game_owner(self, appid: str):
        """Find which user owns the installed game by checking appmanifest"""
        try:
            library_folders = [self.STEAM_CONFIG_PATH.parent / "steamapps"]
            
            library_vdf = self.STEAM_CONFIG_PATH / "libraryfolders.vdf"
            if library_vdf.exists():
                with open(library_vdf, 'r', encoding='utf-8') as f:
                    content = f.read()
                paths = re.findall(r'"path"\s+"([^"]+)"', content)
                for p in paths:
                    path_obj = Path(p) / "steamapps"
                    if path_obj not in library_folders:
                        library_folders.append(path_obj)
            
            manifest_file = None
            for lib in library_folders:
                candidate = lib / f"appmanifest_{appid}.acf"
                if candidate.exists():
                    manifest_file = candidate
                    break
            
            if not manifest_file:
                return None
                
            with open(manifest_file, 'r', encoding='utf-8') as f:
                content = f.read()
            
            result = {}
            owner_match = re.search(r'"LastOwner"\s+"(\d+)"', content, re.IGNORECASE)
            if owner_match:
                result["last_owner"] = owner_match.group(1)
            
            installer_match = re.search(r'"InstalledBy"\s+"(\d+)"', content, re.IGNORECASE)
            if installer_match:
                result["installed_by"] = installer_match.group(1)

            if not result.get("last_owner") and not result.get("installed_by"):
                decky.logger.warn(f"Found manifest for {appid} but no owner info found")
                
            return result
            
        except Exception as e:
            decky.logger.error(f"Error getting game owner: {e}")
            return None

    async def get_local_owners(self, appid: str):
        """Scan userdata folders to find users who have config for this app (played/owned)"""
        owners = []
        if not self.USERDATA_PATH.exists():
            return []
            
        for user_dir in self.USERDATA_PATH.iterdir():
            if not user_dir.is_dir() or not user_dir.name.isdigit():
                continue
                
            local_config = user_dir / "config" / "localconfig.vdf"
            if not local_config.exists():
                continue
                
            try:
                with open(local_config, 'r', encoding='utf-8', errors='ignore') as f:
                    content = f.read()
                    
                    # Find the AppID block
                    match = re.search(rf'"{appid}"\s*({{)', content)
                    if match:
                        start_brace_idx = match.start(1)
                        
                        # Find matching closing brace
                        depth = 0
                        in_quote = False
                        end_brace_idx = -1
                        
                        for i in range(start_brace_idx, len(content)):
                            char = content[i]
                            if char == '"' and (i == 0 or content[i-1] != '\\'):
                                in_quote = not in_quote
                            elif not in_quote:
                                if char == '{':
                                    depth += 1
                                elif char == '}':
                                    depth -= 1
                                    if depth == 0:
                                        end_brace_idx = i
                                        break
                        
                        if end_brace_idx != -1:
                            block_content = content[start_brace_idx:end_brace_idx+1]
                            
                            pt_match = re.search(r'"PlayTime"\s+"(\d+)"', block_content, re.IGNORECASE)
                            if pt_match:
                                playtime = int(pt_match.group(1))
                                if playtime > 0:
                                    steam3 = int(user_dir.name)
                                    steam64 = steam3 + 76561197960265728
                                    owners.append(str(steam64))

            except Exception as e:
                decky.logger.error(f"Error scanning user {user_dir.name}: {e}")
                
        return owners

    def _set_offline_only(self, steamid: str, offline: bool):
        """Toggle the offline flags on one loginusers.vdf block."""
        original = self.LOGINUSERS_VDF.read_bytes().decode('utf-8')
        updated, count = re.subn(
            rf'"{steamid}"\s*\{{[^}}]+\}}',
            lambda match: _set_offline_fields(match[0], offline), original,
        )
        if count != 1:
            raise RuntimeError('Cannot identify a unique account for the requested mode')
        if updated != original:
            self.LOGINUSERS_VDF.write_bytes(updated.encode('utf-8'))

    def _login_cursors(self, offline: bool):
        identity_log = self.WEBHELPER_LOG if offline else self.CONNECTION_LOG
        return _log_cursor(self.LOGIN_LOG), _log_cursor(identity_log)

    def _login_confirmed(self, user, offline, cursors):
        login = _read_log_since(self.LOGIN_LOG, cursors[0])
        if offline:
            webhelper = _read_log_since(self.WEBHELPER_LOG, cursors[1])
            return _has_offline_login(login, webhelper, user['accountName'])
        connection = _read_log_since(self.CONNECTION_LOG, cursors[1])
        return _has_online_login(connection, user['steamid']) and _ui_login_complete(login, offline=False)

    async def _wait_for_login(self, user, offline, cursors, timeout):
        mode = 'offline' if offline else 'online'
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._login_confirmed(user, offline, cursors):
                decky.logger.info(f'Target account and {mode} login confirmed')
                return True
            await asyncio.sleep(1)
        decky.logger.warn(f'No matching {mode} identity and UI success within {timeout}s')
        return False

    def _select_user(self, user, backup):
        registry, count = re.subn(
            r'("AutoLoginUser"\s+")[^"]*"', lambda m: m[1] + user['accountName'] + '"',
            backup[self.REGISTRY_VDF].decode('utf-8'), flags=re.IGNORECASE,
        )
        if count != 1:
            raise RuntimeError('Cannot identify the active account setting')

        def select(match):
            target = match[1] == user['steamid']
            value = '1' if target else '0'
            # Select the account without changing RememberPassword or AllowAutoLogin.
            block = re.sub(r'("(?:MostRecent|AutoLogin)"\s+)"[01]"',
                           lambda m: m[1] + f'"{value}"', match[0], flags=re.IGNORECASE)
            if not target:
                return block
            if not re.search(r'"MostRecent"', block, re.IGNORECASE):
                block = _insert_vdf_fields(block, {'MostRecent': '1'})
            return _set_offline_fields(block, False)

        users = re.sub(r'"(\d+)"\s*\{[^}]+\}', select, backup[self.LOGINUSERS_VDF].decode('utf-8'))
        self.REGISTRY_VDF.write_bytes(registry.encode('utf-8'))
        self.LOGINUSERS_VDF.write_bytes(users.encode('utf-8'))

    def _clear_pending_launch(self):
        try:
            self.PENDING_LAUNCH_FILE.unlink(missing_ok=True)
        except Exception as e:
            decky.logger.warn(f"Failed to clear pending game launch: {e}")

    async def switch_user(self, steamid: str, username: str, appid: str = None, offline: bool = True):
        if self.SWITCH_LOCK.locked():
            decky.logger.warn('Ignoring concurrent account switch')
            return {'success': False, 'error': 'An account switch is already in progress'}

        # Restarting Steam can disconnect the frontend RPC. The backend task owns
        # the lock until the final login or the single recovery attempt finishes.
        await self.SWITCH_LOCK.acquire()
        self._switch_task = asyncio.create_task(self._switch_user_locked(steamid, username, appid, offline))
        self._switch_task.add_done_callback(lambda _: self.SWITCH_LOCK.release())
        return await asyncio.shield(self._switch_task)

    async def _switch_user_locked(self, steamid, username, appid, offline):
        users = await self.get_users()
        target = next((u for u in users if u['steamid'] == steamid), None)
        if not target or target['accountName'] != username or _steam3_account_id(steamid) is None:
            return {'success': False, 'error': 'Account list changed; refresh and try again'}
        if target['mostRecent']:
            return {'success': False, 'error': 'This account is already selected'}
        modes = (False, True) if offline else (False,)
        if any(not all(self._login_cursors(mode)) for mode in modes):
            return {'success': False, 'error': 'Required Steam login logs are unavailable'}
        if not self.REGISTRY_VDF.is_file() or not self.CONFIG_VDF.is_file():
            return {'success': False, 'error': 'Steam configuration is unavailable'}

        session_env = self._read_session_env()
        self._clear_pending_launch()
        if not await self._stop_steam():
            return {'success': False, 'error': 'Steam did not stop; no settings changed'}

        # Steam rewrites the files on exit. Keep the post-shutdown snapshot in
        # this task, not in a shared, predictable backup directory.
        backup = {}
        previous = None
        running = False
        chooser_value = None
        try:
            users = await self.get_users()
            previous = next((u for u in users if u['mostRecent']), None)
            if not any(u['steamid'] == steamid and u['accountName'] == username for u in users):
                raise RuntimeError('Target account changed during shutdown')
            pending = self._read_chooser_restore()
            chooser_value = pending['value'] if pending else self._get_user_chooser_value()
            if chooser_value is not None:
                if not self._write_chooser_restore(chooser_value):
                    raise RuntimeError('Could not save the account chooser preference')
                if not self._set_user_chooser_value('0'):
                    raise RuntimeError('Could not temporarily disable the account chooser')

            backup = {path: path.read_bytes() for path in (self.LOGINUSERS_VDF, self.REGISTRY_VDF)}
            self._select_user(target, backup)
            for mode in modes:
                if mode:
                    if not await self._stop_steam():
                        return {'success': False, 'error': 'Could not stop Steam for offline restart'}
                    running = False
                    # Steam may have persisted its in-memory setting again on exit.
                    if chooser_value is not None and not self._set_user_chooser_value('0'):
                        raise RuntimeError('Cannot suppress chooser for offline restart')
                    self._set_offline_only(steamid, True)
                cursors = self._login_cursors(mode)
                if not all(cursors):
                    raise RuntimeError('Steam login logs disappeared during the switch')
                result = await self._start_steam(mode, session_env)
                if not result.get('success'):
                    raise RuntimeError(result.get('error') or 'Steam failed to start')
                running = True
                if not await self._wait_for_login(target, mode, cursors, 25 if mode else 35):
                    raise RuntimeError('Offline login not confirmed' if mode else 'Online login not confirmed')
        except Exception as error:
            self._clear_pending_launch()
            decky.logger.error(f'{error}; attempting one recovery')
            try:
                if running and not await self._stop_steam():
                    raise RuntimeError('Steam still running; not overwriting settings')
                running = False
                for path, content in backup.items():
                    path.write_bytes(content)
                if backup and previous:
                    self._set_offline_only(previous['steamid'], False)
                if backup and chooser_value is not None and not self._set_user_chooser_value('0'):
                    decky.logger.warn('Account chooser may appear during recovery')
                cursors = self._login_cursors(False)
                recovery = await self._start_steam(False, session_env)
                if not recovery.get('success'):
                    raise RuntimeError('Could not restart Steam')
                running = True
                if previous and all(cursors):
                    if not await self._wait_for_login(previous, False, cursors, 35):
                        raise RuntimeError('Previous account login not confirmed')
            except Exception as recovery_error:
                decky.logger.error(f'Recovery failed: {recovery_error}')
                return {'success': False, 'error': f'{error}; {recovery_error}'}
            return {'success': False, 'error': str(error)}
        else:
            if appid:
                self._save_pending_launch(appid, steamid, offline, cursors)
            return {'success': True}
        finally:
            if chooser_value is not None:
                if not running and self._set_user_chooser_value(chooser_value):
                    self._clear_chooser_restore()
                else:
                    self._mark_chooser_restore_ready()
            if running:
                self._schedule_reinject()

    def _read_session_env(self):
        """Read the graphical session environment from a process of the Steam user."""
        env = {}
        wanted = (
            'DISPLAY',
            'WAYLAND_DISPLAY',
            'DBUS_SESSION_BUS_ADDRESS',
            'XDG_RUNTIME_DIR',
            'XAUTHORITY',
        )

        for name in ('gamescope', 'gamescope-wl', 'steam', 'bazzite-steam', 'plasmashell'):
            pids = subprocess.run(
                ['/usr/bin/pgrep', '-u', STEAM_USER, '-x', name],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.split()
            for pid in pids:
                try:
                    with open(f'/proc/{pid}/environ', 'rb') as handle:
                        data = handle.read()
                except OSError:
                    continue
                for item in data.split(b'\0'):
                    if b'=' not in item:
                        continue
                    key, value = item.split(b'=', 1)
                    key = key.decode(errors='ignore')
                    value = value.decode(errors='ignore')
                    if key in wanted and value:
                        env.setdefault(key, value)
                if {'DISPLAY', 'WAYLAND_DISPLAY'} <= env.keys():
                    return env

        for key in wanted:
            value = os.environ.get(key)
            if value and key not in env:
                env[key] = value
        return env

    async def _stop_steam(self) -> bool:
        """Never write Steam configuration until the client has actually exited."""
        processes = ['-u', STEAM_USER, '-x', r'steam|steamwebhelper|steam\.sh|bazzite-steam']
        try:
            subprocess.run(['/usr/bin/sudo', '-u', STEAM_USER, '/usr/bin/steam', '-shutdown'],
                           check=False, timeout=10)
            for attempt in range(10):
                await asyncio.sleep(1)
                status = subprocess.run(['/usr/bin/pgrep', *processes], check=False,
                                        stdout=subprocess.DEVNULL).returncode
                if status == 1:
                    return True
                if status != 0:
                    break
                if attempt == 6:
                    subprocess.run(['/usr/bin/pkill', '-TERM', *processes], check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            decky.logger.error(f'Could not request Steam shutdown: {error}')
        decky.logger.warn('Steam shutdown not confirmed; leaving configuration alone')
        return False

    def _schedule_reinject(self):
        """Restart the Decky loader once so it injects into the new Steam client."""
        try:
            subprocess.Popen(
                ['/usr/bin/systemd-run', '--collect', '--on-active=15',
                 f'--unit=decky-reinject-{int(time.time())}',
                 '/usr/bin/systemctl', 'restart', 'plugin_loader'],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            decky.logger.info("Scheduled Decky loader re-inject")
        except Exception as e:
            decky.logger.warn(f"Failed to schedule Decky re-inject: {e}")

    async def _start_steam(self, offline: bool, session_env: dict):
        """Start only the requested Steam mode; login still needs confirmation."""
        try:
            decky.logger.info(f"Starting Steam, offline: {offline}")

            try:
                uid = pwd.getpwnam(STEAM_USER).pw_uid
            except KeyError:
                uid = 1000

            runtime_dir = session_env.get('XDG_RUNTIME_DIR') or f'/run/user/{uid}'
            env_args = [
                f'HOME={STEAM_HOME}',
                f'USER={STEAM_USER}',
                f'LOGNAME={STEAM_USER}',
                f'XDG_RUNTIME_DIR={runtime_dir}',
            ]
            for var in ('DISPLAY', 'WAYLAND_DISPLAY', 'DBUS_SESSION_BUS_ADDRESS', 'XAUTHORITY'):
                value = session_env.get(var) or os.environ.get(var)
                if value:
                    env_args.append(f'{var}={value}')

            launcher = '/usr/bin/bazzite-steam' if Path('/usr/bin/bazzite-steam').exists() else 'steam'
            cmd = ['/usr/bin/sudo', '-u', STEAM_USER, 'env'] + env_args + [launcher]
            if offline:
                cmd.append('-offline')

            subprocess.Popen(cmd,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             start_new_session=True)
            decky.logger.info("Steam restart initiated")
            return {"success": True}

        except Exception as e:
            decky.logger.error(f"Error restarting Steam: {e}")
            return {"success": False, "error": str(e)}
