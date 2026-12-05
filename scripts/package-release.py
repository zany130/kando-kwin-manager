#!/usr/bin/env python3
"""Create a deterministic manager-only release archive and SHA-256 sidecar."""
import ast
import gzip
import hashlib
import io
from pathlib import Path
import sys
import tarfile

root = Path(__file__).resolve().parents[1]
version = next(ast.literal_eval(node.value) for node in ast.parse((root / 'kando_kwin_manager.py').read_text()).body
               if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'VERSION' for t in node.targets))
output = Path(sys.argv[1]) if len(sys.argv) == 2 else root / 'dist'
output.mkdir(parents=True, exist_ok=True)
archive = output / f'kando-kwin-manager-{version}.tar.gz'
with archive.open('xb') as stream, gzip.GzipFile(filename='', mode='wb', fileobj=stream, mtime=0) as compressed:
    with tarfile.open(fileobj=compressed, mode='w') as tar:
        for name, source in [('kando-kwin-manager', 'kando_kwin_manager.py'), ('LICENSE', 'LICENSE')]:
            data = (root / source).read_bytes()
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            entry.mode = 0o755 if name == 'kando-kwin-manager' else 0o644
            tar.addfile(entry, io.BytesIO(data))
digest = hashlib.sha256(archive.read_bytes()).hexdigest()
archive.with_suffix(archive.suffix + '.sha256').write_text(f'{digest}  {archive.name}\n')
print(f'{digest}  {archive}')
