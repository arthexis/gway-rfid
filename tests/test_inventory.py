from __future__ import annotations

import sqlite3
from unittest.mock import Mock

from gway_rfid.core import Tag
from gway_rfid.inventory import list_snapshots, read_snapshot, record_snapshot
from gway_rfid.card_interaction import CardInteraction


def test_versions_count_appearances_and_preserve_rewrites(tmp_path):
    first = [bytes([i]).hex() * 16 for i in range(64)]
    changed = first.copy()
    changed[4] = 'ff' * 16
    partial = first.copy()
    partial[4] = None
    directory = tmp_path / 'inventory'
    assert record_snapshot(directory, '01020304', first)
    assert record_snapshot(directory, '01020304', first)
    assert record_snapshot(directory, '01020304', changed)
    assert record_snapshot(directory, '01020304', partial)
    assert record_snapshot(directory, '05060708', first)
    assert not record_snapshot(directory, '01020304', [None] * 64)
    with sqlite3.connect(directory / 'cards.sqlite3') as db:
        rows = db.execute('SELECT uid, readable_blocks, appearances FROM card_versions').fetchall()
    assert len(rows) == 4
    assert ('01020304', 64, 2) in rows
    assert ('01020304', 63, 1) in rows
    assert (directory.stat().st_mode & 0o777) == 0o700
    assert ((directory / 'cards.sqlite3').stat().st_mode & 0o777) == 0o600
    assert 'blocks' not in list_snapshots(directory)[0]
    assert len(list_snapshots(directory, include_blocks=True)[0]['blocks']) == 64
    assert list_snapshots(tmp_path / 'missing') == []


def test_read_retains_readable_blocks_when_some_authentication_fails():
    reader = Mock()
    reader.scan.return_value = Tag(bytes.fromhex('01020304'))
    reader.read_block.side_effect = lambda n, *_a, **_k: None if n == 4 else bytes([n]) * 16
    progress = Mock()
    blocks = read_snapshot(reader, '01020304', b'\xff' * 6, progress=progress)
    assert blocks[4] is None
    assert blocks[5] == ('05' * 16)
    assert len(blocks) == 64
    assert [call.args for call in progress.call_args_list] == [(n, 64) for n in range(8, 65, 8)]


def test_read_stops_before_mixing_a_different_card():
    reader = Mock()
    reader.scan.side_effect = [Tag(bytes.fromhex('01020304')), Tag(bytes.fromhex('05060708'))]
    reader.read_block.return_value = b'a' * 16
    blocks = read_snapshot(reader, '01020304', b'\xff' * 6)
    assert blocks[0] == ('61' * 16)
    assert all(block is None for block in blocks[1:])


def test_uninterpretable_card_is_inventoried_only_on_hold(monkeypatch, tmp_path):
    reader = Mock()
    reader.scan.return_value = Tag(bytes.fromhex('01020304'))
    reader.read_block.return_value = b'X' * 16
    interaction = CardInteraction(reader, Mock(), trust_dir=tmp_path, encryption_key=tmp_path / 'missing',
                                  inventory_dir=tmp_path / 'inventory')
    monkeypatch.setattr(interaction, '_read_verified', Mock(side_effect=ValueError('unrecognised')))
    interaction.scanned('01020304', 0)
    interaction.held('01020304', 5)
    assert not (tmp_path / 'inventory').exists()
    interaction.held('01020304', 6)
    interaction.held('01020304', 7)
    with sqlite3.connect(tmp_path / 'inventory/cards.sqlite3') as db:
        assert db.execute('SELECT readable_blocks, appearances FROM card_versions').fetchone() == (64, 1)
    assert interaction.feedback.progress.call_count == 9
    interaction.feedback.show.assert_called_with('01020304', 'READ SAVED')
