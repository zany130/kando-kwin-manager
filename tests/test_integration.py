import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import kando_kwin_manager as m
from test_manager import target


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.manager = m.Manager(self.root / 'data', self.root / 'qt6/plugins/kwin/effects/plugins/kandointegration.so')
        self.integration = m.Integration(self.manager, self.root / 'config', self.root / 'bin/manager')
        self.commands = []
        self.installed = True
        def run(command, **kwargs):
            self.commands.append(list(map(str, command)))
            if command[:3] == ['flatpak', 'info', m.APP] and not self.installed:
                raise m.Error('not installed')
            if command[:3] == ['systemctl', '--user', 'show']:
                return 'loaded'
            return ''
        for patcher in [patch.object(m, 'run', side_effect=run),
                        patch.object(m, 'detect', return_value=target()),
                        patch.object(m, 'discover_staged', return_value=None),
                        patch.object(m, 'check_releases'),
                        patch.object(m.shutil, 'which', return_value='/usr/bin/tool'),
                        patch.object(self.manager, 'update'),
                        patch.object(self.manager, 'activate')]:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_setup_is_idempotent_and_preserves_other_configuration(self):
        unrelated = self.integration.config / 'environment.d/02-personal.conf'
        unrelated.parent.mkdir(parents=True)
        unrelated.write_text('QT_PLUGIN_PATH=/my/plugins\nOTHER=unchanged\n')
        self.integration.setup(m.RELEASE)
        before = {k: p.read_bytes() for k, p in self.integration.paths.items()}
        self.integration.setup(m.RELEASE)
        self.assertEqual(before, {k: p.read_bytes() for k, p in self.integration.paths.items()})
        self.assertEqual(unrelated.read_text(), 'QT_PLUGIN_PATH=/my/plugins\nOTHER=unchanged\n')
        self.assertFalse(any(c[:2] == ['flatpak', 'install'] for c in self.commands))
        unit = before['service'].decode()
        self.assertIn('Before=plasma-kwin_wayland.service', unit)
        self.assertIn('WantedBy=plasma-kwin_wayland.service', unit)
        self.assertNotIn('Requires=', unit)
        self.assertNotIn(' update', unit)
        self.assertNotIn('RemainAfterExit', unit)
        self.assertIn('"activate"', unit)

    def test_missing_flatpak_installed_only_user_scope(self):
        self.installed = False
        self.integration.setup(m.RELEASE)
        installs = [c for c in self.commands if c[:2] == ['flatpak', 'install']]
        self.assertEqual(len(installs), 1)
        self.assertIn('--user', installs[0])
        self.assertIn('flathub', installs[0])

    def test_foreign_config_refused_before_changes(self):
        p = self.integration.paths['topgrade']
        p.parent.mkdir(parents=True)
        p.write_text('personal')
        with self.assertRaises(m.Error):
            self.integration.setup(m.RELEASE)
        self.assertEqual(p.read_text(), 'personal')
        self.assertEqual(self.commands, [])

    def test_unmanaged_plugin_refused(self):
        self.manager.plugin.parent.mkdir(parents=True)
        self.manager.plugin.write_text('old plugin')
        with self.assertRaises(m.Error):
            self.integration.setup(m.RELEASE)
        self.assertFalse(self.integration.state_path.exists())

    def test_modified_owned_config_preserved_on_remove(self):
        self.integration.setup(m.RELEASE)
        p = self.integration.paths['environment']
        p.write_text(p.read_text() + 'PERSONAL=keep\n')
        self.integration.remove()
        self.assertIn('PERSONAL=keep', p.read_text())
        self.assertTrue(self.integration.state_path.exists())
        self.assertFalse(self.integration.paths['topgrade'].exists())

    def test_remove_preserves_kando_and_unrelated_settings(self):
        self.integration.setup(m.RELEASE)
        self.commands.clear()
        unrelated = self.integration.config / 'topgrade.d/personal.toml'
        unrelated.write_text('[misc]\nassume_yes=true\n')
        self.integration.remove()
        self.assertTrue(unrelated.exists())
        self.assertFalse(self.integration.state_path.exists())
        self.assertFalse(any(p.exists() for p in self.integration.paths.values()))
        self.assertFalse(any('flatpak' in c for c in self.commands))
        self.assertIn(['systemctl', '--user', 'disable', '--now', m.UNIT], self.commands)
        self.assertTrue(any(c[-2:] == ['bool', 'false'] for c in self.commands))
        self.integration.remove()  # repeat safely

    def test_modified_service_is_not_disabled_or_removed(self):
        self.integration.setup(m.RELEASE)
        p = self.integration.paths['service']
        p.write_text(p.read_text() + '# user change\n')
        self.commands.clear()
        self.integration.remove()
        self.assertTrue(p.exists())
        self.assertFalse(any('disable' in c for c in self.commands))

    def test_unverified_staged_target_keeps_fallback_and_reports_failure(self):
        with patch.object(m, 'discover_staged', side_effect=m.Error('unavailable')):
            with self.assertRaisesRegex(m.Error, 'preparation incomplete'):
                self.integration.setup(m.RELEASE)
        self.assertTrue(self.integration.paths['service'].exists())
        self.manager.update.assert_called_once()

    def test_build_cleanup_only_labeled_containers_and_marked_directories(self):
        self.integration.setup(m.RELEASE)
        owned = self.manager.data / 'work-owned'
        owned.mkdir()
        (owned / '.manager-owned').write_text('kando-kwin-manager:work-v1\n')
        unknown = self.manager.data / 'work-personal'
        unknown.mkdir()
        self.integration.remove(purge_builds=True)
        self.assertFalse(owned.exists())
        self.assertTrue(unknown.exists())
        query = next(c for c in self.commands if c[:3] == ['podman', 'ps', '-a'])
        self.assertIn('label=io.github.zany130.kando-kwin-manager=', ' '.join(query))

    def test_status_includes_cache_abi_effect_and_automation(self):
        result = self.integration.status(m.RELEASE)
        for key in ('kando_version', 'kwin_executable_version', 'selected_abi_compatible',
                    'effect_loaded', 'native_interface_present', 'activation_service',
                    'cached', 'topgrade_configured'):
            self.assertIn(key, result)


if __name__ == '__main__':
    unittest.main()
