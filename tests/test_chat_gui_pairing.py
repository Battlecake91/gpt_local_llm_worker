"""Development bridge pairing persists across GUI restarts without rotating tokens."""
import json
import re
import tempfile
from pathlib import Path

import pytest

from worker.chat_gui_pairing import PairingConfigError, load_pairing

ID_ONE = "a" * 32
ID_TWO = "b" * 32


def test_first_pairing_persists_id_and_token_between_starts():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "bridge-credentials.json"
        extension_id, token = load_pairing(path, ID_ONE)
        assert extension_id == ID_ONE
        assert re.fullmatch("[0-9a-f]{64}", token)
        assert load_pairing(path) == (extension_id, token)
        assert load_pairing(path, ID_ONE) == (extension_id, token)
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data == {"version": 1, "extension_id": ID_ONE, "token": token}


def test_initial_setup_requires_id_without_gui_popup():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "bridge-credentials.json"
        with pytest.raises(PairingConfigError, match="initial setup"):
            load_pairing(path)
        assert not path.exists()


def test_explicit_new_extension_id_is_remembered_without_rotating_token():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "bridge-credentials.json"
        _, original_token = load_pairing(path, ID_ONE)
        assert load_pairing(path, ID_TWO) == (ID_TWO, original_token)
        assert load_pairing(path) == (ID_TWO, original_token)


def test_token_rotation_is_manual_and_persisted():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "bridge-credentials.json"
        original = load_pairing(path, ID_ONE)[1]
        new = load_pairing(path, reset_token=True)[1]
        assert original != new
        assert load_pairing(path) == (ID_ONE, new)


@pytest.mark.parametrize("invalid", [
    "ABC", "a" * 31, "a" * 33, "a" * 31 + "q", "a" * 31 + "1", "",
])
def test_reject_invalid_extension_id_without_creating_pairing(invalid):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "bridge-credentials.json"
        with pytest.raises(PairingConfigError):
            load_pairing(path, invalid)
        assert not path.exists()


def test_existing_corrupt_credentials_fail_closed_and_preserve_file():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "bridge-credentials.json"
        path.write_text('{"version": 1, "token": "bad"}', encoding="utf-8")
        before = path.read_bytes()
        with pytest.raises(PairingConfigError):
            load_pairing(path, ID_ONE)
        assert path.read_bytes() == before


def test_credentials_path_cannot_be_symlink():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        real = root / "real.json"
        real.write_text("{}")
        alias = root / "link.json"
        try:
            alias.symlink_to(real)
        except (OSError, NotImplementedError):
            pytest.skip("Symlinks unavailable on this platform")
        with pytest.raises(PairingConfigError):
            load_pairing(alias, ID_ONE)
