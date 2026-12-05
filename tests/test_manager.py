import contextlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import kando_kwin_manager as m


def target(version='6.8.3'):
    packages = {}
    for name in m.PACKAGES:
        v = version if name.startswith('kwin') else '6.11.2'
        source = 'kwin' if name.startswith('kwin') else name
        packages[name] = dict(epoch='0', version=v, release='2.fc45',
                              arch='x86_64', source=f'{source}-{v}-2.fc45.src.rpm')
    return dict(fedora='45', arch='x86_64', packages=packages)


def binary(version='6.8.3', machine=62):
    result = bytearray(64)
    result[:6] = b'\x7fELF\x02\x01'
    struct.pack_into('<HH', result, 16, 3, machine)
    metadata = bytes([1, 6, 11, 1]) + b'org.kde.kwin.EffectPluginFactory' + version.encode() + b'\0'
    note = struct.pack('<III', 12, len(metadata), 0x74510001) + b'qt-project!\0' + metadata
    names = b'\0.shstrtab\0.note.qt.metadata\0'
    struct.pack_into('<Q', result, 40, 64)
    struct.pack_into('<HHH', result, 58, 64, 3, 1)
    empty = bytes(64)
    strings = struct.pack('<IIQQQQIIQQ', 1, 3, 0, 0, 256, len(names), 0, 0, 1, 0)
    section = struct.pack('<IIQQQQIIQQ', 11, 7, 0, 0, 256 + len(names), len(note), 0, 0, 8, 0)
    return bytes(result) + empty + strings + section + names + note



class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.manager = m.Manager(self.root / 'data', self.root / 'plugins' / m.PLUGIN)
        self.target = target()

    def cache(self, t=None, content=None):
        t = t or self.target
        content = content or binary(t['packages']['kwin-libs']['version'])
        digest = m.hashlib.sha256(content).hexdigest()
        entry = self.manager.cache / f'{m.target_key(t)}-{digest}'
        entry.mkdir(parents=True, exist_ok=True)
        (entry / m.PLUGIN).write_bytes(content)
        (entry / 'manifest.json').write_text(json.dumps(dict(target=t, release=m.RELEASE, sha256=digest)))
        return entry

    def activate(self, t=None):
        with patch.object(m, 'detect', return_value=t or self.target), patch.object(m, 'validate_dependencies'), patch.object(m, 'fetch', side_effect=AssertionError('Network during login')), patch.object(m, 'build', side_effect=AssertionError('Build during login')):
            self.manager.activate(m.RELEASE)

    def test_iid_mismatch_refused(self):
        p = self.root / 'plugin'
        p.write_bytes(binary('6.8.2'))
        with self.assertRaisesRegex(m.Error, 'IID'):
            m.validate_binary(p, self.target)

    def test_architecture_mismatch_refused(self):
        p = self.root / 'plugin'
        p.write_bytes(binary(machine=183))
        with self.assertRaisesRegex(m.Error, 'architecture'):
            m.validate_binary(p, self.target)

    def test_plain_text_refused(self):
        p = self.root / 'plugin'
        p.write_text('org.kde.kwin.EffectPluginFactory6.8.3')
        with self.assertRaises(m.Error):
            m.validate_binary(p, self.target)

    def test_newer_qt_metadata_refused(self):
        p = self.root / 'plugin'
        data = binary().replace(bytes([1, 6, 11, 1]), bytes([1, 6, 12, 1]))
        p.write_bytes(data)
        with self.assertRaisesRegex(m.Error, 'Qt plugin metadata'):
            m.validate_binary(p, self.target)

    def test_iid_outside_metadata_is_not_trusted(self):
        p = self.root / 'plugin'
        p.write_bytes(binary('6.8.2') + b'org.kde.kwin.EffectPluginFactory6.8.3')
        with self.assertRaisesRegex(m.Error, 'IID'):
            m.validate_binary(p, self.target)

    def test_truncated_elf_refused(self):
        p = self.root / 'plugin'
        p.write_bytes(binary()[:100])
        with self.assertRaises(m.Error):
            m.validate_binary(p, self.target)

    def test_cache_key_tracks_package_release(self):
        changed = target()
        changed['packages']['qt6-qtbase']['release'] = '3.fc45'
        self.assertNotEqual(m.target_key(changed), m.target_key(self.target))

    def test_activate_and_rollback(self):
        first = self.cache()
        second = self.cache(target('6.8.4'))
        self.activate()
        self.assertEqual(self.manager.plugin.resolve(), first / m.PLUGIN)
        self.activate(target('6.8.4'))
        self.assertEqual(self.manager.plugin.resolve(), second / m.PLUGIN)
        self.activate()
        self.assertEqual(self.manager.plugin.resolve(), first / m.PLUGIN)

    def test_unmanaged_file_preserved(self):
        self.cache()
        self.manager.plugin.parent.mkdir()
        self.manager.plugin.write_bytes(b'personal plugin')
        with self.assertRaisesRegex(m.Error, 'Unmanaged'):
            self.activate()
        self.assertEqual(self.manager.plugin.read_bytes(), b'personal plugin')

    def test_unmanaged_symlink_preserved(self):
        self.cache()
        self.manager.plugin.parent.mkdir()
        self.manager.plugin.symlink_to(self.root / 'missing-personal-plugin')
        with self.assertRaises(m.Error):
            self.activate()
        self.assertTrue(self.manager.plugin.is_symlink())

    def test_no_cache_removes_only_managed_link(self):
        self.cache()
        self.activate()
        self.activate(target('6.8.4'))
        self.assertFalse(self.manager.plugin.is_symlink())

    def test_corrupt_cache_deactivates(self):
        entry = self.cache()
        self.activate()
        (entry / m.PLUGIN).write_bytes(b'corrupt')
        self.activate()
        self.assertFalse(self.manager.plugin.is_symlink())

    def test_detection_failure_deactivates(self):
        self.cache()
        self.activate()
        with patch.object(m, 'detect', side_effect=m.Error('RPM unavailable')):
            with self.assertRaises(m.Error):
                self.manager.activate(m.RELEASE)
        self.assertFalse(self.manager.plugin.is_symlink())

    def test_dependency_failure_deactivates(self):
        self.cache()
        self.activate()
        with patch.object(m, 'detect', return_value=self.target), patch.object(m, 'validate_dependencies', side_effect=m.Error('missing library')):
            self.manager.activate(m.RELEASE)
        self.assertFalse(self.manager.plugin.is_symlink())

    def test_concurrent_state_operation_fails_without_wait(self):
        with self.manager.lock('state'):
            with self.assertRaisesRegex(m.Error, 'running'):
                self.activate()

    def test_staged_identity(self):
        checksum = 'a' * 64
        root = self.root / 'default/deploy' / f'{checksum}.2'
        root.mkdir(parents=True)
        data = {'deployments': [dict(booted=True, staged=False),
                                dict(booted=False, staged=True, checksum=checksum, serial=2, osname='default')]}
        self.assertEqual(m.staged_root(data, self.root), root)
        data['deployments'][1]['osname'] = '../escape'
        with self.assertRaises(m.Error):
            m.staged_root(data, self.root)

    def test_never_use_first_deployment_as_staged(self):
        self.assertIsNone(m.staged_root({'deployments': [dict(booted=False, staged=False), dict(booted=True, staged=False)]}, self.root))

    def test_ambiguous_staged_refused(self):
        with self.assertRaises(m.Error):
            m.staged_root({'deployments': [dict(booted=True), dict(staged=True), dict(staged=True)]})

    def test_staged_dependency_cannot_fall_back_to_host(self):
        with patch.object(m, 'run', return_value='libQt6Core.so.6 => /usr/lib64/libQt6Core.so.6 (0x01)'):
            with self.assertRaisesRegex(m.Error, 'escaped'):
                m.validate_dependencies(self.root / 'plugin', self.target, self.root)

    def test_staged_absolute_runpath_redirects_to_target(self):
        dependency = self.root / 'usr/lib64/libproxy/libpxbackend.so'
        dependency.parent.mkdir(parents=True)
        dependency.write_bytes(b'fixture')
        with patch.object(m, 'run', side_effect=[
            'libpxbackend.so => /usr/lib64/libproxy/libpxbackend.so (0x1)',
            f'libpxbackend.so => {dependency} (0x1)']) as run:
            m.validate_dependencies(self.root / 'plugin', self.target, self.root)
            self.assertIn(str(dependency.parent), run.call_args.args[0][3])

    def test_update_publishes_and_then_reuses_verified_artifact(self):
        def fake_build(t, release, dest, jobs):
            dest.write_bytes(binary())
            return {'kind': 'build'}
        with patch.object(m, 'detect', return_value=self.target), patch.object(m, 'official', return_value=None), patch.object(m, 'validate_dependencies'), patch.object(m, 'build', side_effect=fake_build) as build:
            self.manager.update(Path('/'), m.RELEASE)
            self.manager.update(Path('/'), m.RELEASE)
            self.assertEqual(build.call_count, 1)
        self.assertEqual(len(self.manager.entries()), 1)

    def test_rebuild_repairs_corrupt_entry_without_deleting_evidence(self):
        entry = self.cache()
        (entry / m.PLUGIN).write_bytes(b'corruption')
        def fake_build(t, release, dest, jobs):
            dest.write_bytes(binary())
            return {'kind': 'build'}
        with patch.object(m, 'detect', return_value=self.target), patch.object(m, 'validate_dependencies'), patch.object(m, 'build', side_effect=fake_build):
            self.manager.update(Path('/'), m.RELEASE, rebuild=True)
        self.assertEqual((entry / m.PLUGIN).read_bytes(), binary())
        quarantined = list(self.manager.data.glob('quarantine-*'))
        self.assertEqual(len(quarantined), 1)
        self.assertEqual((quarantined[0] / m.PLUGIN).read_bytes(), b'corruption')

    def test_build_recipe_is_pinned_and_rootless(self):
        from types import SimpleNamespace
        def container(command, **kwargs):
            self.assertNotIn('--privileged', command)
            mount = command[command.index('-v') + 1]
            out = Path(mount.removesuffix(':/out:Z'))
            script = (out / 'build.sh').read_text()
            self.assertIn('data/signed/${keyid}', script)
            self.assertIn('--setopt=localpkg_gpgcheck=1', script)
            self.assertIn('--setopt=gpgcheck=1', script)
            self.assertIn(m.COMMITS[m.RELEASE], script)
            self.assertIn("test \"$(rpm -q", script)
            self.assertNotIn('--nogpgcheck', script)
            (out / m.PLUGIN).write_bytes(binary())
            (out / 'build-packages.txt').write_text('package-fixture')
            return SimpleNamespace(returncode=0)
        with patch.object(m.os, 'geteuid', return_value=1000), patch.object(m, 'run', side_effect=['true', 'sha256:fixture']), patch.object(m.subprocess, 'run', side_effect=container):
            m.build(self.target, m.RELEASE, self.root / m.PLUGIN)
        self.assertEqual((self.root / m.PLUGIN).read_bytes(), binary())

    def test_changed_target_is_not_published(self):
        def fake_build(t, release, dest, jobs):
            dest.write_bytes(binary())
            return {'kind': 'build'}
        with patch.object(m, 'detect', side_effect=[self.target, target('6.8.4')]), patch.object(m, 'official', return_value=None), patch.object(m, 'validate_dependencies'), patch.object(m, 'build', side_effect=fake_build):
            with self.assertRaisesRegex(m.Error, 'changed'):
                self.manager.update(Path('/'), m.RELEASE)
        self.assertEqual(self.manager.entries(), [])

    def test_detect_filters_multilib_and_preserves_epoch(self):
        (self.root / 'usr/lib/sysimage/rpm').mkdir(parents=True)
        (self.root / 'usr/lib/os-release').write_text('ID=bazzite\nID_LIKE="fedora"\nVERSION_ID=45\n')
        rows = ['|'.join([n, p['epoch'], p['version'], p['release'], p['arch'], p['source']])
                for n, p in self.target['packages'].items()]
        rows.append(rows[-1].replace('x86_64', 'i686'))
        with patch.object(m.platform, 'machine', return_value='x86_64'), patch.object(m, 'run', return_value='\n'.join(rows)):
            self.assertEqual(m.detect(self.root), self.target)

    def test_koji_url_uses_source_package(self):
        self.assertEqual(m.rpm_url('kwin-devel', self.target['packages']['kwin-libs']),
                         'https://kojipkgs.fedoraproject.org/packages/kwin/6.8.3/2.fc45/x86_64/kwin-devel-6.8.3-2.fc45.x86_64.rpm')

    def official_asset(self, digest=None, content=None):
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as z:
            z.writestr('../../' + m.PLUGIN, content or binary())
        data = data.getvalue()
        name = 'fedora-45-kwin-6.8.3-x64.zip'
        url = f'https://github.com/{m.UPSTREAM}/releases/download/{m.RELEASE}/{name}'
        metadata = dict(tag_name=m.RELEASE, assets=[dict(name=name, digest=digest or 'sha256:' + m.hashlib.sha256(data).hexdigest(), browser_download_url=url)])
        return json.dumps(metadata).encode(), data

    def test_official_archive_does_not_extract_paths(self):
        dest = self.root / 'plugin'
        with patch.object(m, 'fetch', side_effect=self.official_asset()):
            self.assertEqual(m.official(self.target, m.RELEASE, dest)['kind'], 'official')
        self.assertEqual(dest.read_bytes(), binary())
        self.assertEqual(list(self.root.iterdir()), [dest])

    def test_digest_mismatch_refused(self):
        with patch.object(m, 'fetch', side_effect=self.official_asset('sha256:' + '0' * 64)):
            with self.assertRaisesRegex(m.Error, 'digest mismatch'):
                m.official(self.target, m.RELEASE, self.root / 'plugin')

    def test_official_wrong_iid_refused_despite_filename(self):
        with patch.object(m, 'fetch', side_effect=self.official_asset(content=binary('6.8.2'))):
            with self.assertRaisesRegex(m.Error, 'IID'):
                m.official(self.target, m.RELEASE, self.root / 'plugin')

    def test_clean_preview_and_active_protection(self):
        active = self.cache()
        old = self.cache(target('6.8.1'))
        self.cache(target('6.8.4'))
        self.activate()
        with patch.object(m, 'detect', return_value=self.target), patch.object(m, 'discover_staged', return_value=None):
            self.manager.clean(1, False)
            self.assertTrue(old.exists())
            self.manager.clean(1, True)
        self.assertTrue(active.exists())
        self.assertFalse(old.exists())

    def test_clean_unknown_staged_refused(self):
        self.cache()
        with patch.object(m, 'detect', return_value=self.target), patch.object(m, 'discover_staged', side_effect=m.Error('unavailable')):
            with self.assertRaises(m.Error):
                self.manager.clean(1, True)

    def test_failed_update_preserves_previous(self):
        entry = self.cache()
        with patch.object(m, 'detect', return_value=self.target), patch.object(m, 'build', side_effect=m.Error('failed build')):
            with self.assertRaises(m.Error):
                self.manager.update(Path('/'), m.RELEASE, rebuild=True)
        self.assertEqual((entry / m.PLUGIN).read_bytes(), binary())

    def test_cached_update_has_no_network_or_build(self):
        self.cache()
        with patch.object(m, 'detect', return_value=self.target), patch.object(m, 'validate_dependencies'), patch.object(m, 'fetch', side_effect=AssertionError()), patch.object(m, 'build', side_effect=AssertionError()):
            self.manager.update(Path('/'), m.RELEASE)

    def test_unknown_staged_reports_partial_failure(self):
        with patch.object(m, 'check_releases'), patch.object(m, 'discover_staged', side_effect=m.Error('unverified')), patch.object(m.Manager, 'update') as update:
            self.assertEqual(m.main(['update']), 1)
            update.assert_called_once()


if __name__ == '__main__':
    unittest.main()
