# kando-kwin-manager

Prepare and select user-local [Kando KWin integration](https://github.com/kando-menu/kwin-integration)
plugins on Fedora Atomic KDE desktops, including Bazzite. No OS image changes,
RPM layering, host package installation, or compilation at login.

**Early release.** Preparation and activation are separate. Nothing installs itself,
changes Plasma settings, restarts KWin, or loads/unloads an effect in a running session.
Only the optional setup commands below change user configuration.

## Requirements

- Fedora-based KDE Wayland, native x86_64 or aarch64, Python 3.11+, RPM and glibc loader.
- Existing rootless Podman for source builds; network access during preparation only.
- `rpm-ostree` and readable deployment RPM databases for automatic staged preparation.
- A Plasma session managed by `plasma-kwin_wayland.service` for the optional login hook.

No Python packages are required. Run on the host to inspect the host, not inside a
Distrobox. Builds use disposable rootless Fedora containers with only a fresh output
directory mounted. The existing `fedora` Distrobox is not changed. If requirements are
missing, arrange them separately; this project never installs host dependencies.

## Opt-in desktop setup (v0.2.0)

After installing the manager executable, run as your normal desktop user:

```sh
kando-kwin-manager setup
kando-kwin-manager status
kando-kwin-manager update
kando-kwin-manager remove
```

`setup` installs the Kando Flatpak in user scope only when no installation is found.
It prepares the booted and staged targets, enables the Kando effect in `kwinrc`, and
creates separate owned files under `environment.d`, `systemd/user`, and `topgrade.d`.
It enables offline selection before the Plasma Wayland service. **Log out/in** to
apply the search path and load the plugin, then restart Kando. It never restarts your
compositor. Preparation failures are reported with a nonzero exit while leaving
fallback and automatic preparation configured for a later retry.

Setup requires existing Flatpak, KDE configuration tools, Topgrade, and the Plasma
Wayland systemd service. It never installs host packages. Existing unmanaged plugin
files or conflicting configuration files are refused before changes; back up a manual
plugin outside Qt's search paths first. Repeated setup is safe. Environment paths
from earlier files are extended, not replaced; a later user environment assignment
can still override the result. The user remains in control of that ordering.

`remove` disables the effect and the unedited owned activation unit, removes owned
configuration and the managed plugin link, and offers to purge caches and build
leftovers. For scripts, use `remove --yes` to keep caches, or explicitly add
`--purge-cache` and/or `--purge-builds`. Edited configuration files are preserved and
reported for manual review. Kando itself, menus, Flatpak remotes, shared Podman images,
and unrelated settings remain. Build cleanup only selects containers labeled for
this data directory and marked temporary build directories; it never prunes Podman.

Topgrade runs preparation when your normal update workflow runs Topgrade. No extra
timer, background service or login build is installed. Systems that never invoke
`setup` have no runtime activity from this manager.

`update` checks upstream's latest release and reports newer unsupported releases.
For safety, binary selection and compilation still use the reviewed plugin release
pinned by the manager. Update the manager to gain support for newer plugin releases;
it never silently compiles an unreviewed tag.

Release archives contain only the executable and MIT license, with a SHA-256 sidecar.
Distributions can install the executable in `/usr/bin` and leave all setup opt-in.
Generate the release with `python3 scripts/package-release.py <output-directory>`.
No native plugin or build dependencies are included in the archive.

## Install (explicit opt-in)

Clone this repository, review the code, then copy the single Python program:

```sh
install -Dm755 kando_kwin_manager.py ~/.local/bin/kando-kwin-manager
~/.local/bin/kando-kwin-manager status
~/.local/bin/kando-kwin-manager update
```

`update` prepares the booted and verified staged targets. It does **not** activate.
Failure to verify the staged target still permits booted preparation but exits nonzero
and reports that staged preparation is incomplete. Use `update --booted-only` to
explicitly choose only the booted system.

### Plugin discovery and first activation

Qt needs the user plugin root in the environment inherited by KWin. Inspect existing
`~/.config/environment.d/` configuration first. If your setup already contains the
following, do not add it again. Otherwise add this to a user environment file:

```ini
QT_PLUGIN_PATH=${HOME}/.local/lib64/qt6/plugins:/usr/lib64/qt6/plugins
```

Log out and back in for environment changes to reach KWin. Check the environment of
the actual compositor if discovery fails; changing a terminal's environment is not
enough. Preserve any other existing plugin paths you require.

The activation destination is:
`~/.local/lib64/qt6/plugins/kwin/effects/plugins/kandointegration.so`.
If a manually installed file or unrelated symlink already exists there, activation
**refuses to replace it**. Move it to a backup outside Qt's plugin search directories
only after reviewing it. The manager never adopts or removes an unmanaged plugin.

```sh
~/.local/bin/kando-kwin-manager activate
```

This atomically changes one symlink for the **next KWin start**. It does not replace
code already loaded in the compositor. Log out/in, then check:

```sh
busctl --user call org.freedesktop.DBus /org/freedesktop/DBus \
  org.freedesktop.DBus NameHasOwner s menu.kando.KWinIntegration
```

Expected: `b true`. If necessary, enable Kando KWin Integration in Plasma's Desktop
Effects settings. Restart Kando to reconnect. Do not restart the compositor during
unsaved work.

### Optional offline login selection

First confirm your session actually uses the unit:

```sh
systemctl --user cat plasma-kwin_wayland.service
```

If it exists and manages your session, install and enable the example:

```sh
install -Dm644 examples/kando-kwin-manager.service \
  ~/.config/systemd/user/kando-kwin-manager.service
systemctl --user daemon-reload
systemctl --user enable kando-kwin-manager.service
```

Do not use `--now` as a substitute for testing the next login. The unit is wanted by,
and ordered before, KWin. It is not a required dependency: failure does not prevent
KWin starting. It runs only `activate`, with a 15-second deadline. No network or
build occurs. No `RemainAfterExit` is used, so a later compositor start can select
again. Custom Plasma session launchers, X11 and non-systemd sessions are not covered;
use an explicit pre-session hook only after verifying its ordering yourself.

### Topgrade

Merge [examples/topgrade.toml](examples/topgrade.toml) into your existing configuration:

```toml
[post_commands]
"Prepare Kando KWin integration" = "~/.local/bin/kando-kwin-manager update"
```

This prepares cache entries after updates without changing the active plugin. Login
selects the matching entry after reboot, including when rolling back.

## Commands

- `update`: reuse a verified cache entry, try an exact official asset, otherwise build.
- `rebuild`: force compilation; keep older artifact contents available.
- `activate`: offline selection for the booted RPM fingerprint. If none validates,
  remove only this manager's symlink, allowing Kando's fallback at next session start.
- `status`: print booted/staged package fingerprints, link ownership, cache count and native D-Bus presence.
- `list`: print cache IDs and provenance as JSON lines.
- `clean`: preview removal; `clean --apply --keep 4` removes older entries while
  protecting active, booted and staged artifacts. Refuses cleanup if staged detection
  cannot be verified. Other rollback versions beyond retention can be removed: review
  the preview. Failed `work-*` build directories are deliberately not cleaned automatically.

Global options go **before** the command: `--data-dir`, `--plugin-path`, `--release`.
The cache defaults to `$XDG_DATA_HOME/kando-kwin-manager` (normally
`~/.local/share/kando-kwin-manager`). Nondefault directories must also be supplied in
any custom login service. `--jobs 2` is the default build parallelism.

Only upstream release `v0.4.2` is currently supported, with source pinned to commit
`d591452d759225d6b39504c295de246e8c192b5d`. Adding another release requires reviewing
and updating the source pin. There is no unreviewed automatic upgrade to latest code.

## Target detection and compatibility

The cache fingerprint includes Fedora release, native architecture, plugin release,
and exact epoch/version/release/architecture/source-RPM information for KWin libraries
and common files, Qt base and GUI, KCoreAddons, glibc and libstdc++. Artifacts also have
content SHA-256 IDs, so different rebuilds never overwrite an earlier binary.

Automatic staged detection reads `rpm-ostree status --json`, requires exactly one
booted deployment and at most one explicitly staged deployment, validates its
OS name/checksum/serial, then queries that deployment's actual RPM database at
`/sysroot/ostree/deploy/<osname>/deploy/<checksum>.<serial>/usr/lib/sysimage/rpm`.
It never uses array position, cached-update hints or a mutable image tag to infer RPMs.

`bootc status --format=json` describes deployments but does not provide the exact RPM
inventory. On the tested host it also requires root. We deliberately do not escalate
or claim independent bootc-only discovery. Bootc systems using the OSTree backend can
use the verified rpm-ostree route above. If that is unavailable, an already mounted,
trusted deployment can be selected explicitly:

```sh
kando-kwin-manager update --target-root /path/to/mounted/deployment
```

That command reads OS metadata and RPMs from the supplied root and only prepares an
artifact; it does not assert the root is the next boot target. If the root cannot be
read, use `update --booted-only` after booting the new system, then log out/in. Image
pulling/mounting, privileged deployment access, cross-compilation and guessed targets
are intentionally unsupported.

Official assets must have the exact Fedora/KWin/architecture filename and a matching
GitHub API SHA-256 digest. Optional `GH_TOKEN`/`GITHUB_TOKEN` can raise the API rate
limit; credentials go only to the GitHub API and authenticated redirects are refused.
Anonymous API failures fall back to compilation. The ELF architecture, Qt metadata
version/CPU baseline and embedded KWin factory IID are
checked independently; filenames alone are never evidence of compatibility. Missing
or rejected assets trigger a build, not relaxed validation.

The source build first requests exact RPM versions from Fedora repos, then tries
exact Fedora Koji **signed** URLs based on source RPM names and the Fedora key ID.
The plain Koji RPM paths may serve unsigned builds and are not used for installation. Fedora signature checks remain on,
including for Koji packages. Unsigned, missing or dependency-incompatible packages
fail the build. Exact core runtime and development versions are checked again after
the package transaction. No `--nogpgcheck`, host package installation or privileged
container is used. Build logs and the complete build RPM list are retained.

Before caching and again before activation, the target glibc loader checks shared
library availability and versioned symbols without executing plugin constructors.
For staged roots, resolved libraries must stay within that deployment. This does not
prove all unversioned C++ symbols or compositor behavior: exact RPM matching and IID
checks reduce risk, but only a real compositor load validates runtime integration.
This is not a universal ABI compatibility proof or a reproducible-build guarantee.

Kando 3.0.1's backend has a scripting fallback when the native D-Bus interface is
unavailable. It lacks features such as listing and focusing windows. The manager does
not implement or modify that fallback, restart Kando, or unload a currently loaded
plugin. Other manually/system-installed plugins are outside its control.

## Development and tests

```sh
python3 -m unittest discover -s tests -v
python3 -m compileall -q kando_kwin_manager.py tests
```

Use project-local test destinations to exercise preparation without installation:

```sh
python3 kando_kwin_manager.py \
  --data-dir "$PWD/work/cache" --plugin-path "$PWD/work/plugin/kandointegration.so" update
```

Tests cover malformed targets, wrong IID/architecture, digest checks, archive path
handling, corrupt caches, rollback selection, unmanaged files, dependency rejection,
locking, cleanup protection and partial staged failure. CI runs these tests on Python
3.11, 3.13 and 3.14; it does not represent a live Plasma session. See
[VALIDATION.md](VALIDATION.md) for actual local results and remaining checks.

## Uninstall

If you opted into the login service:

```sh
systemctl --user disable kando-kwin-manager.service
rm ~/.config/systemd/user/kando-kwin-manager.service
systemctl --user daemon-reload
```

Inspect `status` and `readlink` at the plugin destination. Remove that link only if it
points into this manager's artifact cache; preserve unrelated files. Remove
`~/.local/bin/kando-kwin-manager`, the manager's data directory if you no longer need
rollback artifacts, and only the Topgrade/environment entries you added for this
project. Do not remove shared Qt configuration needed by other applications.
Log out/in to stop using any plugin already loaded in memory. Keep your original
manual plugin backup until you decide whether to restore it.

## Security and attribution

See [SECURITY.md](SECURITY.md). This independent community manager is MIT licensed.
Kando's integration plugin is authored by Simon Schneegans and contributors; its
source code is MIT licensed, while upstream documentation has separate attribution
terms. This repository does not vendor the plugin or redistribute prebuilt binaries.
Upstream source retains its own license and copyright notices when fetched for builds.

Interface references consulted for this implementation:

- [Kando integration source and releases](https://github.com/kando-menu/kwin-integration/tree/v0.4.2)
- [Kando 3.0.1 native/fallback backend](https://github.com/kando-menu/kando/blob/v3.0.1/src/main/backends/linux/kde/wayland/backend.ts)
- [rpm-ostree administrator handbook](https://github.com/coreos/rpm-ostree/blob/main/docs/administrator-handbook.md)
- [bootc status documentation](https://github.com/bootc-dev/bootc/blob/main/docs/src/man/bootc-status.8.md)
- [systemd unit ordering and dependencies](https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html)
- [Topgrade post_commands example](https://github.com/topgrade-rs/topgrade/blob/main/config.example.toml)
