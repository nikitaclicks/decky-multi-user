import asyncio
import importlib.util
import json
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch


spec = importlib.util.spec_from_file_location("quick_user_switcher_main", Path(__file__).with_name("main.py"))
plugin_main = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, decky=types.SimpleNamespace(logger=Mock()),
                settings=types.SimpleNamespace(SettingsManager=Mock())), \
        patch.dict("os.environ", DECKY_USER="decky_fixture_only"):
    spec.loader.exec_module(plugin_main)


TARGET = str(76561197960265728 + 42)
PREVIOUS = str(76561197960265728 + 43)
NAME = ' fixture_user'
CONNECTED = '[Logged On, 4, 7] [U:1:42] RecvMsgClientLogOnResponse() : processing complete\n'
SUCCESS = '[ WaitingForLibraryReady ] SetLoginState: Success - OK\n'
ONLINE_UI = '[ None ] Starting login\n' + SUCCESS
OFFLINE_UI = (
    '[2026-12-13 09:58:32] [ None ] Start offline - 1\n'
    '[2026-12-13 09:58:32] [ None ] SetLoginState: WaitingForLibraryReady - OK\n'
    '[2026-12-13 09:58:33] ' + SUCCESS
)
OFFLINE_USER = (
    '[2026-12-13 09:58:32] SteamUI: INFO: Login: OnLoginStateChange  0 1 0 0\n'
    f'[2026-12-13 09:58:32] SteamUI: INFO: Login: OnLoginStateChange {NAME} 4 1 0 0\n'
    f'[2026-12-13 09:58:33] SteamUI: INFO: Login: OnLoginStateChange {NAME} 5 1 0 0\n'
)


class SwitchLogTests(unittest.TestCase):
    def test_online_login_matches_exact_steam_id(self):
        self.assertTrue(plugin_main._has_online_login(CONNECTED, TARGET))
        self.assertFalse(plugin_main._has_online_login(CONNECTED, PREVIOUS))
        self.assertFalse(plugin_main._has_online_login(CONNECTED, 'invalid'))
        self.assertFalse(plugin_main._has_online_login('-steamid=0', TARGET))

    def test_online_login_rejects_other_states(self):
        for line in ('[Logged Off, 4, 0] [U:1:42] ConnectionDisconnected()\n',
                     '[Connecting, 4, 7] [U:1:42] Connect()\n',
                     '[Logged On, 4, 7] [U:1:42] LogOff()\n', CONNECTED.replace(':42]', ':43]')):
            with self.subTest(line=line):
                self.assertFalse(plugin_main._has_online_login(line, TARGET))
                self.assertFalse(plugin_main._has_online_login(CONNECTED + line, TARGET))

    def test_offline_login_uses_current_start_and_target_user(self):
        self.assertTrue(plugin_main._has_offline_login(OFFLINE_UI, OFFLINE_USER, NAME))
        for other in ('previous', NAME.strip(), '', ' '):
            self.assertFalse(plugin_main._has_offline_login(OFFLINE_UI, OFFLINE_USER, other))

    def test_offline_login_rejects_online_mode_or_missing_success(self):
        for ui in (ONLINE_UI, OFFLINE_UI.replace(SUCCESS, ''), OFFLINE_UI.replace('- 1', '- 0'),
                   OFFLINE_UI + ONLINE_UI, OFFLINE_UI + '[ None ] Start offline - 1\n',
                   OFFLINE_UI + 'SetLoginState: WaitingForCredentials\n'):
            self.assertFalse(plugin_main._has_offline_login(ui, OFFLINE_USER, NAME))

    def test_offline_login_requires_completed_identity_in_current_cycle(self):
        attempt = f'Login: Signing in {NAME} using cached credentials\n'
        for web in (attempt, OFFLINE_USER + attempt, OFFLINE_USER.replace('5 1', '4 1'),
                    OFFLINE_USER + 'Login: OnLoginStateChange other 5 1 0 0\n',
                    OFFLINE_USER.replace('09:58:33', '09:58:31')):
            self.assertFalse(plugin_main._has_offline_login(OFFLINE_UI, web, NAME))
        self.assertTrue(plugin_main._has_offline_login(OFFLINE_UI, attempt + OFFLINE_USER, NAME))

    def test_truncation_and_incomplete_writes_are_not_login_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'connection_log.txt'
            log.write_text('old\n')
            cursor = plugin_main._log_cursor(log)
            log.write_text('old\n' + CONNECTED.rstrip())
            self.assertEqual(plugin_main._read_log_since(log, cursor), '')
            log.write_text('new\n' + CONNECTED)
            self.assertEqual(plugin_main._read_log_since(log, cursor), '')
            log.write_text('')
            self.assertEqual(plugin_main._read_log_since(log, cursor), '')

    def test_stale_logs_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "connection_log.txt"
            log.write_text("old log\n", encoding="utf-8")
            cursor = plugin_main._log_cursor(log)
            with log.open("a", encoding="utf-8") as f:
                f.write("new log\n")
            self.assertEqual(plugin_main._read_log_since(log, cursor), "new log\n")

    def test_log_rotation_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "connection_log.txt"
            old = Path(tmp) / "connection_log.old"
            log.write_text("old log\n", encoding="utf-8")
            cursor = plugin_main._log_cursor(log)
            log.rename(old)
            log.write_text("new log\n", encoding="utf-8")
            self.assertEqual(plugin_main._read_log_since(log, cursor), "")

    def test_second_switch_is_rejected_while_first_is_running(self):
        async def scenario():
            plugin = plugin_main.Plugin()
            started = asyncio.Event()
            finish = asyncio.Event()

            async def fake_switch(*args):
                started.set()
                await finish.wait()
                return {"success": True}

            plugin._switch_user_locked = fake_switch
            first = asyncio.create_task(plugin.switch_user("1", "first"))
            await started.wait()
            second = await plugin.switch_user("2", "second")
            finish.set()
            first_result = await first
            return first_result, second

        first_result, second_result = asyncio.run(scenario())
        self.assertTrue(first_result["success"])
        self.assertFalse(second_result["success"])
        self.assertIn("already in progress", second_result["error"])


class SwitchFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plugin = plugin_main.Plugin()
        self.plugin.SWITCH_LOCK = asyncio.Lock()
        self.process = self.enterContext(patch.object(plugin_main, 'subprocess'))
        self.process.Popen.side_effect = AssertionError('unexpected external process')
        self.process.run.side_effect = AssertionError('unexpected external command')
        self.plugin._read_session_env = Mock(return_value={})
        self.plugin._schedule_reinject = Mock()
        self.plugin._stop_steam = AsyncMock(return_value=True)
        self.plugin._start_steam = AsyncMock(side_effect=self.start)
        for attr in ('LOGINUSERS_VDF', 'REGISTRY_VDF', 'CONFIG_VDF', 'CONNECTION_LOG',
                     'LOGIN_LOG', 'WEBHELPER_LOG', 'PENDING_LAUNCH_FILE', 'CHOOSER_RESTORE_FILE'):
            setattr(self.plugin, attr, self.root / attr)
        self.original_users = (
            '"users"\n{\n'
            f'"{PREVIOUS}"\n{{\n"AccountName" "previous"\n"MostRecent" "1"\n"AllowAutoLogin" "1"\n}}\n'
            f'"{TARGET}"\n{{\n"AccountName" "{NAME}"\n"MostRecent" "0"\n"AllowAutoLogin" "1"\n}}\n'
            '}\n'
        )
        self.registry = '"AutoLoginUser" "previous"\n"RememberPassword" "0"\n'
        self.plugin.LOGINUSERS_VDF.write_text(self.original_users)
        self.plugin.REGISTRY_VDF.write_text(self.registry)
        self.plugin.CONFIG_VDF.write_text('"AlwaysShowUserChooser" "1"\n')
        self.plugin.CONNECTION_LOG.write_text(CONNECTED)
        self.plugin.LOGIN_LOG.write_text(ONLINE_UI + OFFLINE_UI)
        self.plugin.WEBHELPER_LOG.write_text(OFFLINE_USER)
        self.starts = []

    @staticmethod
    def append(path, event):
        with path.open('a', encoding='utf-8') as log:
            log.write(event)

    async def start(self, offline, session_env):
        plugin = self.plugin
        self.starts.append(offline)
        self.assertTrue(plugin.SWITCH_LOCK.locked())
        self.assertEqual(plugin._get_user_chooser_value(), '0')
        self.assertEqual(await plugin.get_user_chooser_restore(), 'pending')
        self.assertFalse(await plugin.clear_user_chooser_restore())
        self.assertFalse(plugin.PENDING_LAUNCH_FILE.exists())
        user = await plugin.get_current_user()
        if offline:
            self.assertEqual(user['steamid'], TARGET)
            self.append(plugin.LOGIN_LOG, OFFLINE_UI)
            self.append(plugin.WEBHELPER_LOG, OFFLINE_USER)
        else:
            connection = CONNECTED if user['steamid'] == TARGET else CONNECTED.replace(':42]', ':43]')
            self.append(plugin.CONNECTION_LOG, connection)
            self.append(plugin.LOGIN_LOG, ONLINE_UI)
        return {'success': True}

    async def switch(self, offline=True):
        return await asyncio.wait_for(self.plugin.switch_user(TARGET, NAME, '123', offline), 2)

    async def check_chooser(self, value):
        self.assertFalse(self.plugin.SWITCH_LOCK.locked())
        self.assertEqual(await self.plugin.get_user_chooser_restore(), value)
        self.assertTrue(await self.plugin.clear_user_chooser_restore())
        self.assertIsNone(await self.plugin.get_user_chooser_restore())

    async def test_two_phases_and_single_launch_after_confirmation(self):
        plugin = self.plugin
        plugin.PENDING_LAUNCH_FILE.write_text('{"appid":"999"}')
        result = await self.switch()
        self.assertTrue(result['success'], result)
        self.assertEqual(self.starts, [False, True])
        self.assertEqual(plugin._stop_steam.await_count, 2)
        self.assertIn(f'"AutoLoginUser" "{NAME}"', plugin.REGISTRY_VDF.read_text())
        self.assertIn('"RememberPassword" "0"', plugin.REGISTRY_VDF.read_text())
        self.assertEqual(plugin.LOGINUSERS_VDF.read_text().count('"AllowAutoLogin" "1"'), 2)
        self.assertIn('"WantsOfflineMode"', plugin.LOGINUSERS_VDF.read_text())
        self.assertTrue(plugin.PENDING_LAUNCH_FILE.exists())
        plugin._schedule_reinject.assert_called_once()
        self.process.run.assert_not_called()
        self.process.run.side_effect = None
        await asyncio.gather(plugin.trigger_pending_launch(), plugin.trigger_pending_launch())
        self.process.run.assert_called_once()
        self.assertEqual(self.process.run.call_args.args[0][-1], 'steam://rungameid/123')
        self.assertFalse(plugin.PENDING_LAUNCH_FILE.exists())
        await self.check_chooser('1')

    async def test_online_only_preserves_disabled_chooser(self):
        self.plugin.CONFIG_VDF.write_text('"AlwaysShowUserChooser" "0"\n')
        result = await self.switch(offline=False)
        self.assertTrue(result['success'], result)
        self.assertEqual(self.starts, [False])
        self.assertFalse(json.loads(self.plugin.PENDING_LAUNCH_FILE.read_text())['offline'])
        await self.check_chooser('0')

    async def test_transient_connection_error_recovers_without_rollback(self):
        plugin = self.plugin
        cursors = plugin._login_cursors(False)
        self.append(plugin.CONNECTION_LOG, '[Logged Off, 4, 0] [U:1:42] Service Unavailable\n')
        self.append(plugin.LOGIN_LOG, '[ None ] Starting login\nSetLoginState: WaitingForCredentials\n')
        target = next(u for u in await plugin.get_users() if u['steamid'] == TARGET)
        self.assertFalse(plugin._login_confirmed(target, False, cursors))
        self.append(plugin.CONNECTION_LOG, CONNECTED)
        self.assertFalse(plugin._login_confirmed(target, False, cursors))
        self.append(plugin.LOGIN_LOG, SUCCESS)
        self.assertTrue(await plugin._wait_for_login(target, False, cursors, 1))
        plugin._stop_steam.assert_not_awaited()

    async def test_disconnected_rpc_keeps_lock_through_both_logins(self):
        plugin = self.plugin
        waiting = [asyncio.Event(), asyncio.Event()]
        resume = [asyncio.Event(), asyncio.Event()]
        original_wait = plugin._wait_for_login

        async def wait(user, offline, cursors, timeout):
            waiting[offline].set()
            await resume[offline].wait()
            return await original_wait(user, offline, cursors, timeout)

        plugin._wait_for_login = wait
        rpc = asyncio.create_task(plugin.switch_user(TARGET, NAME, '123', True))
        await asyncio.wait_for(waiting[0].wait(), 1)
        rpc.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await rpc
        for phase in (0, 1):
            await asyncio.wait_for(waiting[phase].wait(), 1)
            self.assertFalse(plugin.PENDING_LAUNCH_FILE.exists())
            self.assertFalse((await plugin.switch_user(PREVIOUS, 'previous'))['success'])
            self.assertEqual(await plugin.get_user_chooser_restore(), 'pending')
            resume[phase].set()
        result = await asyncio.wait_for(plugin._switch_task, 1)
        self.assertTrue(result['success'], result)
        self.assertEqual(self.starts, [False, True])
        await self.check_chooser('1')

    async def test_reject_stale_target_before_stopping(self):
        result = await self.plugin.switch_user(TARGET, NAME.strip())
        self.assertFalse(result['success'])
        self.plugin._stop_steam.assert_not_awaited()
        self.assertFalse(self.plugin.CHOOSER_RESTORE_FILE.exists())

    async def test_missing_log_does_not_stop_steam(self):
        self.plugin.WEBHELPER_LOG.unlink()
        self.assertFalse((await self.switch())['success'])
        self.plugin._stop_steam.assert_not_awaited()
        self.assertEqual(self.plugin._get_user_chooser_value(), '1')

    async def test_launcher_uses_requested_mode_without_early_reinjection(self):
        self.process.Popen.side_effect = None
        for offline in (False, True):
            result = await plugin_main.Plugin._start_steam(self.plugin, offline, {})
            self.assertTrue(result['success'], result)
            argv = self.process.Popen.call_args.args[0]
            self.assertEqual('-offline' in argv, offline)
            self.assertFalse(self.plugin.PENDING_LAUNCH_FILE.exists())
            self.plugin._schedule_reinject.assert_not_called()
        self.process.Popen.side_effect = OSError('launcher unavailable')
        result = await plugin_main.Plugin._start_steam(self.plugin, False, {})
        self.assertFalse(result['success'])

    async def test_stop_requires_confirmed_exit(self):
        with patch.object(plugin_main.asyncio, 'sleep', new=AsyncMock()):
            for code in (0, 1, 2):
                with self.subTest(code=code):
                    self.process.run.side_effect = None
                    self.process.run.return_value.returncode = code
                    stopped = await plugin_main.Plugin._stop_steam(self.plugin)
                    self.assertEqual(stopped, code == 1)
                    self.assertEqual(self.process.run.call_args.args[0][0], '/usr/bin/pgrep')

    async def test_unconfirmed_stop_does_not_write_vdf(self):
        self.plugin._stop_steam.return_value = False
        self.assertFalse((await self.switch())['success'])
        self.plugin._start_steam.assert_not_awaited()
        self.assertEqual(self.plugin._get_user_chooser_value(), '1')
        self.assertEqual(self.plugin.LOGINUSERS_VDF.read_text(), self.original_users)
        self.assertEqual(self.plugin.REGISTRY_VDF.read_text(), self.registry)

    async def test_failure_paths_restore_snapshot_and_cancel_game(self):
        plugin = self.plugin
        for value in ('0', '1'):
            for phase in ('online', 'offline', 'start_online', 'start_offline'):
                with self.subTest(chooser=value, phase=phase):
                    self.starts.clear()
                    plugin.CONFIG_VDF.write_text(f'"AlwaysShowUserChooser" "{value}"\n')
                    plugin.PENDING_LAUNCH_FILE.write_text('{"appid":"999"}')
                    real_wait = plugin._wait_for_login

                    async def wait(user, mode, cursors, timeout):
                        if user['steamid'] == PREVIOUS:
                            self.assertFalse((await plugin.switch_user(TARGET, NAME))['success'])
                            self.assertEqual(await plugin.get_user_chooser_restore(), 'pending')
                        elif phase == ('offline' if mode else 'online'):
                            return False
                        return await real_wait(user, mode, cursors, timeout)

                    async def launch(mode, env):
                        if phase == ('start_offline' if mode else 'start_online') and not self.starts.count(mode):
                            self.starts.append(mode)
                            return {'success': False, 'error': 'launch failed'}
                        return await self.start(mode, env)

                    with patch.object(plugin, '_wait_for_login', side_effect=wait), \
                            patch.object(plugin, '_start_steam', side_effect=launch):
                        result = await self.switch()
                    self.assertFalse(result['success'])
                    expected = 'launch failed' if phase.startswith('start_') else f'{phase.title()} login not confirmed'
                    self.assertEqual(result['error'], expected)
                    self.assertEqual(self.starts, [False, True, False] if phase.endswith('offline') else [False, False])
                    self.assertEqual(plugin.LOGINUSERS_VDF.read_text(), self.original_users)
                    self.assertEqual(plugin.REGISTRY_VDF.read_text(), self.registry)
                    self.assertFalse(plugin.PENDING_LAUNCH_FILE.exists())
                    await self.check_chooser(value)
        self.process.run.assert_not_called()

    async def test_rollback_uses_saved_values_from_after_shutdown(self):
        plugin = self.plugin
        shutdown_users = self.original_users.replace('"previous"', '"previous"\n"Timestamp" "42"')
        shutdown_registry = self.registry + '"SteamPID" "0"\n'
        shutdown_config = b'"Unrelated" "1"\r\n"AlwaysShowUserChooser" "0"\r\n'

        async def stop():
            if plugin._stop_steam.await_count == 1:
                plugin.LOGINUSERS_VDF.write_text(shutdown_users)
                plugin.REGISTRY_VDF.write_text(shutdown_registry)
                plugin.CONFIG_VDF.write_bytes(shutdown_config)
            return True

        plugin._stop_steam.side_effect = stop
        plugin._wait_for_login = AsyncMock(side_effect=[False, True])
        result = await self.switch(offline=False)
        self.assertEqual(result['error'], 'Online login not confirmed')
        self.assertEqual(plugin.REGISTRY_VDF.read_text(), shutdown_registry)
        self.assertEqual(plugin.LOGINUSERS_VDF.read_text(), shutdown_users)
        self.assertEqual(plugin.CONFIG_VDF.read_bytes(), shutdown_config)
        self.assertEqual(self.starts, [False, False])
        await self.check_chooser('0')

    async def test_chooser_stays_off_even_if_steam_rewrites_it_between_phases(self):
        plugin = self.plugin
        config = b'"AlwaysShowUserChooser" "1"\r\n"OtherSetting" "1"\r\n'

        async def stop():
            plugin.CONFIG_VDF.write_bytes(config)
            return True

        plugin._stop_steam.side_effect = stop
        result = await self.switch()
        self.assertTrue(result['success'], result)
        self.assertEqual(plugin.CONFIG_VDF.read_bytes(), config.replace(b'"1"', b'"0"', 1))
        await self.check_chooser('1')

    async def test_chooser_rechecked_before_recovery(self):
        plugin = self.plugin

        async def stop():
            plugin.CONFIG_VDF.write_text('"AlwaysShowUserChooser" "1"\n')
            return True

        plugin._stop_steam.side_effect = stop
        plugin._wait_for_login = AsyncMock(side_effect=[True, False, True])
        result = await self.switch()
        self.assertEqual(result['error'], 'Offline login not confirmed')
        self.assertEqual(self.starts, [False, True, False])
        self.assertFalse(plugin.PENDING_LAUNCH_FILE.exists())
        await self.check_chooser('1')

    async def test_failed_recovery_does_not_restart_repeatedly(self):
        self.plugin._start_steam.side_effect = [{'success': False}, {'success': False}]
        result = await self.switch()
        self.assertFalse(result['success'])
        self.assertIn('Could not restart Steam', result['error'])
        self.assertEqual(self.plugin._start_steam.await_count, 2)
        self.assertEqual(self.plugin._get_user_chooser_value(), '1')
        self.assertFalse(self.plugin.CHOOSER_RESTORE_FILE.exists())
        self.assertFalse(self.plugin.PENDING_LAUNCH_FILE.exists())
        self.plugin._schedule_reinject.assert_not_called()

    async def test_pending_launch_discarded_if_identity_changes(self):
        self.assertTrue((await self.switch())['success'])
        self.append(self.plugin.WEBHELPER_LOG, 'Login: OnLoginStateChange previous 5 1 0 0\n')
        await self.plugin.trigger_pending_launch()
        self.process.run.assert_not_called()
        self.assertFalse(self.plugin.PENDING_LAUNCH_FILE.exists())

    async def test_expired_launch_not_replayed(self):
        self.assertTrue((await self.switch(offline=False))['success'])
        with patch.object(plugin_main.time, 'time', return_value=time.time() + 120):
            await self.plugin.trigger_pending_launch()
        self.process.run.assert_not_called()
        self.assertFalse(self.plugin.PENDING_LAUNCH_FILE.exists())


if __name__ == "__main__":
    unittest.main()
