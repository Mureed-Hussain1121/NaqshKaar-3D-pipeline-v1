"""Local file storage under DATA_DIR. Paths are always built here, never taken from a request."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from naqshkaar_dashboard.config import get_settings


class Storage:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    def path(self, rel: str) -> Path:
        target = (self.root / rel).resolve()
        if self.root not in target.parents and target != self.root:
            raise ValueError(f"path escapes the storage root: {rel!r}")
        return target

    def write(self, rel: str, data: bytes) -> Path:
        """Write atomically: a crash never leaves half a file under the final name."""
        target = self.path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return target

    def exists(self, rel: str) -> bool:
        return self.path(rel).is_file()


def get_storage() -> Storage:
    return Storage(get_settings().data_dir)
