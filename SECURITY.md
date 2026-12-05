# Security model

A native KWin plugin runs in your compositor and can observe or control your session.
Only use upstream releases and build inputs you trust. Rootless Podman reduces build
exposure but does not make malicious code safe. This manager mounts only a fresh build
output directory; it does not expose HOME, the host RPM database or user credentials to
the build container. Podman image/storage/network access is still required.

GitHub API asset digests detect transfer/content disagreement, not compromise of the
upstream account or GitHub. Sources are pinned to reviewed commits. Fedora repository
and direct Koji packages require signature verification. The Fedora base image is
resolved from the release tag at build time and its image ID is recorded; it is not a
pinned reproducible supply chain. The complete build package list is retained.

Manifests and cache hashes detect corruption, not a malicious process running as your
user: such a process can rewrite both files. Keep the cache and plugin directories
user-owned and inaccessible to other users. Never run this manager as root. A supplied
`--target-root` must be a trusted Fedora deployment because its loader will be executed
for dependency validation. Do not point it at an arbitrary untrusted extracted archive.

Activation checks architecture, exact KWin IID, tracked RPM versions and loader
resolution. It does not run constructors or prove all runtime behavior. Existing
unmanaged plugins are never replaced. A failed preparation never alters the active
link. Offline activation removes an incompatible managed link on a normal validation
failure; a killed process, inaccessible filesystem or broken login service can prevent
cleanup. KWin remains responsible for its own plugin validation.

Preparation, activation and cleanup use nonblocking advisory locks; activation never
waits for a network build. Artifacts are published by directory rename and selected
with atomic symlink replacement. Interrupted preparations are kept outside the valid
cache namespace. Cleanup is explicit and previews by default.

Report suspected vulnerabilities through GitHub's private vulnerability reporting if
available, or contact the repository owner privately. Do not post credentials or
exploit details in a public issue.
