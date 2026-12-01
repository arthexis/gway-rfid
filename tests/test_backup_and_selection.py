from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from gway_rfid.backup import backup_card
from gway_rfid.card import CardFormatError
from gway_rfid.command_cli import CheckedCard, wait_for_card
from gway_rfid.core import Tag


class Card:
    def __init__(self, fail=None):
        self.fail = fail
        self.reads = []

    def read_block(self, number):
        self.reads.append(number)
        if number == self.fail:
            raise CardFormatError("unreadable")
        return bytes([number]) * 16


def test_backup_reads_all_blocks_and_is_private(tmp_path):
    card = Card()
    path = backup_card(card, tmp_path / "private")
    data = json.loads(path.read_text())
    assert card.reads == list(range(64))
    assert len(data["blocks"]) == 64 and data["trailer_keys_may_be_masked"]
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700


def test_unreadable_card_never_creates_backup(tmp_path):
    with pytest.raises(CardFormatError):
        backup_card(Card(fail=30), tmp_path / "private")
    assert not (tmp_path / "private").exists()


def test_public_backup_directory_rejected(tmp_path):
    tmp_path.chmod(0o755)
    with pytest.raises(PermissionError):
        backup_card(Card(), tmp_path)


def test_wait_for_specific_card_skips_other_uid(monkeypatch):
    monkeypatch.setattr("gway_rfid.command_cli.time.sleep", lambda _: None)
    tags = iter([Tag(b"other"), Tag(b"right")])
    assert wait_for_card(SimpleNamespace(scan=lambda: next(tags)), b"right", 2).uid == b"right"


def test_card_change_stops_write():
    class Selected:
        uid = b"right"
        reader = SimpleNamespace(scan=lambda: Tag(b"other"))
        def write_block(self, *_args):
            pytest.fail("must not write to a changed card")
    with pytest.raises(RuntimeError, match="card changed"):
        CheckedCard(Selected()).write_block(1, b"x" * 16)
