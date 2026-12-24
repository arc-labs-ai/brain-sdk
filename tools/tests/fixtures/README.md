# Pinned brain-protocol source fixture

`pinned-brain-protocol.zip` contains the regular files from
`crates/brain-protocol/src` in `brain-db` at commit
`ba0fe0794162d4ec657d50c039c32595ea2579b7`. Each member preserves the source
bytes under `pinned-brain-protocol/`. Members are sorted by name and use the
fixed timestamp `1980-01-01 00:00:00`.

This fixture and the frozen manifests in `tools/protocol-manifest/tests/fixtures/wire/`
pin the engine parser regression cases independently of `conformance/SOURCE.txt`.
Run this command from the work-tree root to reproduce the fixture.

```sh
python3 -B - <<'PY'
import io
import os
import stat
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path

pin = "ba0fe0794162d4ec657d50c039c32595ea2579b7"
source = "crates/brain-protocol/src"
destination = Path("brain-sdk/tools/tests/fixtures/pinned-brain-protocol.zip")
scratch = Path(".work/scratchpad/write-throughput/codex-ask-proto-sdk")

archive = subprocess.check_output(["git", "-C", "brain-db", "archive", pin, source])
scratch.mkdir(parents=True, exist_ok=True)
with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tree:
    with tempfile.TemporaryDirectory(dir=scratch) as staging:
        pending = Path(staging) / destination.name
        with zipfile.ZipFile(pending, mode="w") as fixture:
            for member in sorted(tree.getmembers(), key=lambda member: member.name):
                if not member.isfile():
                    continue
                relative = member.name[len(source) + 1:]
                entry = zipfile.ZipInfo(
                    f"pinned-brain-protocol/{relative}", (1980, 1, 1, 0, 0, 0)
                )
                entry.create_system = 3
                entry.external_attr = (stat.S_IFREG | 0o644) << 16
                with tree.extractfile(member) as contents:
                    fixture.writestr(entry, contents.read())
        os.chmod(pending, 0o644)
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(pending, destination)
PY
```
