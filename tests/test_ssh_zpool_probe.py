import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_operator_hosts import fixture_key_and_fingerprint
from worker import ssh_zpool_probe
from worker.live_approval import LiveTargetBinding
from worker.operator_hosts import HostEnrollmentError


@pytest.fixture
def probe(tmp_path, monkeypatch):
    key, _ = fixture_key_and_fingerprint()
    targets = tmp_path / "targets.json"
    targets.write_text(json.dumps([
        {"host_id": "nas", "hostname": "nas.test", "username": "operator", "port": 2222, "host_public_key": key},
        {"host_id": "example", "hostname": "lab.example.invalid", "username": "operator",
         "port": 2222, "host_public_key": key},
    ]), encoding="utf-8")
    identity = tmp_path / "ssh identity"
    identity.touch()
    monkeypatch.setattr(ssh_zpool_probe.shutil, "which", lambda program: "/fake/ssh")
    monkeypatch.setattr(ssh_zpool_probe.subprocess, "run", lambda *a, **k: pytest.fail("unexpected SSH"))
    return ["--targets", str(targets), "--identity", str(identity)], key


def simulate_terminal(monkeypatch):
    for stream in ("stdin", "stdout", "stderr"):
        monkeypatch.setattr(getattr(ssh_zpool_probe.sys, stream), "isatty", lambda: True)


def test_dry_run_and_rejected_options_never_launch_ssh(probe, capsys):
    options, _ = probe
    assert ssh_zpool_probe.main(options + ["--target", "nas", "--dry-run"]) == 0
    assert "Keine SSH-Verbindung" in capsys.readouterr().out
    assert ssh_zpool_probe.main(options + ["--target", "unlisted", "--execute"]) == 2
    assert ssh_zpool_probe.main(options + ["--target", "example", "--execute"]) == 2
    with pytest.raises(SystemExit) as exc:
        ssh_zpool_probe.main(options + ["--target", "nas", "--execute", "uname"])
    assert exc.value.code == 2


def test_missing_targets_shows_path_and_alias_option(probe, tmp_path, capsys):
    options, _ = probe
    missing = tmp_path / "missing.json"
    assert ssh_zpool_probe.main(["--targets", str(missing), *options[2:], "--target", "nas"]) == 2
    error = capsys.readouterr().err
    assert str(missing) in error
    assert "--host-fingerprint" in error


def test_existing_alias_uses_verified_fingerprint_without_a_target_file(probe, monkeypatch, capsys):
    options, key = probe
    _, fingerprint = fixture_key_and_fingerprint()

    def inspect(alias, expected):
        assert alias == "nas"
        if expected != fingerprint:
            raise HostEnrollmentError("host_key_fingerprint_mismatch")
        return LiveTargetBinding(host_id=alias, hostname="nas.test", port=2222,
                                 username="operator", host_public_key=key)

    monkeypatch.setattr(ssh_zpool_probe, "inspect_alias", inspect)
    options = [*options[2:], "--target", "nas", "--host-fingerprint"]
    assert ssh_zpool_probe.main([*options, fingerprint, "--dry-run"]) == 0
    assert "operator@nas.test:2222" in capsys.readouterr().out
    assert ssh_zpool_probe.main([*options, "SHA256:" + "x" * 43, "--execute"]) == 2
    assert "stimmt nicht" in capsys.readouterr().err


def test_execute_inherits_console_verifies_target_and_propagates_exit(probe, monkeypatch, capsys):
    simulate_terminal(monkeypatch)
    options, key = probe
    pin_paths = []

    def run(argv, *, env, timeout, check):
        assert argv[0] == "/fake/ssh"
        assert argv[-2:] == ["operator@nas.test", "cd -- / && sudo -k -- zpool status"]
        assert "-tt" in argv and "-T" not in argv
        assert argv[argv.index("-e") + 1] == "none"
        assert "StrictHostKeyChecking=yes" in argv and "PreferredAuthentications=publickey" in argv
        assert "PasswordAuthentication=no" in argv and "ClearAllForwardings=yes" in argv
        assert timeout == 120 and check is False
        assert env["SSH_ASKPASS_REQUIRE"] == "never"
        pin_option = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("UserKnownHostsFile="))
        pin = Path(pin_option.strip('"'))
        assert pin.read_text() == "[nas.test]:2222 " + key + "\n"
        pin_paths.append(pin)
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(ssh_zpool_probe.subprocess, "run", run)
    assert ssh_zpool_probe.main(options + ["--target", "nas", "--execute"]) == 1
    assert "Exitcode 1" in capsys.readouterr().out
    assert not pin_paths[0].exists()


def test_execute_refuses_redirected_terminal(probe, monkeypatch, capsys):
    options, _ = probe
    monkeypatch.setattr(ssh_zpool_probe.sys.stdin, "isatty", lambda: False)
    assert ssh_zpool_probe.main(options + ["--target", "nas", "--execute"]) == 2
    assert "interactive_terminal_required" in capsys.readouterr().err


@pytest.mark.parametrize(("error", "exit_code"), [
    (subprocess.TimeoutExpired("ssh", 120), 124), (KeyboardInterrupt(), 130),
])
def test_interactive_timeout_and_cancel(probe, monkeypatch, error, exit_code):
    simulate_terminal(monkeypatch)
    options, _ = probe

    def run(*args, **kwargs):
        raise error

    monkeypatch.setattr(ssh_zpool_probe.subprocess, "run", run)
    assert ssh_zpool_probe.main(options + ["--target", "nas", "--execute"]) == exit_code
