"""The installed distribution's version, read from its metadata.

``pyproject.toml`` is the one place a release bumps; this reads it back from the
installed distribution, so ``__version__`` and the ``X-Brain-Client`` header the
HTTP tier sends always name the version that shipped. A source tree run with
nothing installed has no metadata and reports ``0.0.0+unknown``, which is
recognisable as not a release. ``tests/version/`` pins both branches.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _metadata_version

try:
    __version__ = _metadata_version("brain-db-sdk")
except PackageNotFoundError:  # pragma: no cover — only when run uninstalled
    __version__ = "0.0.0+unknown"
