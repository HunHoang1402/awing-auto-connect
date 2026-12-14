"""Public GitHub release feed; release builds embed an immutable repo name."""

import os
import sys

try:
    from app._release_config import GITHUB_RELEASE_REPOSITORY as _BUILT_REPOSITORY  # pyright: ignore[reportMissingImports]
except ImportError:
    _BUILT_REPOSITORY = ""

# Frozen builds fail closed when the repository was not embedded. The fallback
# exists only for local source runs and cannot redirect an installed app feed.
if getattr(sys, "frozen", False):
    GITHUB_RELEASE_REPOSITORY = _BUILT_REPOSITORY
else:
    GITHUB_RELEASE_REPOSITORY = _BUILT_REPOSITORY or os.environ.get("AWING_GITHUB_RELEASE_REPOSITORY", "")

