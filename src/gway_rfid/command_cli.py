"""Explicit signed shell-card write, inspect and run commands."""
from __future__ import annotations

import argparse
import json
import fcntl
import os
import signal
import subprocess
import time
import stat
from contextlib import contextmanager
from pathlib import Path

from .card import payload_capacity
from .card_transport import CardImage, SelectedCard
from .shell_cards import (
    ShellProgram, decode_program, encode_program, execute_program,
    encrypt_program, load_private_key, load_trust, read_program, verify_program, write_program,
)


def add_commands(groups) -> None:
    command = groups.add_parser("command", help="Write, inspect or explicitly run signed shell cards")
    commands = command.add_subparsers(dest="action", required=True)
    for action in ("write", "inspect", "run"):
        sub = commands.add_parser(action)
        target = sub.add_mutually_exclusive_group(required=True)
        target.add_argument("--image", type=Path, help="Exact 1K card image")
        target.add_argument("--reader", choices=["mfrc522"], help="Exclusively acquire the physical reader")
        sub.add_argument("--card-key-file", type=Path, help="Raw six-byte card access key; default factory key")
        sub.add_argument("--card-key-type", choices=["A", "B"], default="A")
        sub.add_argument("--encryption-key-file", type=Path,
                         help="Owner-private 32-byte AES key for encrypted shell cards")
        if action == "write":
            sub.add_argument("--script-file", type=Path, required=True, help="UTF-8 POSIX shell program")
            sub.add_argument("--signing-key", type=Path, required=True, help="Ed25519 private PEM file")
            sub.add_argument("--issuer", required=True)
            sub.add_argument("--label", default="")
            sub.add_argument("--timeout", type=int, default=30)
            sub.add_argument("--overwrite", action="store_true", help="Replace an existing image or physical card contents")
            selection = sub.add_mutually_exclusive_group()
            selection.add_argument("--uid", help="Wait for this exact RFID UID")
            selection.add_argument("--current", action="store_true", help="Select the currently presented card")
            sub.add_argument("--wait-seconds", type=float, default=120)
            sub.add_argument("--backup-dir", type=Path,
                             default=Path.home() / ".local/state/gway-rfid/backups")
        else:
            sub.add_argument("--trusted-issuers", type=Path, required=action == "run",
                             help="Directory containing <issuer>.pem public keys")
            if action == "inspect":
                sub.add_argument("--show-script", action="store_true", help="Explicitly include the complete script in inspection JSON")
            else:
                sub.add_argument("--max-timeout", type=int, default=30)


@contextmanager
def transport(args):
    if args.image is not None:
        if args.action == "write" and (args.uid or args.current):
            raise ValueError("card selection applies only to the physical reader")
        image = CardImage(args.image, writable=args.action == "write",
                          overwrite=getattr(args, "overwrite", False))
        try:
            yield image
        finally:
            image.close()
        return
    if args.action == "write" and not args.overwrite:
        raise ValueError("physical command writes require --overwrite and a disposable card")
    if args.action == "write" and not (args.current or args.uid):
        raise ValueError("physical writes require --current or --uid")
    if args.action == "write" and not 0 < args.wait_seconds <= 600:
        raise ValueError("wait-seconds must be greater than zero and at most 600")
    key = args.card_key_file.read_bytes() if args.card_key_file else b"\xff" * 6
    if len(key) != 6:
        raise ValueError("card access key file must contain exactly six bytes")
    from .backends.mfrc522 import MFRC522Reader
    with exclusive_reader_window():
        with MFRC522Reader(efficient=True) as reader:
            if args.action == "write":
                from .core import normalize_uid
                expected = normalize_uid(args.uid) if args.uid else None
                if expected is not None and not 4 <= len(expected) <= 10:
                    raise ValueError("invalid RFID UID length")
                tag = wait_for_card(reader, expected, args.wait_seconds if expected else 2.0)
            else:
                tag = wait_for_card(reader, None, 2.0)
            if tag is None:
                raise RuntimeError("no card present; place a card and retry")
            selected = SelectedCard(reader, tag.uid, key=key, key_type=args.card_key_type)
            yield CheckedCard(selected)


def wait_for_card(reader, expected: bytes | None, timeout: float):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        tag = reader.scan()
        if tag is not None and (expected is None or tag.uid == expected):
            return tag
        time.sleep(0.15)
    raise TimeoutError("requested card was not presented before the deadline")


class CheckedCard:
    """Re-select the same UID before each backup read and write/readback."""
    def __init__(self, card):
        self.card = card

    def _check(self):
        tag = wait_for_card(self.card.reader, None, 2.0)
        if tag.uid != self.card.uid:
            raise RuntimeError("card changed; operation aborted")

    def read_block(self, block):
        self._check()
        return self.card.read_block(block)

    def write_block(self, block, data):
        self._check()
        return self.card.write_block(block, data)


@contextmanager
def exclusive_reader_window():
    """Coordinate with the observer; never silently compete for the SPI device."""
    lock_path = "/run/lock/gway-rfid-exclusive.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    from .backends.mfrc522 import MFRC522Reader
    pid = None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = subprocess.run(
            ["systemctl", "show", "gway-rfid.service", "--property=MainPID", "--value"],
            capture_output=True, text=True, timeout=5, check=True,
        )
        pid_text = result.stdout.strip()
        if not pid_text.isdecimal():
            raise RuntimeError("invalid RFID observer PID")
        pid = int(pid_text)
        if pid:
            os.kill(pid, signal.SIGUSR1)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                probe = MFRC522Reader()
                try:
                    probe._acquire_lock()
                    break
                except RuntimeError:
                    time.sleep(0.1)
                finally:
                    probe.close()
            else:
                raise TimeoutError("observer did not release the RFID reader")
        yield
    finally:
        if pid:
            try:
                os.kill(pid, signal.SIGUSR2)
            except ProcessLookupError:
                pass
        os.close(fd)


def run(args: argparse.Namespace) -> int:
    encryption_key = load_encryption_key(args.encryption_key_file) if args.encryption_key_file else None
    if args.action == "write":
        program = ShellProgram(args.script_file.read_bytes().decode("utf-8"),
                               args.issuer, args.label, args.timeout)
        key = load_private_key(args.signing_key)
        payload = encode_program(program, key)
        verify_program(payload, {program.issuer: key.public_key()})
        if encryption_key is not None:
            payload = encrypt_program(payload, encryption_key)
        # All format/signature/capacity checks precede device access or image creation.
        if len(payload) > payload_capacity():
            raise ValueError("signed shell program exceeds card capacity")
        with transport(args) as card:
            backup = None
            if args.reader is not None:
                from .backup import backup_card
                backup = backup_card(card, args.backup_dir)
            try:
                write_program(card, payload, encrypted=encryption_key is not None)
                header, readback = read_program(card, encryption_key=encryption_key)
                if verify_program(readback, {program.issuer: key.public_key()}) != program:
                    raise ValueError("shell-card readback differs from signed program")
            except (OSError, ValueError, RuntimeError) as exc:
                if backup is not None:
                    raise RuntimeError(f"Card write incomplete; backup retained at {backup}") from exc
                raise
        print(json.dumps({"written": True, "payload_bytes": header.payload_length,
                          "capacity_bytes": payload_capacity(),
                          "encrypted": encryption_key is not None,
                          **({"backup": str(backup)} if backup else {})}))
        return 0
    trusted = load_trust(args.trusted_issuers) if args.trusted_issuers else None
    with transport(args) as card:
        header, payload = read_program(card, encryption_key=encryption_key)
    if args.action == "run":
        returncode = execute_program(payload, trusted, max_timeout=args.max_timeout)
        print(json.dumps({"executed": True, "returncode": returncode}))
        return returncode if 0 <= returncode <= 255 else 1
    program = verify_program(payload, trusted) if trusted is not None else decode_program(payload)[0]
    result = {"kind": "shell", "issuer": program.issuer, "label": program.label,
              "timeout": program.timeout, "verified": trusted is not None,
              "payload_bytes": header.payload_length, "encrypted": header.flags == 3}
    if args.show_script:
        result["script"] = program.script
    print(json.dumps(result, ensure_ascii=True))
    return 0


def load_encryption_key(path: Path) -> bytes:
    """Read exactly one private key without following symlinks or printing it."""
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("encryption key must be an owner-private regular file")
        key = os.read(fd, 33)
        if len(key) != 32:
            raise ValueError("encryption key must contain exactly 32 bytes")
        return key
    finally:
        os.close(fd)
