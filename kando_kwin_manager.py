#!/usr/bin/env python3
"""User-local Kando effect lifecycle. Python standard library only; Linux/Fedora."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile

UPSTREAM = 'kando-menu/kwin-integration'
RELEASE = 'v0.4.2'
COMMITS = {RELEASE: 'd591452d759225d6b39504c295de246e8c192b5d'}
PACKAGES = ('kwin-libs', 'kwin-common', 'qt6-qtbase', 'qt6-qtbase-gui',
            'kf6-kcoreaddons', 'glibc', 'libstdc++')
DEVEL = {'kwin-devel': 'kwin-libs', 'qt6-qtbase-devel': 'qt6-qtbase',
         'kf6-kcoreaddons-devel': 'kf6-kcoreaddons'}
PLUGIN = 'kandointegration.so'
IID = rb'org\.kde\.kwin\.EffectPluginFactory(\d+\.\d+\.\d+)'
MAX_DOWNLOAD = 64 * 1024 * 1024


class Error(RuntimeError):
    pass


def run(args, timeout=30):
    env = {k: v for k, v in os.environ.items()
           if k not in ('LD_PRELOAD', 'LD_LIBRARY_PATH', 'PYTHONPATH')}
    env['LC_ALL'] = 'C'
    try:
        p = subprocess.run([str(a) for a in args], text=True, capture_output=True,
                           timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Error(f'{args[0]}: {e}') from e
    if p.returncode:
        raise Error(f'{args[0]} failed ({p.returncode}): {p.stderr.strip() or p.stdout.strip()}')
    return p.stdout.strip()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def target_key(target, release=RELEASE):
    return hashlib.sha256(canonical({'target': target, 'release': release})).hexdigest()


def detect(root=Path('/')):
    """Query the actual deployment RPM database, never a version from an image tag."""
    root = root.resolve()
    release_file = root / 'usr/lib/os-release'
    if not release_file.exists():
        release_file = root / 'etc/os-release'
    fields = dict(re.findall(r'^([A-Z_]+)=["\']?([^\n"\']+)', release_file.read_text(), re.M))
    fedora = fields.get('VERSION_ID', '')
    if not fedora.isdigit() or not ('fedora' in fields.get('ID_LIKE', '').split()
                                    or fields.get('ID') == 'fedora'):
        raise Error('Target must be a Fedora-based deployment with numeric VERSION_ID')
    arch = platform.machine()
    if arch not in ('x86_64', 'aarch64'):
        raise Error(f'Unsupported native architecture: {arch}')
    db = root / 'usr/lib/sysimage/rpm'
    if not db.is_dir():
        raise Error(f'No readable deployment RPM database: {db}')
    output = run(['rpm', '--dbpath', db, '-q', '--qf',
                  '%{NAME}|%{EPOCHNUM}|%{VERSION}|%{RELEASE}|%{ARCH}|%{SOURCERPM}\n',
                  *PACKAGES], timeout=5)
    packages = {}
    for line in output.splitlines():
        name, epoch, version, release, pkgarch, source = line.split('|')
        if pkgarch not in (arch, 'noarch'):
            continue
        if name in packages:
            raise Error(f'Ambiguous installed package: {name}')
        for part in (name, epoch, version, release, pkgarch, source):
            if not re.fullmatch(r'[A-Za-z0-9_.+~^-]+', part):
                raise Error('Unexpected RPM metadata')
        packages[name] = dict(epoch=epoch, version=version, release=release,
                              arch=pkgarch, source=source)
    if set(packages) != set(PACKAGES):
        raise Error('Missing target ABI packages')
    if packages['kwin-libs']['version'] != packages['kwin-common']['version']:
        raise Error('Inconsistent KWin package versions')
    return dict(fedora=fedora, arch=arch, packages=packages)


def staged_root(status, base=Path('/sysroot/ostree/deploy')):
    deployments = status.get('deployments')
    if not isinstance(deployments, list) or sum(d.get('booted') is True for d in deployments) != 1:
        raise Error('Cannot verify rpm-ostree booted deployment')
    staged = [d for d in deployments if d.get('staged') is True]
    if not staged:
        return None
    if len(staged) != 1 or staged[0].get('booted') is not False:
        raise Error('Ambiguous staged deployment')
    d = staged[0]
    if (not re.fullmatch(r'[A-Za-z0-9_-]+', d.get('osname', '')) or
        not re.fullmatch(r'[0-9a-f]{64}', d.get('checksum', '')) or
        type(d.get('serial')) is not int or d['serial'] < 0):
        raise Error('Invalid deployment identity')
    path = base / d['osname'] / 'deploy' / f"{d['checksum']}.{d['serial']}"
    if not path.is_dir() or path.is_symlink():
        raise Error(f'Staged root unavailable: {path}; use --target-root explicitly')
    return path


def discover_staged():
    return staged_root(json.loads(run(['rpm-ostree', 'status', '--json'])))


def fetch(url):
    if not url.startswith('https://'):
        raise Error('Only HTTPS downloads are accepted')
    headers = {'User-Agent': 'kando-kwin-manager/0.1'}
    token = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
    if token and url.startswith('https://api.github.com/'):
        headers['Authorization'] = 'Bearer ' + token
    request = urllib.request.Request(url, headers=headers)
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, response_headers, newurl):
            raise Error('Authenticated API redirect refused')
    opener = urllib.request.build_opener(NoRedirect) if 'Authorization' in headers else urllib.request.build_opener()
    with opener.open(request, timeout=60) as response:
        if not response.url.startswith('https://'):
            raise Error('Insecure download redirect')
        data = response.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise Error('Download exceeds size limit')
    return data


def qt_metadata(data):
    """Read the Qt 6.3+ ELF note; do not execute code to query plugin metadata."""
    try:
        offset = struct.unpack_from('<Q', data, 40)[0]
        size, count, names_index = struct.unpack_from('<HHH', data, 58)
        if size != 64 or not 0 < names_index < count or offset + size * count > len(data):
            raise Error('Invalid ELF section table')
        sections = [struct.unpack_from('<IIQQQQIIQQ', data, offset + i * size)
                    for i in range(count)]
        names = sections[names_index]
        strings = data[names[4]:names[4] + names[5]]
        notes = []
        for section in sections:
            if strings[section[0]:].split(b'\0', 1)[0] == b'.note.qt.metadata':
                if section[1] != 7 or section[4] + section[5] > len(data):
                    raise Error('Invalid Qt ELF note section')
                notes.append(data[section[4]:section[4] + section[5]])
        if len(notes) != 1:
            raise Error('Expected exactly one Qt metadata note')
        note = notes[0]
        name_size, payload_size, kind = struct.unpack_from('<III', note)
        if (name_size != 12 or kind != 0x74510001 or note[12:24] != b'qt-project!\0'
                or payload_size < 4 or 24 + payload_size > len(note)):
            raise Error('Invalid Qt metadata note')
        return note[24:24 + payload_size]
    except (struct.error, IndexError) as e:
        raise Error('Truncated ELF metadata') from e


def validate_binary(path, target):
    data = path.read_bytes()
    if len(data) < 64 or data[:6] != b'\x7fELF\x02\x01':
        raise Error('Expected a 64-bit little-endian ELF shared library')
    kind, machine = struct.unpack_from('<HH', data, 16)
    if kind != 3 or machine != {'x86_64': 62, 'aarch64': 183}[target['arch']]:
        raise Error('ELF architecture/type mismatch')
    metadata = qt_metadata(data)
    major, minor = map(int, target['packages']['qt6-qtbase']['version'].split('.')[:2])
    if metadata[0] != 1 or metadata[1] != major or metadata[2] > minor:
        raise Error('Qt plugin metadata version is incompatible with target')
    if metadata[3] & 0x7f > (1 if target['arch'] == 'x86_64' else 0):
        raise Error('Plugin requires a higher CPU baseline; rebuild locally')
    expected = target['packages']['kwin-libs']['version'].encode()
    if set(re.findall(IID, metadata[4:])) != {expected}:
        raise Error('Embedded KWin factory IID does not exactly match target')


def validate_dependencies(path, target, root=Path('/')):
    """Use the target loader without loading the plugin into KWin or running constructors."""
    loader_name = {'x86_64': 'ld-linux-x86-64.so.2', 'aarch64': 'ld-linux-aarch64.so.1'}[target['arch']]
    root = root.resolve()
    libs = root / 'usr/lib64'
    loader = libs / loader_name
    search = [libs]
    for _ in range(4):
        output = run([loader, '--inhibit-cache', '--library-path',
                      ':'.join(map(str, search)), '--list', path], timeout=5)
        if 'not found' in output or 'version `' in output:
            raise Error('Unresolved target dependencies')
        escaped = []
        if root != Path('/'):
            for resolved in re.findall(r'=> (/\S+)', output):
                if not Path(resolved).resolve().is_relative_to(root):
                    escaped.append(Path(resolved))
        if not escaped:
            return output
        # Absolute DT_RUNPATHs (e.g. libproxy) refer to the booted /usr. Redirect
        # only to the existing exact counterpart under the target, then recheck.
        for dependency in escaped:
            counterpart = root / dependency.relative_to('/')
            if (not counterpart.is_file() or not counterpart.resolve().is_relative_to(root)
                    or counterpart.parent in search):
                raise Error(f'Staged dependency escaped its deployment: {dependency}')
            search.append(counterpart.parent)
    raise Error('Could not resolve all dependencies within the staged deployment')



def official(target, release, destination):
    meta = json.loads(fetch(f'https://api.github.com/repos/{UPSTREAM}/releases/tags/{release}'))
    if meta.get('tag_name') != release or meta.get('draft') or meta.get('prerelease'):
        raise Error('Unexpected upstream release metadata')
    arch = {'x86_64': 'x64', 'aarch64': 'arm64'}[target['arch']]
    version = target['packages']['kwin-libs']['version']
    name = f"fedora-{target['fedora']}-kwin-{version}-{arch}.zip"
    matches = [a for a in meta['assets'] if a['name'] == name]
    if len(matches) != 1:
        return None
    asset = matches[0]
    digest = asset.get('digest', '')
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest or ''):
        raise Error('Official asset has no usable GitHub SHA-256 digest')
    url = f'https://github.com/{UPSTREAM}/releases/download/{release}/{name}'
    if asset['browser_download_url'] != url:
        raise Error('Unexpected upstream asset URL')
    data = fetch(url)
    if hashlib.sha256(data).hexdigest() != digest[7:]:
        raise Error('Official asset digest mismatch')
    import io
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        files = [i for i in archive.infolist() if Path(i.filename).name == PLUGIN]
        if len(files) != 1 or files[0].file_size > MAX_DOWNLOAD:
            raise Error('Unexpected plugin archive contents')
        # Read only the selected member; never extract archive paths or symlinks.
        destination.write_bytes(archive.read(files[0]))
    validate_binary(destination, target)
    return {'kind': 'official', 'url': url, 'archive_sha256': digest[7:]}


def rpm_url(name, package):
    suffix = f"-{package['version']}-{package['release']}.src.rpm"
    if not package['source'].endswith(suffix):
        raise Error('Source RPM does not match package version')
    source = package['source'][:-len(suffix)]
    return (f"https://kojipkgs.fedoraproject.org/packages/{source}/{package['version']}/"
            f"{package['release']}/{package['arch']}/{name}-{package['version']}-"
            f"{package['release']}.{package['arch']}.rpm")


def build(target, release, destination, jobs=2):
    if os.geteuid() == 0 or run(['podman', 'info', '--format', '{{.Host.Security.Rootless}}']) != 'true':
        raise Error('Builds require rootless Podman as a normal user')
    import shlex
    image = f"registry.fedoraproject.org/fedora:{target['fedora']}"
    # The writable mount is a fresh directory, never HOME, an OS path, or a source checkout.
    with tempfile.TemporaryDirectory(prefix='build-', dir=destination.parent) as tmp:
        stage = Path(tmp)
        pins = dict(target['packages'])
        pins.update({name: target['packages'][base] for name, base in DEVEL.items()})
        specs = [f"{n}-{p['epoch']}:{p['version']}-{p['release']}.{p['arch']}" for n, p in pins.items()]
        urls = [rpm_url(n, p) for n, p in pins.items()]
        signed_urls = ' '.join('"' + url.replace('/' + pins[n]['arch'] + '/',
            '/data/signed/${keyid}/' + pins[n]['arch'] + '/') + '"'
            for n, url in zip(pins, urls))
        deps = ('gcc-c++ cmake ninja-build git extra-cmake-modules libdrm-devel '
                'libepoxy-devel wayland-devel libxkbcommon-devel libxcb-devel '
                'xcb-util-devel libglvnd-devel libinput-devel')
        q = shlex.join
        checks = '\n'.join(
            f'test "$(rpm -q --qf \'%{{EPOCHNUM}}:%{{VERSION}}-%{{RELEASE}}\' {shlex.quote(n + "." + p["arch"])})" = {shlex.quote(p["epoch"] + ":" + p["version"] + "-" + p["release"])}'
            for n, p in pins.items())
        script = f'''set -eu
key=/etc/pki/rpm-gpg/RPM-GPG-KEY-fedora-{target['fedora']}-primary
if test ! -f "$key"; then key=/usr/share/pki/rpm-gpg/RPM-GPG-KEY-fedora-{target['fedora']}-primary; fi
rpm --import "$key"
keyid=$(rpmkeys --list | awk '/Fedora [(]{target['fedora']}[)]/ {{ print substr($1,length($1)-7) }}')
test "${{#keyid}}" = 8
case "$keyid" in *[!0-9a-f]*) exit 1;; esac
# Both repository packages and direct Koji RPMs must pass Fedora signature checks.
dnf -y --setopt=install_weak_deps=False --setopt=gpgcheck=1 --setopt=localpkg_gpgcheck=1 install {deps} {q(specs)} || \\
 dnf -y --setopt=install_weak_deps=False --setopt=gpgcheck=1 --setopt=localpkg_gpgcheck=1 install {deps} {signed_urls}
{checks}
git init /src
git -C /src remote add origin https://github.com/{UPSTREAM}.git
git -C /src fetch --depth=1 origin {COMMITS[release]}
git -C /src checkout --detach FETCH_HEAD
test "$(git -C /src rev-parse HEAD)" = {COMMITS[release]}
cmake -S /src -B /build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build /build --parallel {jobs}
cp /build/bin/kwin/effects/plugins/{PLUGIN} /out/{PLUGIN}
rpm -qa | sort > /out/build-packages.txt
'''
        (stage / 'build.sh').write_text(script)
        command = ['podman', 'run', '--rm', '--cidfile', stage / 'container.id', '--security-opt=no-new-privileges',
                   '--label', 'io.github.zany130.kando-kwin-manager=' + hashlib.sha256(str(destination.parent.parent).encode()).hexdigest(),
                   '--pids-limit=512', '-v', f'{stage.resolve()}:/out:Z', image,
                   'bash', '/out/build.sh']
        print(f'Building {release} for KWin {target["packages"]["kwin-libs"]["version"]} in rootless Podman', flush=True)
        # Keep verbose output in the cache, not an unbounded in-memory subprocess buffer.
        try:
            with (destination.parent / 'build.log').open('w') as log:
                process = subprocess.run([str(a) for a in command], stdout=log,
                                         stderr=subprocess.STDOUT, timeout=1800)
        finally:
            cidfile = stage / 'container.id'
            if cidfile.exists():
                cid = cidfile.read_text().strip()
                if re.fullmatch(r'[0-9a-f]{64}', cid):
                    with contextlib.suppress(Error):
                        run(['podman', 'rm', '--force', cid])
        if process.returncode:
            raise Error(f'Container build failed; see {destination.parent / "build.log"}')
        shutil.copyfile(stage / PLUGIN, destination)
        shutil.copyfile(stage / 'build-packages.txt', destination.parent / 'build-packages.txt')
    return {'kind': 'build', 'commit': COMMITS[release], 'image': image,
            'image_id': run(['podman', 'image', 'inspect', image, '--format', '{{.Id}}'])}


class Manager:
    def __init__(self, data, plugin_path):
        self.data = data.expanduser().absolute()
        self.cache = self.data / 'artifacts'
        self.plugin = plugin_path.expanduser().absolute()

    @contextlib.contextmanager
    def lock(self, name):
        self.data.mkdir(parents=True, exist_ok=True)
        with (self.data / f'{name}.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise Error(f'Another {name} operation is running; retry later') from e
            yield

    def entries(self):
        if not self.cache.exists():
            return []
        return sorted(p for p in self.cache.iterdir() if p.is_dir() and not p.is_symlink()
                      and re.fullmatch(r'[0-9a-f]{64}-[0-9a-f]{64}', p.name))

    def verified(self, directory, target, release):
        if directory.is_symlink():
            raise Error('Cache directory must not be a symlink')
        meta = json.loads((directory / 'manifest.json').read_text())
        artifact = directory / PLUGIN
        if artifact.is_symlink() or meta['target'] != target or meta['release'] != release:
            raise Error('Artifact target mismatch')
        digest = sha(artifact)
        if digest != meta['sha256'] or directory.name != f'{target_key(target, release)}-{digest}':
            raise Error('Cached artifact integrity mismatch')
        validate_binary(artifact, target)
        return artifact

    def candidates(self, target, release):
        return sorted((p for p in self.entries() if p.name.startswith(target_key(target, release) + '-')),
                      key=lambda p: p.stat().st_mtime, reverse=True)

    def update(self, root, release, rebuild=False, jobs=2):
        target = detect(root)
        with self.lock('update'):
            for entry in self.candidates(target, release):
                if rebuild:
                    break
                try:
                    artifact = self.verified(entry, target, release)
                    validate_dependencies(artifact, target, root)
                    print(f'Cached: {entry.name}')
                    return
                except (Error, OSError, ValueError, KeyError) as e:
                    print(f'Ignoring invalid cache entry: {e}', file=sys.stderr)
            self.cache.mkdir(parents=True, exist_ok=True)
            # Failed builds stay in a clearly separate work directory for diagnosis.
            stage = Path(tempfile.mkdtemp(prefix='work-', dir=self.data))
            (stage / '.manager-owned').write_text('kando-kwin-manager:work-v1\n')
            artifact = stage / PLUGIN
            provenance = None
            if not rebuild:
                try:
                    provenance = official(target, release, artifact)
                    if provenance:
                        validate_dependencies(artifact, target, root)
                except Exception as e:
                    print(f'Official binary unavailable or rejected: {e}; compiling', file=sys.stderr)
                    provenance = None
            if provenance is None:
                provenance = build(target, release, artifact, jobs)
            validate_binary(artifact, target)
            validate_dependencies(artifact, target, root)
            # A deployment may have been updated while preparation was in progress.
            if detect(root) != target:
                raise Error('Target changed during preparation; rerun update')
            digest = sha(artifact)
            meta = dict(schema=1, target=target, release=release, sha256=digest,
                        provenance=provenance, created=int(time.time()))
            (stage / 'manifest.json').write_text(json.dumps(meta, indent=2) + '\n')
            final = self.cache / f'{target_key(target, release)}-{digest}'
            with self.lock('state'):
                if final.exists() or final.is_symlink():
                    try:
                        self.verified(final, target, release)
                    except (Error, OSError, ValueError, KeyError):
                        quarantine = self.data / f'quarantine-{final.name}-{time.time_ns()}'
                        final.rename(quarantine)
                        stage.rename(final)
                        print(f'Preserved corrupt entry at {quarantine}')
                    else:
                        shutil.rmtree(stage)
                else:
                    stage.rename(final)
            print(f'Prepared: {final.name}')

    def managed(self):
        if not self.plugin.is_symlink():
            return False
        target = self.plugin.resolve()
        return (target.name == PLUGIN and target.parent.parent == self.cache.resolve()
                and re.fullmatch(r'[0-9a-f]{64}-[0-9a-f]{64}', target.parent.name) is not None)

    def deactivate(self):
        if self.managed():
            self.plugin.unlink()
            print('Removed incompatible managed link; Kando may use its built-in fallback')
        elif self.plugin.exists() or self.plugin.is_symlink():
            raise Error(f'Unmanaged plugin left untouched: {self.plugin}')

    def activate(self, release):
        # No network, Podman, compilation, or systemd/DBus calls on this path.
        with self.lock('state'):
            try:
                target = detect()
                selected = None
                for entry in self.candidates(target, release):
                    try:
                        artifact = self.verified(entry, target, release)
                        validate_dependencies(artifact, target)
                        selected = artifact
                        break
                    except (Error, OSError, ValueError, KeyError) as e:
                        print(f'Rejected cached artifact: {e}', file=sys.stderr)
                if selected is None:
                    self.deactivate()
                    print('No compatible cached plugin; run update outside login')
                    return
                if (self.plugin.exists() or self.plugin.is_symlink()) and not self.managed():
                    raise Error(f'Refusing to replace unmanaged plugin: {self.plugin}')
                self.plugin.parent.mkdir(parents=True, exist_ok=True)
                temp = self.plugin.parent / ('.kando-link-' + str(os.getpid()))
                try:
                    temp.symlink_to(selected)
                    os.replace(temp, self.plugin)
                finally:
                    temp.unlink(missing_ok=True)
                print(f'Activated for next KWin start: {selected.parent.name}')
            except (Error, OSError, ValueError, KeyError):
                self.deactivate()
                raise

    def clean(self, keep, apply):
        with self.lock('update'), self.lock('state'):
            entries = sorted(self.entries(), key=lambda p: p.stat().st_mtime, reverse=True)
            active = self.plugin.resolve() if self.plugin.is_symlink() else None
            retained = set(entries[:keep])
            # Protect every artifact compatible with booted and verifiable staged targets.
            targets = [detect()]
            try:
                staged = discover_staged()
                if staged:
                    targets.append(detect(staged))
            except (Error, OSError, ValueError) as e:
                raise Error(f'Cannot safely clean while staged detection is unavailable: {e}') from e
            for entry in entries:
                meta = json.loads((entry / 'manifest.json').read_text())
                if entry in retained or entry / PLUGIN == active or meta['target'] in targets:
                    continue
                print(('Removing: ' if apply else 'Would remove: ') + entry.name)
                if apply:
                    shutil.rmtree(entry)


VERSION = '0.2.0'
UNIT = 'kando-kwin-manager.service'
APP = 'menu.kando.Kando'
OWNER = '# Managed by kando-kwin-manager\n'


def attempt(args, default=None):
    try:
        return run(args, timeout=10)
    except Error:
        return default


def bus(method, *args):
    return ['busctl', '--user', 'call', 'org.kde.KWin', '/Effects',
            'org.kde.kwin.Effects', method, *args]


def check_releases():
    """Report new releases; compilation remains pinned to reviewed source commits."""
    try:
        latest = json.loads(fetch(f'https://api.github.com/repos/{UPSTREAM}/releases/latest'))
        tag = latest['tag_name']
        if tag not in COMMITS:
            print(f'Upstream {tag} is available; this manager supports {RELEASE}. '
                  'Upgrade the manager for reviewed support of newer plugin releases.')
        else:
            print(f'Upstream supported release: {tag}')
    except (OSError, ValueError, KeyError, Error) as e:
        print(f'Upstream release check unavailable: {e}; using pinned {RELEASE}', file=sys.stderr)


def prepare(manager, release, roots, rebuild=False, jobs=2):
    errors = []
    for root in roots:
        try:
            manager.update(root, release, rebuild, jobs)
        except (Error, OSError, ValueError) as e:
            errors.append(f'{root}: {e}')
    return errors


def integration_paths(config):
    return {
        'environment': config / 'environment.d/90-kando-kwin-manager.conf',
        'service': config / 'systemd/user' / UNIT,
        'topgrade': config / 'topgrade.d/kando-kwin-manager.toml',
    }


class Integration:
    """Opt-in desktop configuration; independent of ujust and image builders."""
    def __init__(self, manager, config=None, executable=None):
        self.manager = manager
        self.config = (config or Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config')))).absolute()
        self.executable = (executable or Path(__file__)).resolve()
        self.paths = integration_paths(self.config)
        self.state_path = manager.data / 'integration.json'

    def state(self):
        if self.state_path.is_symlink():
            raise Error('Integration ownership state must not be a symlink')
        if self.state_path.exists():
            return json.loads(self.state_path.read_text())
        return {'schema': 1, 'files': {}, 'effect': False, 'service': False}

    def save(self, state):
        self.manager.data.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix='.integration-', dir=self.manager.data)
        temp = Path(name)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(state, stream, indent=2)
                stream.write('\n')
            os.replace(temp, self.state_path)
        finally:
            temp.unlink(missing_ok=True)

    def contents(self, release):
        import shlex
        args = [str(self.executable), '--data-dir', str(self.manager.data),
                '--plugin-path', str(self.manager.plugin), '--release', release]
        def unit_quote(value):
            return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'
        service = (OWNER + '[Unit]\nDescription=Select a cached Kando KWin plugin (offline)\n'
                   'Before=plasma-kwin_wayland.service\n\n[Service]\nType=oneshot\n'
                   'ExecStart=:' + ' '.join(unit_quote(x) for x in args + ['activate']) +
                   '\nTimeoutStartSec=15s\n\n[Install]\nWantedBy=plasma-kwin_wayland.service\n')
        # A separate file extends earlier assignments and never edits another file.
        if tuple(self.manager.plugin.parts[-4:]) != ('kwin', 'effects', 'plugins', PLUGIN):
            raise Error('Setup requires the standard kwin/effects/plugins/kandointegration.so layout')
        plugin_root = str(self.manager.plugin.parents[3])
        if re.search(r'''[\s"'$#\\]''', plugin_root):
            raise Error('Setup plugin search path contains unsupported environment.d characters')
        environment = OWNER + 'QT_PLUGIN_PATH=' + plugin_root + ':${QT_PLUGIN_PATH:-/usr/lib64/qt6/plugins}\n'
        topgrade = OWNER + '[post_commands]\n"Kando KWin integration" = ' + json.dumps(shlex.join(args + ['update'])) + '\n'
        return {'environment': environment, 'service': service, 'topgrade': topgrade}

    def preflight(self, state, contents):
        for key, path in self.paths.items():
            if path.is_symlink():
                raise Error(f'Refusing symlink configuration: {path}')
            if path.exists() and state['files'].get(str(path)) != sha(path):
                raise Error(f'Unmanaged or modified configuration left untouched: {path}')
        if (self.manager.plugin.exists() or self.manager.plugin.is_symlink()) and not self.manager.managed():
            raise Error(f'Back up the existing unmanaged plugin outside Qt search paths first: {self.manager.plugin}')
        # Confirm session support before installing software or writing configuration.
        if attempt(['systemctl', '--user', 'show', 'plasma-kwin_wayland.service', '--property=LoadState', '--value']) != 'loaded':
            raise Error('This setup requires the Plasma Wayland systemd user service')
        for tool in ('flatpak', 'kwriteconfig6', 'kreadconfig6', 'topgrade'):
            if not shutil.which(tool):
                raise Error(f'Required setup tool unavailable: {tool}; no host packages will be installed')

    def setup(self, release):
        with self.manager.lock('integration'):
            state = self.state()
            contents = self.contents(release)
            self.preflight(state, contents)
            current = detect()
            print(f'Installed KWin: {current["packages"]["kwin-libs"]["version"]}')
            if attempt(['flatpak', 'info', APP]) is None:
                run(['flatpak', 'remote-add', '--user', '--if-not-exists', 'flathub',
                     'https://flathub.org/repo/flathub.flatpakrepo'], timeout=120)
                run(['flatpak', 'install', '--user', '--noninteractive', '-y', 'flathub', APP], timeout=1800)
            roots = [Path('/')]
            errors = []
            try:
                staged = discover_staged()
                if staged:
                    roots.append(staged)
            except (Error, OSError, ValueError) as e:
                errors.append(f'Staged deployment unverified: {e}')
            check_releases()
            errors.extend(prepare(self.manager, release, roots))
            # Record ownership before each mutation so an interrupted setup can resume.
            for key, path in self.paths.items():
                state['files'][str(path)] = hashlib.sha256(contents[key].encode()).hexdigest()
                self.save(state)
                path.parent.mkdir(parents=True, exist_ok=True)
                if not path.exists():
                    with path.open('x') as stream:
                        stream.write(contents[key])
                elif path.read_text() != contents[key]:
                    # Preflight already verified that the old contents are ours.
                    fd, name = tempfile.mkstemp(prefix='.kando-', dir=path.parent)
                    temp = Path(name)
                    try:
                        with os.fdopen(fd, 'w') as stream:
                            stream.write(contents[key])
                        os.replace(temp, path)
                    finally:
                        temp.unlink(missing_ok=True)
            state['effect'] = True
            self.save(state)
            run(['kwriteconfig6', '--file', 'kwinrc', '--group', 'Plugins', '--key',
                 'kandointegrationEnabled', '--type', 'bool', 'true'])
            self.manager.activate(release)
            run(['systemctl', '--user', 'daemon-reload'])
            state['service'] = True
            self.save(state)
            run(['systemctl', '--user', 'enable', UNIT])
            print('Setup configured. Log out and back in so KWin inherits the plugin path and loads the effect. '
                  'Restart Kando after login. No compilation runs during login.')
            if errors:
                raise Error('Setup configured with native fallback; preparation incomplete:\n' + '\n'.join(errors))

    def remove(self, purge=False, purge_builds=False):
        with self.manager.lock('integration'):
            state = self.state()
            if not self.state_path.exists():
                print('No manager-owned setup found; nothing changed')
                return
            service_path = self.paths['service']
            service_owned = (not service_path.is_symlink() and service_path.is_file()
                             and state['files'].get(str(service_path)) == sha(service_path))
            if state.get('service') and service_owned:
                run(['systemctl', '--user', 'disable', '--now', UNIT])
                state['service'] = False
                self.save(state)
            if state.get('effect'):
                run(['kwriteconfig6', '--file', 'kwinrc', '--group', 'Plugins', '--key',
                     'kandointegrationEnabled', '--type', 'bool', 'false'])
                # Only unload this effect; absence of KWin/session bus is harmless.
                attempt(bus('unloadEffect', 's', 'kandointegration'))
                state['effect'] = False
                self.save(state)
            with self.manager.lock('state'):
                if self.manager.managed():
                    self.manager.plugin.unlink()
            preserved = []
            for filename, digest in list(state['files'].items()):
                path = Path(filename)
                if path not in self.paths.values():
                    preserved.append(filename)
                    continue
                if not path.exists() and not path.is_symlink():
                    del state['files'][filename]
                elif not path.is_symlink() and path.is_file() and sha(path) == digest:
                    path.unlink()
                    del state['files'][filename]
                else:
                    preserved.append(filename)
            self.save(state)
            run(['systemctl', '--user', 'daemon-reload'])
            if purge:
                if preserved:
                    raise Error('Configuration was edited; cache retained because activation may still be configured')
                with self.manager.lock('update'), self.manager.lock('state'):
                    for entry in self.manager.entries():
                        meta = json.loads((entry / 'manifest.json').read_text())
                        self.manager.verified(entry, meta['target'], meta['release'])
                        shutil.rmtree(entry)
                print('Removed verified cached plugin binaries. Failed build work directories are retained for review.')
            if purge_builds:
                if preserved:
                    raise Error('Configuration was edited; build cleanup deferred')
                with self.manager.lock('update'):
                    label = 'io.github.zany130.kando-kwin-manager=' + hashlib.sha256(str(self.manager.data).encode()).hexdigest()
                    containers = run(['podman', 'ps', '-a', '--filter', 'label=' + label, '--format', '{{.ID}}'])
                    for cid in containers.splitlines():
                        if not re.fullmatch(r'[0-9a-f]{12,64}', cid):
                            raise Error('Unexpected container ID')
                        run(['podman', 'rm', '--force', cid])
                    for directory in self.manager.data.glob('work-*'):
                        marker = directory / '.manager-owned'
                        if (not directory.is_symlink() and marker.is_file() and not marker.is_symlink()
                                and marker.read_text() == 'kando-kwin-manager:work-v1\n'):
                            shutil.rmtree(directory)
            if not state['files'] and not state.get('service'):
                self.state_path.unlink()
            if preserved:
                print('Preserved modified files; review manually: ' + ', '.join(preserved))
            print('Kando, its menus, Flatpak remotes and unrelated settings were preserved. '
                  'Log out/in and restart Kando to use its fallback. '
                  'Build containers use --rm; cleanup never removes shared containers or images.')

    def status(self, release):
        current = detect()
        result = dict(manager_version=VERSION, booted=current, plugin_path=str(self.manager.plugin),
                      managed=self.manager.managed(),
                      kando_version=attempt(['flatpak', 'info', '--show-version', APP], 'not installed or unavailable'),
                      kwin_running_version=attempt(['kwin_wayland', '--version'], 'unavailable'),
                      effect_loaded=attempt(bus('isEffectLoaded', 's', 'kandointegration'), 'unknown'),
                      activation_service=attempt(['systemctl', '--user', 'is-enabled', UNIT], 'disabled or unavailable'))
        # kwin --version describes the installed executable, not an already running process.
        result['kwin_executable_version'] = result.pop('kwin_running_version')
        try:
            root = discover_staged()
            result['staged'] = detect(root) if root else None
        except (Error, OSError, ValueError) as e:
            result['staged_error'] = str(e)
        result['native_interface_present'] = attempt([
            'busctl', '--user', 'call', 'org.freedesktop.DBus', '/org/freedesktop/DBus',
            'org.freedesktop.DBus', 'NameHasOwner', 's', 'menu.kando.KWinIntegration'], 'unknown')
        result['selected_artifact'] = None
        result['selected_abi_compatible'] = False
        if self.manager.plugin.is_symlink():
            result['selected_artifact'] = str(self.manager.plugin.resolve())
        if self.manager.managed():
            try:
                artifact = self.manager.plugin.resolve()
                meta = json.loads((artifact.parent / 'manifest.json').read_text())
                self.manager.verified(artifact.parent, current, meta['release'])
                validate_dependencies(artifact, current)
                result['selected_plugin_release'] = meta['release']
                result['selected_kwin_version'] = meta['target']['packages']['kwin-libs']['version']
                result['selected_abi_compatible'] = True
            except (Error, OSError, ValueError, KeyError) as e:
                result['selected_error'] = str(e)
        elif self.manager.plugin.exists():
            try:
                validate_binary(self.manager.plugin, current)
                validate_dependencies(self.manager.plugin, current)
                result['selected_abi_compatible'] = True
                result['selected_plugin_release'] = 'unmanaged; release unknown'
            except (Error, OSError, ValueError) as e:
                result['selected_error'] = str(e)
        result['cached'] = []
        for entry in self.manager.entries():
            try:
                meta = json.loads((entry / 'manifest.json').read_text())
                result['cached'].append(dict(id=entry.name, release=meta['release'],
                    kwin=meta['target']['packages']['kwin-libs']['version']))
            except (OSError, ValueError, KeyError) as e:
                result['cached'].append(dict(id=entry.name, error=str(e)))
        state = self.state()
        path = self.paths['topgrade']
        result['topgrade_configured'] = (not path.is_symlink() and path.is_file()
            and state['files'].get(str(path)) == sha(path))
        result['note'] = 'Selected on-disk artifact is for next KWin start; loaded in-memory version cannot be inferred from this link.'
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', action='version', version=VERSION)
    parser.add_argument('--data-dir', type=Path, default=Path(os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local/share'))) / 'kando-kwin-manager')
    parser.add_argument('--plugin-path', type=Path, default=Path.home() / '.local/lib64/qt6/plugins/kwin/effects/plugins' / PLUGIN)
    parser.add_argument('--release', choices=COMMITS, default=RELEASE)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('update', 'rebuild'):
        p = commands.add_parser(name)
        group = p.add_mutually_exclusive_group()
        group.add_argument('--target-root', type=Path, help='Explicit mounted Fedora deployment; prepare only')
        group.add_argument('--booted-only', action='store_true')
        p.add_argument('--jobs', type=int, default=2, choices=range(1, 65), metavar='1..64')
    commands.add_parser('setup')
    remove = commands.add_parser('remove')
    remove.add_argument('--purge-cache', action='store_true')
    remove.add_argument('--purge-builds', action='store_true')
    remove.add_argument('--yes', action='store_true', help='Keep cache without prompting unless --purge-cache is set')
    commands.add_parser('activate')
    commands.add_parser('status')
    commands.add_parser('list')
    p = commands.add_parser('clean')
    p.add_argument('--keep', type=int, default=4)
    p.add_argument('--apply', action='store_true', help='Without this flag, only preview')
    args = parser.parse_args(argv)
    manager = Manager(args.data_dir, args.plugin_path)
    try:
        if os.geteuid() == 0:
            raise Error('Run as your normal desktop user, never as root')
        if args.command == 'setup':
            Integration(manager).setup(args.release)
        elif args.command == 'remove':
            purge = args.purge_cache
            if not purge and not args.yes and sys.stdin.isatty():
                purge = input('Also remove verified cached plugin binaries? [y/N] ').strip().lower() == 'y'
            purge_builds = args.purge_builds
            if not purge_builds and not args.yes and sys.stdin.isatty():
                purge_builds = input('Also remove manager-owned build containers and temporary build files? [y/N] ').strip().lower() == 'y'
            Integration(manager).remove(purge, purge_builds)
        elif args.command in ('update', 'rebuild'):
            check_releases()
            roots = [args.target_root or Path('/')]
            staged_error = None
            if not args.target_root and not args.booted_only:
                try:
                    staged = discover_staged()
                    if staged:
                        roots.append(staged)
                except (Error, OSError, ValueError) as e:
                    staged_error = e
                    print(f'Staged target unverified: {e}; preparing booted target only', file=sys.stderr)
            errors = []
            for root in roots:
                try:
                    manager.update(root, args.release, args.command == 'rebuild', args.jobs)
                except (Error, OSError, ValueError) as e:
                    errors.append(f'{root}: {e}')
            if staged_error or errors:
                raise Error('\n'.join(errors + ([f'Staged target not prepared: {staged_error}'] if staged_error else [])))
        elif args.command == 'activate':
            manager.activate(args.release)
        elif args.command == 'list':
            for entry in manager.entries():
                meta = json.loads((entry / 'manifest.json').read_text())
                print(json.dumps({'id': entry.name, **meta}))
        elif args.command == 'clean':
            if args.keep < 1:
                raise Error('--keep must be at least 1')
            manager.clean(args.keep, args.apply)
        else:
            print(json.dumps(Integration(manager).status(args.release), indent=2))
        return 0
    except (Error, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
        print(f'Error: {e}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
