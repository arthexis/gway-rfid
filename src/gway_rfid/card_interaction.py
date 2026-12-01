"""Information on presentation; trusted on-card shell execution on a hold."""
from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path

from .card_transport import SelectedCard
from .command_cli import CheckedCard, load_encryption_key, wait_for_card
from .shell_cards import execute_program, load_automatic_trust, read_program, verify_program

LOG = logging.getLogger(__name__)


class CardInteraction:
    def __init__(self, reader, feedback, *, trust_dir: Path, encryption_key: Path,
                 hold_seconds: float = 6.0, card_key: bytes = b"\xff" * 6,
                 inventory_dir: Path | None = None):
        self.reader, self.feedback = reader, feedback
        self.trust_dir, self.encryption_key = trust_dir, encryption_key
        self.hold_seconds, self.card_key = hold_seconds, card_key
        self.inventory_dir = inventory_dir
        self.uid = None
        self.started = 0.0
        self.attempted = False
        self.worker = None

    def _read_verified(self, uid):
        card = CheckedCard(SelectedCard(self.reader, bytes.fromhex(uid), key=self.card_key))
        key = load_encryption_key(self.encryption_key) if self.encryption_key.exists() else None
        _, payload = read_program(card, encryption_key=key)
        program = verify_program(payload, load_automatic_trust(self.trust_dir))
        return program, payload

    def scanned(self, uid: str, at: float):
        self.uid, self.started, self.attempted = uid, at, False
        self.feedback.scanned(uid)
        try:
            program, _payload = self._read_verified(uid)
            label = program.label or "COMMAND"
            self.feedback.show(uid, label[:9] + " | HOLD")
        except (OSError, ValueError, TypeError, RuntimeError):
            # Blank, unsupported and untrusted cards are information only.
            self.feedback.show(uid, "HOLD TO READ")

    def removed(self):
        self.uid = None
        self.attempted = False

    def held(self, uid: str, at: float):
        if self.uid != uid or self.attempted or at - self.started < self.hold_seconds:
            return
        self.attempted = True
        if self.inventory_dir is not None:
            # Keep a clear indication visible while command verification reads
            # the card and before the block-by-block inventory begins.
            self.feedback.show(uid, "READING...", seconds=120)
        try:
            self._held_command(uid)
        finally:
            self._inventory(uid)

    def _held_command(self, uid):
        if self.worker is not None and self.worker.is_alive():
            self.feedback.show(uid, "COMMAND BUSY")
            return
        try:
            program, payload = self._read_verified(uid)
            # The card may have left or been exchanged during the deep read.
            selected = wait_for_card(self.reader, None, 1.0)
            if selected.uid_hex != uid:
                self.feedback.show(uid, "CARD REMOVED")
                return
            if self.inventory_dir is None:
                self.feedback.show(uid, program.label or "SIGNED COMMAND")
        except (OSError, ValueError, TypeError, RuntimeError):
            self.feedback.show(uid, "NOT TRUSTED")
            LOG.info("RFID command unavailable or untrusted")
            return
        self.worker = threading.Thread(target=self._execute, args=(payload,), daemon=False)
        self.worker.start()

    def _inventory(self, uid):
        if self.inventory_dir is None:
            return
        from .inventory import read_snapshot, record_snapshot
        try:
            self.feedback.progress(uid, 0, 64)
            blocks = read_snapshot(self.reader, uid, self.card_key,
                                   progress=lambda done, total: self.feedback.progress(uid, done, total))
            if record_snapshot(self.inventory_dir, uid, blocks):
                LOG.info("RFID readable card snapshot recorded")
                self.feedback.show(uid, "READ SAVED" if all(b is not None for b in blocks)
                                   else "PARTIAL SAVED")
            else:
                LOG.info("RFID card has no readable blocks to record")
                self.feedback.show(uid, "NOT READABLE")
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            LOG.warning("RFID card inventory unavailable (%s)", type(exc).__name__)
            self.feedback.show(uid, "READ FAILED")

    def _execute(self, payload):
        try:
            # Reload trust after the physical read, immediately before running.
            code = execute_program(payload, load_automatic_trust(self.trust_dir))
            LOG.info("RFID command completed with exit status %s", code)
        except (OSError, ValueError, RuntimeError, PermissionError):
            LOG.warning("RFID command failed or trust was revoked")

    def close(self):
        if self.worker is not None:
            self.worker.join()
