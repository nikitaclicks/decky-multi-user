import asyncio
import json
import os
import pwd
import re
import shutil
import subprocess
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


class Plugin:
    # Paths are determined dynamically based on the Steam user
    STEAM_CONFIG_PATH = STEAM_HOME / ".local/share/Steam/config"
    LOGINUSERS_VDF = STEAM_CONFIG_PATH / "loginusers.vdf"
    USERDATA_PATH = STEAM_HOME / ".local/share/Steam/userdata"
    # Registry file contains AutoLoginUser - key for account switching!
    REGISTRY_VDF = STEAM_HOME / ".steam/registry.vdf"
    # File to store pending game launch after account switch
    PENDING_LAUNCH_FILE = Path("/tmp/decky_multiuser_pending_launch.json")
    
    # Asyncio-compatible long-running code, executed in a task when the plugin is loaded
    async def _main(self):
        decky.logger.info("Quick User Switcher loaded")
        asyncio.create_task(self._check_pending_launch())

    # Settings management
    async def get_setting(self, key: str, default):
        """Get a setting value"""
        return settings.getSetting(key, default)
    
    async def set_setting(self, key: str, value):
        """Set a setting value"""
        settings.setSetting(key, value)
        settings.commit()
        return True

    async def _check_pending_launch(self):
        """Check if there's a pending game launch after account switch"""
        try:
            if not self.PENDING_LAUNCH_FILE.exists():
                return
            
            with open(self.PENDING_LAUNCH_FILE, 'r') as f:
                data = json.load(f)
            
            self.PENDING_LAUNCH_FILE.unlink()
            
            appid = data.get('appid')
            if not appid:
                return
            
            delay = data.get('delay', 3)
            await asyncio.sleep(delay)
            
            result = subprocess.run(
                ['sudo', '-u', STEAM_USER, 'steam', f'steam://rungameid/{appid}'],
                capture_output=True,
                text=True,
                timeout=10
            )
            decky.logger.info(f"Game {appid} launch triggered")
            
        except Exception as e:
            decky.logger.error(f"Error checking pending launch: {e}")
            if self.PENDING_LAUNCH_FILE.exists():
                self.PENDING_LAUNCH_FILE.unlink()

    def _save_pending_launch(self, appid: str, delay: int = 0):
        """Save appid for launch after Steam restart."""
        try:
            data = {'appid': appid, 'delay': delay, 'timestamp': time.time()}
            with open(self.PENDING_LAUNCH_FILE, 'w') as f:
                json.dump(data, f)
            decky.logger.info(f"Saved pending launch: {appid}")
        except Exception as e:
            decky.logger.error(f"Error saving pending launch: {e}")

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
        """Called by frontend when it loads - checks for pending game launch"""
        asyncio.create_task(self._check_pending_launch())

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
        if not self.LOGINUSERS_VDF.exists():
            return
        with open(self.LOGINUSERS_VDF, 'r', encoding='utf-8') as f:
            content = f.read()

        def apply(match):
            return _set_offline_fields(match.group(0), offline)

        content = re.sub(
            rf'"{steamid}"\s*\{{[^}}]+\}}',
            apply,
            content,
            flags=re.DOTALL,
        )
        with open(self.LOGINUSERS_VDF, 'w', encoding='utf-8') as f:
            f.write(content)
        try:
            shutil.chown(self.LOGINUSERS_VDF, user=STEAM_USER, group=STEAM_USER)
        except Exception as e:
            decky.logger.warn(f"Failed to chown loginusers.vdf: {e}")

    async def _wait_for_login(self, steamid: str, timeout: int) -> bool:
        """Wait until Steam's webhelper reports the target account as logged in."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            result = subprocess.run(
                ['/usr/bin/pgrep', '-a', '-x', 'steamwebhelper'],
                capture_output=True,
                text=True,
                check=False,
            ).stdout
            if f'--steamid={steamid}' in result:
                decky.logger.info(f"Steam logged in as {steamid}")
                return True
            await asyncio.sleep(2)
        decky.logger.warn(f"Steam did not log in as {steamid} within {timeout}s")
        return False

    def _clear_all_offline(self):
        """Make sure the restored account starts online."""
        if not self.LOGINUSERS_VDF.exists():
            return
        with open(self.LOGINUSERS_VDF, 'r', encoding='utf-8') as f:
            content = f.read()
        content = re.sub(
            r'("WantsOfflineMode"\s+)"[^"]*"', r'\1"0"', content, flags=re.IGNORECASE
        )
        content = re.sub(
            r'("SkipOfflineModeWarning"\s+)"[^"]*"', r'\1"0"', content, flags=re.IGNORECASE
        )
        with open(self.LOGINUSERS_VDF, 'w', encoding='utf-8') as f:
            f.write(content)
        try:
            shutil.chown(self.LOGINUSERS_VDF, user=STEAM_USER, group=STEAM_USER)
        except Exception as e:
            decky.logger.warn(f"Failed to chown loginusers.vdf: {e}")

    def _restore_backup(self, backup_dir):
        """Restore loginusers.vdf and registry.vdf from a backup directory."""
        pairs = (
            ('loginusers.vdf', self.LOGINUSERS_VDF),
            ('registry.vdf', self.REGISTRY_VDF),
        )
        for name, target in pairs:
            source = Path(backup_dir) / name
            if source.exists():
                shutil.copy2(source, target)
                try:
                    shutil.chown(target, user=STEAM_USER, group=STEAM_USER)
                except Exception as e:
                    decky.logger.warn(f"Failed to chown {target}: {e}")
        self._clear_all_offline()

    async def _finish_offline_switch(self, steamid: str, username: str, appid: str, session_env: dict, backup_dir: str):
        """Phase 2: confirm online login, restart offline, roll back on failure."""
        try:
            if not await self._wait_for_login(steamid, 35):
                decky.logger.error("Online login failed; restoring the previous account")
                await self._stop_steam()
                self._restore_backup(backup_dir)
                self._set_offline_only(steamid, False)
                await self._start_steam(None, False, session_env, reinject=True)
                return

            decky.logger.info("Online login confirmed; restarting Steam offline")
            await self._stop_steam()
            self._set_offline_only(steamid, True)
            await self._start_steam(appid, True, session_env, reinject=False)

            if not await self._wait_for_login(steamid, 25):
                decky.logger.error("Offline login failed; rolling back online")
                await self._stop_steam()
                self._restore_backup(backup_dir)
                self._set_offline_only(steamid, False)
                await self._start_steam(None, False, session_env, reinject=True)
                return

            decky.logger.info("Offline switch complete")
            self._schedule_reinject()
        except Exception as e:
            decky.logger.error(f"Error finishing offline switch: {e}")
            try:
                await self._stop_steam()
                self._restore_backup(backup_dir)
                self._set_offline_only(steamid, False)
                await self._start_steam(None, False, session_env, reinject=True)
            except Exception as inner:
                decky.logger.error(f"Rollback failed: {inner}")

    async def switch_user(self, steamid: str, username: str, appid: str = None, offline: bool = True):
        """Switch to a different Steam user by modifying registry.vdf and loginusers.vdf"""
        try:
            steamid = str(steamid).strip()
            offline_requested = bool(offline)
            decky.logger.info(
                f"Switching to user: {username} (steamid: {steamid}, offline: {offline_requested})"
            )

            # Phase 1 always starts online so Steam can use its cached login.
            offline = False

            # Stop Steam first: a graceful shutdown rewrites loginusers.vdf.
            session_env = self._read_session_env()
            backup_dir = Path('/tmp') / f'decky-multiuser-backup-{int(time.time())}'
            backup_dir.mkdir(parents=True, exist_ok=True)
            for name, source in (('loginusers.vdf', self.LOGINUSERS_VDF), ('registry.vdf', self.REGISTRY_VDF)):
                if source.exists():
                    shutil.copy2(source, backup_dir / name)
            await self._stop_steam()

            if self.REGISTRY_VDF.exists():
                decky.logger.info(f"Modifying registry.vdf at {self.REGISTRY_VDF}")
                with open(self.REGISTRY_VDF, 'r', encoding='utf-8') as f:
                    registry_content = f.read()
                
                # Set AutoLoginUser to target username
                original_registry = registry_content
                registry_content = re.sub(
                    r'("AutoLoginUser"\s+")[^"]*"',
                    rf'\1{username}"',
                    registry_content,
                    flags=re.IGNORECASE
                )
                
                registry_content = re.sub(
                    r'("RememberPassword"\s+")[^"]*"',
                    r'\g<1>1"',
                    registry_content,
                    flags=re.IGNORECASE
                )
                
                if registry_content != original_registry:
                    with open(self.REGISTRY_VDF, 'w', encoding='utf-8') as f:
                        f.write(registry_content)
                    try:
                        shutil.chown(self.REGISTRY_VDF, user=STEAM_USER, group=STEAM_USER)
                    except Exception as e:
                        decky.logger.warn(f"Failed to chown registry.vdf: {e}")
                else:
                    decky.logger.warn("No changes made to registry.vdf - pattern not found")
            else:
                decky.logger.warn(f"registry.vdf not found at {self.REGISTRY_VDF}")
            

            if self.LOGINUSERS_VDF.exists():
                decky.logger.info(f"Modifying loginusers.vdf at {self.LOGINUSERS_VDF}")
                with open(self.LOGINUSERS_VDF, 'r', encoding='utf-8') as f:
                    content = f.read()
                
                # Stable mode starts online: clear offline flags for every account.
                content = re.sub(
                    r'("WantsOfflineMode"\s+)"[^"]*"',
                    r'\1"0"',
                    content,
                    flags=re.IGNORECASE
                )
                content = re.sub(
                    r'("SkipOfflineModeWarning"\s+)"[^"]*"',
                    r'\1"0"',
                    content,
                    flags=re.IGNORECASE
                )

                # Reset all mostrecent and AllowAutoLogin to "0"
                content = re.sub(
                    r'("mostrecent"\s+)"1"',
                    r'\1"0"',
                    content,
                    flags=re.IGNORECASE
                )
                content = re.sub(
                    r'("AllowAutoLogin"\s+)"1"',
                    r'\1"0"',
                    content,
                    flags=re.IGNORECASE
                )
                content = re.sub(
                    r'("AutoLogin"\s+)"1"',
                    r'\1"0"',
                    content,
                    flags=re.IGNORECASE
                )
                content = re.sub(
                    r'("MostRecent"\s+)"1"',
                    r'\1"0"',
                    content,
                    flags=re.IGNORECASE
                )

                def set_user_flags(match):
                    block = match.group(0)
                    block = re.sub(r'("mostrecent"\s+)"0"', r'\1"1"', block, flags=re.IGNORECASE)
                    block = re.sub(r'("AllowAutoLogin"\s+)"0"', r'\1"1"', block, flags=re.IGNORECASE)
                    block = re.sub(r'("AutoLogin"\s+)"0"', r'\1"1"', block, flags=re.IGNORECASE)
                    block = re.sub(r'("MostRecent"\s+)"0"', r'\1"1"', block, flags=re.IGNORECASE)

                    missing_flags = {}
                    for key in ("AllowAutoLogin", "MostRecent"):
                        if not re.search(rf'"{key}"', block, re.IGNORECASE):
                            missing_flags[key] = "1"
                    if missing_flags:
                        block = _insert_vdf_fields(block, missing_flags)

                    block = _set_offline_fields(block, offline)
                    return block
                
                content = re.sub(
                    rf'"{steamid}"\s*\{{[^}}]+\}}',
                    set_user_flags,
                    content,
                    flags=re.DOTALL
                )
                
                ts_now = int(time.time())
                content = re.sub(
                    rf'("{steamid}"\s*\{{[^}}]*"Timestamp"\s+)"\d+"',
                    rf'\g<1>"{ts_now}"',
                    content,
                    flags=re.DOTALL | re.IGNORECASE
                )
                
                with open(self.LOGINUSERS_VDF, 'w', encoding='utf-8') as f:
                    f.write(content)
                try:
                    shutil.chown(self.LOGINUSERS_VDF, user=STEAM_USER, group=STEAM_USER)
                except Exception as e:
                    decky.logger.warn(f"Failed to chown loginusers.vdf: {e}")
            
            if offline_requested:
                await self._start_steam(appid, False, session_env, reinject=False)
                asyncio.create_task(
                    self._finish_offline_switch(
                        steamid, username, appid, session_env, str(backup_dir)
                    )
                )
                return {"success": True, "pending_offline": True}

            return await self._start_steam(appid, False, session_env, reinject=True)

        except Exception as e:
            decky.logger.error(f"Error switching user: {e}")
            decky.logger.exception("Full stack trace:")
            return {"success": False, "error": str(e)}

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

    async def _stop_steam(self):
        """Stop every Steam process/wrapper so only one clean instance can start."""
        subprocess.run(['/usr/bin/steam', '-shutdown'], check=False)
        await asyncio.sleep(2)

        patterns = [
            '/usr/bin/bazzite-steam',
            f'{STEAM_HOME}/.local/share/Steam/steam.sh',
            f'{STEAM_HOME}/.local/share/Steam/steamrt64/steam',
            f'{STEAM_HOME}/.local/share/Steam/steamrt64/steamwebhelper',
            'pressure-vessel',
        ]

        for sig in ('TERM', 'KILL'):
            for pattern in patterns:
                subprocess.run(
                    ['/usr/bin/pkill', f'-{sig}', '-u', STEAM_USER, '-f', pattern],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            await asyncio.sleep(1)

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

    async def _start_steam(self, appid: str = None, offline: bool = False, session_env: dict = None, reinject: bool = True):
        """Start Steam after the user files have been written. Optionally launch a game."""
        try:
            decky.logger.info(f"Starting Steam. AppID to launch: {appid}, offline: {offline}")

            if session_env is None:
                session_env = self._read_session_env()

            if appid:
                self._save_pending_launch(appid)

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

            decky.logger.info(f"Starting Steam with: {' '.join(cmd)}")
            subprocess.Popen(cmd,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL,
                           start_new_session=True)

            if reinject:
                self._schedule_reinject()

            decky.logger.info("Steam restart initiated")
            return {"success": True}

        except Exception as e:
            decky.logger.error(f"Error restarting Steam: {e}")
            return {"success": False, "error": str(e)}
