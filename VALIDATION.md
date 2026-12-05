# Validation record

Tested on 2026-12-05 on a Bazzite Fedora 45 x86_64 desktop. All generated artifacts,
activation links and build logs used project-local temporary directories. The live
plugin, user environment, systemd configuration and OS installation were not changed.

## Executed successfully

- 34 standard-library unit/integration tests on host Python 3.15, plus byte compilation
  with warnings treated as errors and CLI help. CI separately tests supported Python
  versions 3.11, 3.13 and 3.14.
- Read-only detection: booted KWin `6.8.3-2.fc45`, staged KWin `6.8.4-1.fc45`, from
  their respective RPM databases and rpm-ostree deployment identities.
- Real rootless Podman build of pinned upstream `v0.4.2` for booted KWin 6.8.3,
  including fallback from current Fedora repositories to signed Fedora Koji RPMs.
- Real rootless Podman build for staged KWin 6.8.4 using available Fedora packages.
- Exact development/runtime RPM version checks inside both builds. Qt base
  `6.11.2-3.fc45`, KCoreAddons `6.32.0-1.fc45`.
- Architecture, Qt metadata and embedded KWin IID checks against both targets.
- Dependency/version resolution using each target's loader. The staged check redirects
  absolute library runpaths to verified counterparts inside the staged root and
  rejects any dependency still resolved outside it.
- `ldd -r` on the booted-target build: no missing libraries or undefined symbols.
- Repeated `update`: reused both valid cache entries without another build.
- Real `activate`: selected the booted artifact into a project-local test link.
- Real `clean` preview: retained current and staged entries, deleted nothing.
- Downloaded the actual official Fedora 45/KWin 6.8.2 asset using the authenticated
  GitHub CLI after the anonymous API hit its rate limit. Fed the retrieved API metadata
  and archive bytes through the manager's digest/archive/ELF checks: accepted for
  6.8.2, rejected for booted 6.8.3.
- `systemd-analyze --user verify` passed for the example unit with only its executable
  path redirected to the project checkout. It emitted unrelated existing user
  environment warnings and restricted-execution socket warnings; no unit errors.
- Read-only native D-Bus presence query succeeded for the user's existing installation.
  This is **not** evidence that the newly built artifacts were loaded in KWin.

Artifact SHA-256 values:

- KWin 6.8.3: `ddef980f6ba1f51283b7ff0b1829d0c7a6579de3b359949920c9bbcccbec511b`
- KWin 6.8.4: `187764e45387c39a56d0bc25d0764f68e72a0871c0c33c6c4d5e1af159d78435`
- Official 6.8.2 archive: `6c8c0ca1898651f697efbca7668f0d3dfe8f4c1d30a7713440a84d8283e42b63`

## Deliberately not performed

- Installation into the user's live plugin path, effect load/unload, Kando restart,
  logout, reboot or systemd hook enablement.
- A live login proving activation precedes KWin; static unit validation is not proof
  of session ordering on every Plasma configuration.
- Boot into the staged deployment or a real OS rollback; selection/rollback behavior
  is covered with mocked targets and a real booted-target temporary link.
- ARM64 builds, Fedora versions other than 45, alternative session launchers, X11,
  inaccessible staged deployments or an independently implemented bootc-only route.
- Full unversioned C++ symbol resolution against the staged compositor or an actual
  load of either new artifact into a running compositor.

The first real attempts exposed Fedora 45's relocated signing keys, unsigned plain
Koji RPMs, excessive container capability removal and absolute staged library runpaths.
Those were corrected rather than bypassing package signatures or host modifications.

## Suggested opt-in live acceptance check

After reviewing installation instructions, back up any manual plugin, configure the
user path and optional login unit, then log out/in. Inspect the service journal and
KWin's D-Bus interface. Reboot into the prepared deployment and repeat, followed by a
rollback if desired. Verify fallback separately with no compatible managed cache entry.
Do not remove or restart a plugin during unsaved desktop work to run these checks.

## v0.2.0 integration validation

- 44 tests pass, including mocked setup, repeated setup, Flatpak scope, ownership
  conflicts, edited-file preservation, removal, labeled-build cleanup and status.
- Generated service passed `systemd-analyze --user verify` without installation.
- The real systemd environment generator, pointed at a temporary configuration,
  preserved an existing `/existing/plugins` path while adding the user plugin root.
- Read-only introspection confirmed KWin's `isEffectLoaded` and `unloadEffect` APIs;
  installed Topgrade reports 17.17.0.
- Setup, Flatpak installation, effect changes and removal were tested with mocked
  commands and temporary directories, not executed against the live desktop.
- Source preparation and rollback validation from the original implementation remain
  applicable; this release does not change the pinned plugin source or ABI policy.
