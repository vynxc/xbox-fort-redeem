"""Session persistence.

Tokens are credentials. The file is written atomically with mode 0600 and a
warning is emitted if an existing file is already group/world readable.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from .errors import XRedeemError

log = logging.getLogger("xredeem.store")

VERSION = 1


def default_path() -> Path:
    override = os.environ.get("XREDEEM_SESSION")
    if override:
        return Path(override).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "xbox-fort-redeem" / "session.json"


class SessionStore:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else default_path()

    # -- read ---------------------------------------------------------------
    def exists(self) -> bool:
        return self.path.is_file()

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            raise XRedeemError(f"Could not read session file {self.path}: {exc}") from exc
        if not isinstance(data, dict):
            raise XRedeemError(f"Session file {self.path} is not a JSON object")
        return data

    def warn_if_insecure(self) -> None:
        if not self.path.exists():
            return
        mode = stat.S_IMODE(self.path.stat().st_mode)
        if mode & 0o077:
            log.warning(
                "Session file %s has permissions %o; run `chmod 600 %s`",
                self.path,
                mode,
                self.path,
            )

    # -- write --------------------------------------------------------------
    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(data)
        payload.setdefault("version", VERSION)
        payload["saved_at"] = int(time.time())

        fd, tmp_name = tempfile.mkstemp(
            prefix=".session.", suffix=".json", dir=str(self.path.parent)
        )
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(tmp_name, self.path)
        except OSError as exc:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise XRedeemError(f"Could not write session file {self.path}: {exc}") from exc
        os.chmod(self.path, 0o600)

    def update(self, **sections: Any) -> dict[str, Any]:
        data = self.load()
        for key, value in sections.items():
            if value is None:
                data.pop(key, None)
            elif isinstance(value, dict) and isinstance(data.get(key), dict):
                data[key].update(value)
            else:
                data[key] = value
        self.save(data)
        return data

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise XRedeemError(f"Could not delete {self.path}: {exc}") from exc
