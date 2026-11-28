"""Persistent development-only pairing for the loopback ChatGPT bridge.

The randomly generated bearer token is local to the Windows user profile.
It is intentionally *not* rotated on every application launch. For production,
replace this with operating-system-protected secret storage.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
from pathlib import Path

EXTENSION_ID = re.compile(r"^[a-p]{32}$")
TOKEN = re.compile(r"^[0-9a-f]{64}$")


class PairingConfigError(ValueError):
    pass


def default_config_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "share")) / "gpt-local-llm-worker"


def _validate_extension_id(value: str) -> str:
    if not isinstance(value, str) or not EXTENSION_ID.fullmatch(value):
        raise PairingConfigError("extension_id_must_be_32_lowercase_a_to_p_letters")
    return value


def _read_credentials(path: Path) -> dict | None:
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file():
        raise PairingConfigError("invalid_credentials_file")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise PairingConfigError("invalid_credentials_json") from exc
    if not isinstance(data, dict) or set(data) != {"extension_id", "token", "version"}:
        raise PairingConfigError("invalid_credentials_schema")
    if type(data["version"]) is not int or data["version"] != 1:
        raise PairingConfigError("unsupported_credentials_version")
    _validate_extension_id(data["extension_id"])
    if not isinstance(data["token"], str) or not TOKEN.fullmatch(data["token"]):
        raise PairingConfigError("invalid_credentials_token")
    return data


def _write_credentials(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise PairingConfigError("credentials_path_is_symlink")
    fd, temp_name = tempfile.mkstemp(prefix=".bridge-credentials-", dir=path.parent)
    try:
        os.chmod(temp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def load_pairing(path: Path, extension_id: str | None = None,
                 *, reset_token: bool = False) -> tuple[str, str]:
    """Load stable extension ID/token, or initialize/update an explicit ID.

    Never guess an extension ID on first run. Changing the ID keeps the
    previously generated token, unless an explicit rotation is requested.
    A malformed existing file fails closed rather than silently resetting.
    """
    if extension_id is not None:
        _validate_extension_id(extension_id)
    data = _read_credentials(path)
    if data is None:
        if extension_id is None:
            raise PairingConfigError(
                "extension_id_missing: initial setup requires --extension-id")
        data = {
            "version": 1,
            "extension_id": extension_id,
            "token": secrets.token_hex(32),
        }
        _write_credentials(path, data)
    else:
        changed = False
        if extension_id is not None and data["extension_id"] != extension_id:
            data["extension_id"] = extension_id
            changed = True
        if reset_token:
            data["token"] = secrets.token_hex(32)
            changed = True
        if changed:
            _write_credentials(path, data)
    return data["extension_id"], data["token"]
