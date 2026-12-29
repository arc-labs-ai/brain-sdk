"""Exercise the protocol CLI against staged SDK wire sources."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sdk_tools.protocol.gate import generate
from sdk_tools.protocol.refresh import generate_committed_manifest

from .support import SDK, cargo_target_dir


def _stage_gate(staged):
    for relative in (
        "tools/check",
        "conformance/SOURCE.txt",
        "conformance/protocol.json",
        "rust/src/assertion_values.rs",
        "rust/src/assertion_values/fact_field_path.rs",
        "rust/src/assertion_values/inspect_paging.rs",
        "python/src/brain_db_sdk/_assertion_receipt.py",
        "typescript/src/assertion-receipt.ts",
        "tools/protocol-manifest/Cargo.toml",
        "tools/protocol-manifest/Cargo.lock",
    ):
        destination = staged / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SDK / relative, destination)
    for relative in ("tools/sdk_tools", "tools/protocol-manifest/src"):
        shutil.copytree(SDK / relative, staged / relative)


def _run_gate(staged, *args, path=None, engine=None):
    env = {
        **os.environ,
        "CARGO_TARGET_DIR": str(cargo_target_dir()),
        "PATH": os.environ["PATH"] if path is None else str(path),
        "PYTHONUTF8": "1",
    }
    env.pop("BRAIN_REPO", None)
    if engine is not None:
        env["BRAIN_REPO"] = str(engine)
    return subprocess.run(
        [sys.executable, "-B", "tools/check", "protocol", *args],
        cwd=staged, capture_output=True, text=True, check=False, env=env,
    )


class ProtocolGateTests(unittest.TestCase):
    def test_gate_classifies_aliased_capped_list(self):
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            _stage_gate(staged)
            for relative in ("rust/src/wire", "python/src/brain_db_sdk/wire", "typescript/src/wire"):
                shutil.copytree(SDK / relative, staged / relative)
            result = _run_gate(staged)

        output = result.stdout + result.stderr
        self.assertNotIn("CheckedRow.sources: SHAPE", output)
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(result.stdout.count("discrepancies: 0"), 3, output)

    def test_manifest_includes_referenced_core_declarations_recursively(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory)
            protocol = archive / "crates/brain-protocol/src"
            core = archive / "crates/brain-core/src"
            protocol.mkdir(parents=True)
            core.mkdir(parents=True)
            (protocol / "lib.rs").write_text(
                "pub struct Response { pub value: Option<brain_core::External> }",
                encoding="utf-8",
            )
            (core / "lib.rs").write_text(
                "pub struct External { pub inner: Inner }\n"
                "pub struct Unrelated { pub count: usize }\n",
                encoding="utf-8",
            )
            (core / "inner.rs").write_text(
                "pub enum Inner { Linked(Box<External>), Empty }", encoding="utf-8",
            )
            status, generated = generate_committed_manifest(SDK, archive, generate)

        self.assertEqual(status, 0)
        manifest = json.loads(generated)
        self.assertEqual(manifest["unparsed"], [])
        self.assertEqual(set(manifest["structs"]), {"Response", "External"})
        self.assertEqual(set(manifest["enums"]), {"Inner"})
        self.assertEqual(manifest["structs"]["External"]["fields"][0]["type"], "Inner")
        self.assertEqual(manifest["enums"]["Inner"]["variants"][0]["payload"], "Box<External>")

    def test_manifest_skips_core_types_behind_tuple_member_codecs(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory)
            protocol = archive / "crates/brain-protocol/src"
            core = archive / "crates/brain-core/src"
            protocol.mkdir(parents=True)
            core.mkdir(parents=True)
            (protocol / "lib.rs").write_text(
                "pub enum Outcome {\n"
                '    Refused(#[serde(serialize_with = "to_view", deserialize_with = "from_view")] Encoded),\n'
                '    Mapped(#[serde(with = "MappedCodec")] Coded),\n'
                "    Plain(Linked),\n"
                "}\n",
                encoding="utf-8",
            )
            (core / "lib.rs").write_text(
                "pub struct Encoded { reason: u8, words: Words }\n"
                "pub struct Words(Box<str>);\n"
                "pub struct Coded { pub count: u8 }\n"
                "pub struct Linked { pub count: u8 }\n",
                encoding="utf-8",
            )
            status, generated = generate_committed_manifest(SDK, archive, generate)

        self.assertEqual(status, 0)
        manifest = json.loads(generated)
        self.assertEqual(manifest["unparsed"], [])
        self.assertEqual(set(manifest["structs"]), {"Linked"})

    def test_gate_rejects_malformed_nested_serde(self):
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            _stage_gate(staged)
            for relative in ("rust/src/wire", "python/src/brain_db_sdk/wire", "typescript/src/wire"):
                shutil.copytree(SDK / relative, staged / relative)

            clean = _run_gate(staged)
            self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
            self.assertEqual(clean.stdout.count("discrepancies: 0"), 3, clean.stdout)
            wire = staged / "rust/src/wire/types.rs"
            source = wire.read_bytes()
            marker = b"pub struct HelloCapabilities {"
            self.assertEqual(source.count(marker), 1)
            attribute = b'#[serde(rename_all(serialize = "camelCase" deserialize = "snake_case"))]'
            mutations = {
                "dto": source.replace(marker, attribute + b"\n" + marker, 1),
                "safe-extern": source + (
                    b'\nunsafe extern "C" { safe fn probe('
                    b'#[cfg_attr(any(), serde(rename = "x" default))] arg: u8); }\n'
                ),
            }
            for case, mutated_source in mutations.items():
                with self.subTest(case=case):
                    wire.write_bytes(mutated_source)
                    result = _run_gate(staged)
                    output = result.stdout + result.stderr
                    self.assertEqual(result.returncode, 1, output)
                    self.assertIn("error: Rust SDK manifest has unparsed declarations", result.stderr)
                    diagnostics = [
                        line for line in result.stderr.splitlines() if "Rust syntax error: " in line
                    ]
                    self.assertEqual(len(diagnostics), 1, output)
                    self.assertTrue(diagnostics[0].startswith("types.rs: Rust syntax error: "), output)
                    for heading in ("Rust SDK vs server", "Python vs Rust SDK", "TypeScript vs Rust SDK"):
                        self.assertNotIn(heading, output)

    def test_gate_rejects_incomplete_sdk_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            _stage_gate(staged)
            malformed = staged / "rust/src/wire/malformed.rs"
            malformed.parent.mkdir(parents=True)
            malformed.write_text('pub struct Leak {}\n#[serde(rename = "broken)]', encoding="utf-8")
            result = _run_gate(staged)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("error: Rust SDK manifest has unparsed declarations", result.stderr)
        self.assertIn("malformed.rs: Rust syntax error: ", result.stderr)
        for heading in ("Rust SDK vs server", "Python vs Rust SDK", "TypeScript vs Rust SDK"):
            self.assertNotIn(heading, result.stdout + result.stderr)
        for binding in ("python/src/", "typescript/src/"):
            self.assertNotIn(binding, result.stderr)



class ProtocolFailureTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.staged = Path(directory.name)
        _stage_gate(self.staged)
        self.manifest = self.staged / "conformance/protocol.json"
        self.bin = self.staged / "bin"
        self.bin.mkdir()

    def _stage_wire(self):
        for relative in ("rust/src/wire", "python/src/brain_db_sdk/wire", "typescript/src/wire"):
            shutil.copytree(SDK / relative, self.staged / relative)

    def _stub(self, name, script):
        executable = self.bin / name
        executable.write_text(f"#!{sys.executable}\n{script}\n", encoding="utf-8")
        executable.chmod(0o755)

    def _assert_preflight_failure(self, result, status, diagnostic):
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertIn("── Vendored protocol baseline", result.stdout)
        self.assertEqual(result.stdout.count("──"), 1, result.stdout)
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
        self.assertRegex(result.stderr, diagnostic)

    def _assert_remaining_reports(self, result, failed, cause):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        heads = [line for line in result.stdout.splitlines() if line.startswith("──")]
        self.assertEqual(len(heads), 4, result.stdout)
        for heading, prefix in zip(heads, (
            "── Vendored protocol baseline", "── Rust SDK vs server (commit:",
            "── Python vs Rust SDK", "── TypeScript vs Rust SDK",
        )):
            self.assertTrue(heading.startswith(prefix), heads)
        for step, report in (
            ("Rust", "SDK declares"),
            ("Python", "python: extracted"),
            ("TypeScript", "typescript: extracted"),
        ):
            if step == failed:
                self.assertNotIn(report, result.stdout)
            else:
                self.assertIn(report, result.stdout)
        self.assertEqual(result.stdout.count("discrepancies: 0"), 2, result.stdout)
        diagnostic, advice = result.stderr.split("\n", 1)
        self.assertTrue(diagnostic.startswith(f"protocol: {failed} comparison: "), diagnostic)
        self.assertIn(cause, diagnostic)
        self.assertTrue(advice.startswith("Protocol type drift detected"), advice)
        self.assertNotIn("Traceback", result.stderr)

    def test_invalid_binding_encoding_keeps_other_reports(self):
        self._stage_wire()
        for language, relative in (
            ("Python", "python/src/brain_db_sdk/wire/frame.py"),
            ("TypeScript", "typescript/src/wire/frame.ts"),
        ):
            with self.subTest(language=language):
                binding = self.staged / relative
                content = binding.read_bytes()
                binding.write_bytes(content + b"\xff")
                result = _run_gate(self.staged)
                binding.write_bytes(content)
                self._assert_remaining_reports(result, language, "invalid start byte")

    def test_blank_vendored_json_refused_before_comparisons(self):
        self.manifest.write_bytes(b"")
        result = _run_gate(self.staged, path=self.bin)
        self._assert_preflight_failure(result, 1, r"^protocol: conformance/protocol\.json: Expecting value:")

    def test_missing_structs_keeps_binding_reports(self):
        self._stage_wire()
        server = json.loads(self.manifest.read_bytes())
        del server["structs"]
        self.manifest.write_text(json.dumps(server), encoding="utf-8")
        result = _run_gate(self.staged)
        self._assert_remaining_reports(result, "Rust", "'structs'")

    def test_missing_cargo_reports_status_127(self):
        result = _run_gate(self.staged, path=self.bin)
        self._assert_preflight_failure(result, 127, r"^protocol: cargo not found\n$")

    def test_checkout_git_failure_preserves_cause(self):
        repo = self.staged / "stub-brain"
        repo.mkdir()
        source = self.staged / "conformance/SOURCE.txt"
        starting_manifest = self.manifest.read_bytes()
        starting_source = source.read_bytes()
        damaged = self.staged / "damaged-brain"
        (damaged / ".git").mkdir(parents=True)
        restricted = self.staged / "restricted"
        inaccessible = restricted / "brain"
        inaccessible.mkdir(parents=True)
        self.addCleanup(restricted.chmod, 0o755)
        restricted.chmod(0o000)
        invalid_config = "fatal: invalid checkout configuration"
        discovery_failure = "fatal: not a git repository (or any of the parent directories): .git"
        self._stub("git", f"""import sys
assert sys.argv[3:] == ["rev-parse", "--show-toplevel"], sys.argv
print({invalid_config!r} if sys.argv[2] == {str(repo)!r} else {discovery_failure!r}, file=sys.stderr)
sys.exit(128)
""")

        plain = self.staged / "plain"
        plain.mkdir()
        for mode, absence in (
            ("--strict-provenance", "no engine git checkout"),
            ("--refresh", "no git checkout"),
        ):
            for checkout, cause, refresh_status in (
                (repo, invalid_config, 128),
                (repo / "missing", None, 1),
                (plain, None, 1),
                (damaged, discovery_failure, 128),
                (inaccessible, "Permission denied", 1),
            ):
                with self.subTest(mode=mode, checkout=checkout.name):
                    if checkout == inaccessible and os.geteuid() == 0:
                        self.skipTest("root bypasses directory permissions")
                    result = _run_gate(self.staged, mode, path=self.bin, engine=checkout)
                    output = result.stdout + result.stderr
                    strict = mode == "--strict-provenance"
                    self.assertEqual(result.returncode, 2 if strict else refresh_status, output)
                    if strict:
                        self.assertTrue(result.stderr.startswith("error: --strict-provenance:"), output)
                    if cause is None:
                        self.assertIn(absence, result.stderr)
                        self.assertNotIn(invalid_config, result.stderr)
                        self.assertNotIn(discovery_failure, result.stderr)
                    else:
                        self.assertEqual(result.stderr.count(cause), 1, output)
                        self.assertNotIn("no git checkout", output)
                        self.assertNotIn("no engine git checkout", output)
                        if strict and refresh_status == 128:
                            self.assertIn("git exit 128", result.stderr)
                        if checkout == inaccessible:
                            context = "cannot inspect engine checkout" if strict else "protocol refresh: inspect checkout"
                            self.assertIn(context, result.stderr)
                    self.assertNotIn("verified:", output)
                    self.assertEqual(self.manifest.read_bytes(), starting_manifest)
                    self.assertEqual(source.read_bytes(), starting_source)

    def test_refresh_missing_provenance_keeps_starting_manifest(self):
        repo = self.staged / "stub-brain"
        (repo / "crates/brain-protocol/src").mkdir(parents=True)
        source = self.staged / "conformance/SOURCE.txt"
        source.unlink()
        starting = b'{"structs": {}, "enums": {}, "opcodes": {}, "unparsed": []}\n'
        generated = b'{"structs": {"New": {}}, "enums": {}, "opcodes": {}, "unparsed": []}\n'
        self.assertNotEqual(starting, generated)
        self.manifest.write_bytes(starting)

        # Deterministic dependencies model a clean checkout and known generator output.
        self._stub("git", """import sys
action = sys.argv[3]
if sys.argv[3:5] == ["rev-parse", "--show-toplevel"]:
    print(sys.argv[2])
elif action == "rev-parse":
    print("1fcd9d611632623b817b864d40f5f926f47c5de8")
elif action == "show":
    print("2026-12-09")
elif action not in ("status", "archive"):
    sys.exit(f"unexpected git action: {action}")
""")
        self._stub("tar", "import sys; sys.stdin.buffer.read()")
        self._stub("cargo", f"import sys; sys.stdout.buffer.write({generated!r})")

        result = _run_gate(self.staged, "--refresh", str(repo), path=self.bin)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "error: missing conformance/SOURCE.txt provenance\n")
        self.assertEqual(self.manifest.read_bytes(), starting)
        self.assertFalse(source.exists())


class StrictProvenanceTests(unittest.TestCase):
    """--strict-provenance recomputes the manifest digest and looks the commit up."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.staged = Path(directory.name) / "sdk"
        _stage_gate(self.staged)
        self.source = self.staged / "conformance/SOURCE.txt"
        self.engine = Path(directory.name) / "engine"
        self.engine.mkdir()
        git = shutil.which("git")
        self.assertIsNotNone(git, "git is required")
        for command in (
            ("init", "--quiet"),
            ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
             "commit", "--quiet", "--allow-empty", "-m", "engine"),
        ):
            subprocess.run([git, "-C", self.engine, *command], check=True)
        self.commit = subprocess.check_output(
            [git, "-C", self.engine, "rev-parse", "HEAD"], text=True,
        ).strip()
        # git alone on PATH: a run that passes provenance stops at the missing cargo.
        self.bin = self.staged / "bin"
        self.bin.mkdir()
        (self.bin / "git").symlink_to(git)
        self._record(commit=self.commit)

    def _record(self, **fields):
        text = self.source.read_text(encoding="utf-8")
        for key, value in fields.items():
            label = {"commit": "commit:", "digest": "protocol.json sha256:"}[key]
            lines = [line for line in text.splitlines() if not line.startswith(label)]
            if value is not None:
                lines.insert(1, f"{label} {value}")
            text = "\n".join(lines) + "\n"
        self.source.write_text(text, encoding="utf-8")

    def _strict(self, engine=None):
        return _run_gate(
            self.staged, "--strict-provenance", path=self.bin,
            engine=self.engine if engine is None else engine,
        )

    def _assert_refused(self, result, reason):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertTrue(result.stderr.startswith("error: --strict-provenance: "), result.stderr)
        self.assertIn(reason, result.stderr)
        self.assertNotIn("verified:", result.stdout)
        self.assertNotIn("Rust SDK vs server", result.stdout)

    def test_matching_digest_and_known_commit_pass_provenance(self):
        result = self._strict()
        self.assertIn(f"verified: conformance/protocol.json sha256 and commit {self.commit}", result.stdout)
        self.assertEqual(result.returncode, 127, result.stderr)
        self.assertEqual(result.stderr, "protocol: cargo not found\n")

    def test_zeroed_digest_is_refused(self):
        self._record(digest="0" * 64)
        self._assert_refused(self._strict(), f"but SOURCE.txt records {'0' * 64}")

    def test_missing_digest_is_refused(self):
        self._record(digest=None)
        self._assert_refused(self._strict(), "SOURCE.txt records no protocol.json sha256.")

    def test_edited_manifest_is_refused(self):
        manifest = self.staged / "conformance/protocol.json"
        manifest.write_bytes(manifest.read_bytes() + b"\n")
        self._assert_refused(self._strict(), "conformance/protocol.json sha256 is ")

    def test_unknown_commit_is_refused(self):
        unknown = "0123456789abcdef0123456789abcdef01234567"
        self._record(commit=unknown)
        self._assert_refused(self._strict(), f"recorded commit {unknown} is not a full commit id")

    def test_abbreviated_commit_is_refused(self):
        self._record(commit=self.commit[:8])
        self._assert_refused(self._strict(), f"recorded commit {self.commit[:8]} is not a full commit id")

    def test_missing_engine_checkout_is_refused(self):
        self._assert_refused(self._strict(self.staged / "no-engine"), "no engine git checkout at ")

    def test_worktree_engine_checkout_passes_provenance(self):
        worktree = self.engine.parent / "engine-worktree"
        subprocess.run(
            ["git", "-C", self.engine, "worktree", "add", "--quiet", "--detach", worktree, self.commit],
            check=True,
        )
        self.assertTrue((worktree / ".git").is_file(), "a linked worktree's .git is a gitdir file")
        result = self._strict(worktree)
        self.assertIn(f"verified: conformance/protocol.json sha256 and commit {self.commit}", result.stdout)
        self.assertEqual(result.returncode, 127, result.stderr)
        self.assertEqual(result.stderr, "protocol: cargo not found\n")

    def test_plain_directory_engine_is_refused(self):
        plain = self.engine.parent / "plain-engine"
        plain.mkdir()
        self._assert_refused(self._strict(plain), f"no engine git checkout at '{plain}'")

    def test_default_run_does_not_check_provenance(self):
        self._record(digest="0" * 64, commit="0123456789abcdef0123456789abcdef01234567")
        result = _run_gate(self.staged, path=self.bin, engine=self.staged / "no-engine")
        self.assertEqual(result.returncode, 127, result.stderr)
        self.assertEqual(result.stderr, "protocol: cargo not found\n")
