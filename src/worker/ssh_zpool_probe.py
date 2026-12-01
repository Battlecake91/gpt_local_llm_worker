"""Local operator command for one interactive, read-only SSH probe."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from worker.operator_review_gui import load_local_targets
from worker.operator_ssh_import import inspect_alias
from worker.ssh_transport import SSHHostConfig, SSHTransportError, pinned_host_file, ssh_argv


PROBE_COMMAND = "sudo -k -- zpool status"
PROBE_TIMEOUT = 120


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lokaler SSH-Test für sudo zpool status")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--targets", type=Path, help="Absolute lokale Zielliste mit geprüftem Hostschlüssel")
    source.add_argument("--host-fingerprint",
                        help="Separat verifizierter ED25519-Fingerprint für einen vorhandenen OpenSSH-Alias")
    parser.add_argument("--target", required=True, help="Alias aus der Zielliste oder der OpenSSH-Konfiguration")
    parser.add_argument("--identity", type=Path, required=True, help="Datei des SSH-Anmeldeschlüssels")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Nur lokal prüfen (Standard)")
    mode.add_argument("--execute", action="store_true", help="Einmalige echte SSH-Abfrage im Terminal")
    args = parser.parse_args(argv)

    try:
        if args.targets is not None:
            path = args.targets.expanduser()
            if not path.is_absolute() or path.is_symlink() or not path.is_file():
                raise SSHTransportError(
                    f"Keine zulässige Zielliste unter {path}. Gib den absoluten Pfad einer vorhandenen JSON-Datei an "
                    "oder verwende --host-fingerprint mit deinem OpenSSH-Alias."
                )
            target = load_local_targets(path).get(args.target)
        else:
            target = inspect_alias(args.target, args.host_fingerprint)
        if target is None:
            raise SSHTransportError("host_not_allowlisted")
        config = SSHHostConfig(target.host_id, target.hostname, target.username, target.port,
                               args.identity.expanduser(), target.host_public_key)
        executable = shutil.which("ssh")
        if not executable:
            raise SSHTransportError("openssh_not_found")
        if args.execute:
            if config.hostname.lower().rstrip(".").endswith(".invalid"):
                raise SSHTransportError("synthetic_target")
            if not (sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()):
                raise SSHTransportError("interactive_terminal_required")

        with pinned_host_file(config) as path:
            command = ssh_argv(config, path, "/", PROBE_COMMAND, interactive=True)
            command[0] = executable
            print(f"SSH-Ziel {config.alias} · {config.username}@{config.hostname}:{config.port}", flush=True)
            print(f"Befehl {PROBE_COMMAND}", flush=True)
            if not args.execute:
                print("Dry-Run erfolgreich. Lokale Konfiguration geprüft. Keine SSH-Verbindung aufgebaut.")
                return 0

            print("Gib das Sudo-Passwort bei der Abfrage direkt in diesem Terminal ein.", flush=True)
            # OpenSSH owns the console and the remote PTY for the duration of the probe.
            result = subprocess.run(command, timeout=PROBE_TIMEOUT, check=False,
                                    env={**os.environ, "SSH_ASKPASS_REQUIRE": "never"})
            print(f"SSH-Test beendet · Exitcode {result.returncode}")
            return result.returncode
    except subprocess.TimeoutExpired:
        print("SSH-Test abgebrochen · Zeitlimit erreicht.", file=sys.stderr)
        return 124
    except KeyboardInterrupt:
        print("\nSSH-Test abgebrochen.", file=sys.stderr)
        return 130
    except (ValueError, OSError) as exc:
        reason = {
            "host_key_fingerprint_mismatch": "Der Fingerprint stimmt nicht mit dem ED25519-Schlüssel in known_hosts überein.",
            "ed25519_known_host_key_missing_or_ambiguous": "In known_hosts fehlt ein eindeutiger ED25519-Schlüssel für das Ziel.",
        }.get(str(exc), str(exc))
        print(f"SSH-Test fehlgeschlagen · {reason}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
