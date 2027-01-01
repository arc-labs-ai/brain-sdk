# Pinned brain-protocol source fixture

`pinned-brain-protocol.zip` contains the regular files from
`crates/brain-protocol/src` in `brain-db` at commit
`db633162385e10d4515faaa51a7db85bb0f71c70`. Each member preserves the source
bytes under `pinned-brain-protocol/`. Members are sorted by name and use the
fixed timestamp `1980-01-01 00:00:00`.

This fixture and the frozen manifests in `tools/protocol-manifest/tests/fixtures/wire/`
pin the engine parser regression cases independently of `conformance/SOURCE.txt`.
Run this command from the work-tree root to reproduce the `pinned-brain-protocol/`
members.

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

pin = "db633162385e10d4515faaa51a7db85bb0f71c70"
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

## Committed manifest sources

The archive also holds `crates/brain-protocol/src` and `crates/brain-core/src`
from `brain-db` at commit `677637bc3a87228d77839feaecfbb2584b547af5`, the commit
`conformance/SOURCE.txt` names. `test_pinned_manifest_bytes` regenerates
`conformance/protocol.json` from them, so they move with every protocol
refresh. Members are sorted by name, directories included, and use the fixed
timestamp `1980-01-01 00:00:00`. Run this from the SDK root, with `BRAIN` set to
a `brain-db` checkout holding `COMMIT`, to replace them:

```sh
BRAIN=../brain-db COMMIT=677637bc3a87228d77839feaecfbb2584b547af5 python3 -B - <<'PY'
import io
import os
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path

destination = Path("tools/tests/fixtures/pinned-brain-protocol.zip")
pending = destination.with_suffix(".pending")
archive = subprocess.check_output([
    "git", "-C", os.environ["BRAIN"], "archive", os.environ["COMMIT"],
    "crates/brain-protocol/src", "crates/brain-core/src",
])
with zipfile.ZipFile(destination) as source, zipfile.ZipFile(pending, "w") as fixture:
    for info in source.infolist():
        if info.filename.startswith("pinned-brain-protocol/"):
            fixture.writestr(info, source.read(info))
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tree:
        for member in sorted(tree.getmembers(), key=lambda member: member.name):
            if member.isdir():
                name, mode, data = member.name.rstrip("/") + "/", stat.S_IFDIR | 0o755, b""
            elif member.isfile():
                name, mode = member.name, stat.S_IFREG | 0o644
                data = tree.extractfile(member).read()
            else:
                continue
            entry = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = mode << 16
            fixture.writestr(entry, data)
os.chmod(pending, 0o644)
os.replace(pending, destination)
PY
```
