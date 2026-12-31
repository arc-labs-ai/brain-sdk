"""Git decides whether a path is an engine checkout and reports inspection errors."""

from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from sdk_tools.protocol import provenance, refresh


class CheckoutResolutionTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.checkout = self.root / "engine"
        self.checkout.mkdir()

    def test_gitfile_checkout_root_is_accepted(self):
        (self.checkout / ".git").write_text("gitdir: ../engine-metadata\n")
        result = CompletedProcess([], 0, stdout=f"{self.checkout}\n".encode(), stderr=b"")
        with patch.object(provenance, "capture_diagnostics", return_value=result) as git:
            self.assertEqual(
                provenance.inspect_checkout(self.root, "engine"),
                provenance.CheckoutRoot(self.checkout.resolve()),
            )
        git.assert_called_once_with(self.root, "git", "-C", "engine", "rev-parse", "--show-toplevel")

    def test_directory_inside_a_checkout_is_refused(self):
        nested = self.checkout / "src"
        nested.mkdir()
        result = CompletedProcess([], 0, stdout=f"{self.checkout}\n".encode(), stderr=b"")
        with patch.object(provenance, "capture_diagnostics", return_value=result):
            self.assertIsInstance(
                provenance.inspect_checkout(self.root, str(nested)), provenance.CheckoutAbsent
            )

    def test_refresh_preserves_nonstandard_git_status_and_stderr(self):
        error = b"fatal: repository metadata is unavailable\n"
        result = CompletedProcess([], 73, stdout=b"", stderr=error)
        generate = Mock()
        with (
            patch.object(provenance, "capture_diagnostics", return_value=result),
            patch("sys.stderr") as stderr,
        ):
            self.assertEqual(refresh.refresh(self.root, "engine", generate), 73)
        self.assertEqual("".join(call.args[0] for call in stderr.write.call_args_list), error.decode())
        generate.assert_not_called()
