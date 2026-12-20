import asyncio
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location('switcher', Path(__file__).with_name('main.py'))
module = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, decky=types.SimpleNamespace(logger=Mock()),
                settings=types.SimpleNamespace(SettingsManager=Mock())), \
        patch.dict('os.environ', DECKY_USER='fixture_only'):
    spec.loader.exec_module(module)

SOURCE = '76561197960265771'
TARGET = '76561197960265770'


class SwitchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.p = module.Plugin()
        self.path = self.p.LOGINUSERS_VDF = Path(root.name) / 'loginusers.vdf'
        self.data = f'"users" {{ "{SOURCE}" {{ "AccountName" "one" "MostRecent" "1" }} "{TARGET}" {{ "AccountName" " two" }} }}'
        self.path.write_text(self.data)
        self.settings = self.enterContext(patch.object(module.settings, 'getSetting', return_value=True))
        self.proc = self.enterContext(patch.object(asyncio, 'create_subprocess_exec', side_effect=AssertionError))
        self.enterContext(patch.object(self.p, '_running_games', return_value=[]))

    def tearDown(self):
        self.assertEqual(self.path.read_text(), self.data)
        self.proc.assert_not_called()

    async def begin(self, appid='42', offline=True):
        result = await self.p.prepare_switch(SOURCE, TARGET, appid, offline)
        self.assertEqual(result['name'], ' two')
        self.assertNotIn('name', result['request'])
        return result['request']['id']

    async def test_panel_login_also_requests_offline(self):
        rid = await self.begin('')
        self.assertEqual(await self.p.advance_switch(rid, 'login', TARGET, False), 'offline')
        self.assertIsNone(await self.p.advance_switch(rid, 'offline', TARGET, False))
        self.assertEqual(await self.p.advance_switch(rid, 'offline', TARGET, True), 'finish')
        self.assertIsNone(await self.p.pending_switch())

    async def test_already_offline(self):
        rid = await self.begin()
        self.assertEqual(await self.p.advance_switch(rid, 'login', TARGET, True), 'finish')
        self.assertIsNone(await self.p.pending_switch())

    async def test_explicit_online_only(self):
        self.assertIn('error', await self.p.prepare_switch(SOURCE, TARGET, '42', False))
        self.settings.return_value = False
        rid = await self.begin(offline=False)
        self.assertIsNone(await self.p.advance_switch(rid, 'login', TARGET, True))
        self.assertEqual(await self.p.advance_switch(rid, 'login', TARGET, False), 'finish')

    async def test_late_login_and_expiry_never_restore_an_account(self):
        with patch.object(module, 'time') as clock:
            clock.monotonic.return_value = 0
            rid = await self.begin()
            clock.monotonic.return_value = 80
            self.assertEqual(await self.p.advance_switch(rid, 'login', TARGET, False), 'offline')
            clock.monotonic.return_value = 141
            self.assertIsNone(await self.p.advance_switch(rid, 'offline', TARGET, True))
            self.assertIsNone(await self.p.pending_switch())
            rid = await self.begin()
            clock.monotonic.return_value = 262
            self.assertIsNone(await self.p.advance_switch(rid, 'login', TARGET, False))

    async def test_two_frontends_cannot_replay_either_step(self):
        rid = await self.begin()
        self.assertIn('error', await self.p.prepare_switch(SOURCE, TARGET, '', True))
        for phase, offline, action in [('login', False, 'offline'), ('offline', True, 'finish')]:
            results = await asyncio.gather(*(self.p.advance_switch(rid, phase, TARGET, offline) for _ in range(2)))
            self.assertCountEqual(results, [action, None])

    async def test_wrong_account_and_cancel(self):
        rid = await self.begin()
        self.assertIsNone(await self.p.advance_switch(rid, 'login', SOURCE, False))
        self.assertIsNone(await self.p.pending_switch())
        new = await self.begin()
        self.assertFalse(await self.p.cancel_switch(rid))
        self.assertTrue(await self.p.cancel_switch(new))
        self.assertIsNone(await self.p.advance_switch(new, 'login', TARGET, False))

    async def test_backend_reload_discards_request(self):
        await self.begin()
        await self.p._unload()
        self.assertIsNone(await self.p.pending_switch())

    async def test_running_game_or_runtime_blocks_prepare(self):
        for process in ('wineserver', 'explorer.exe', 'game'):
            with patch.object(self.p, '_running_games', return_value=[process]):
                result = await self.p.prepare_switch(SOURCE, TARGET, '42', True)
            self.assertIn('error', result)
            self.assertIsNone(await self.p.pending_switch())

    def test_scanner_detects_wine_and_steam_library_but_not_idle_steam(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        proc = Path(root.name)
        for pid, comm, cmd in [
            ('101', 'wineserver', ''),
            ('102', 'explorer.exe', ''),
            ('103', 'mygame', '/mnt/SteamLibrary/steamapps/common/My Game/game\0'),
            ('104', 'steam', '/var/home/deck/.local/share/Steam/steamrt64/steam\0-gamepadui\0'),
            ('105', 'steamwebhelper', '/var/home/deck/.local/share/Steam/steamwebhelper\0'),
        ]:
            (proc / pid).mkdir()
            (proc / pid / 'comm').write_text(comm + '\n')
            (proc / pid / 'cmdline').write_bytes(cmd.encode())
        found = module._running_game_processes(__import__('os').getuid(), str(proc))
        self.assertCountEqual(found, ['wineserver', 'explorer.exe', 'mygame'])
        self.assertEqual(module._running_game_processes(__import__('os').getuid() + 1, str(proc)), [])
        self.assertTrue(module._running_game_processes(0, str(proc / 'missing')))

    async def test_invalid_input(self):
        for args in [(SOURCE, SOURCE, '', True), (SOURCE, TARGET, '42x', True),
                     (SOURCE, TARGET, '', 0), (SOURCE, 'invalid', '', True)]:
            self.assertIn('error', await self.p.prepare_switch(*args))
        self.assertIsNone(await self.p.pending_switch())
