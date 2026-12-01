"""Private inventory of raw readable card versions; never an authorization source."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from collections.abc import Callable
from pathlib import Path

from .card import BLOCK_SIZE, MAX_BLOCK, CardFormatError
from .card_transport import SelectedCard
from .command_cli import CheckedCard


def read_snapshot(reader, uid: str, key: bytes, *,
                  progress: Callable[[int, int], None] | None = None) -> list[str | None]:
    """Capture readable Classic 1K blocks; retain partial data on removal.

    Authentication failures leave individual blocks unavailable. Loss or
    replacement of the selected card stops the read instead of mixing cards.
    """
    card = CheckedCard(SelectedCard(reader, bytes.fromhex(uid), key=key))
    blocks: list[str | None] = [None] * (MAX_BLOCK + 1)
    for number in range(MAX_BLOCK + 1):
        try:
            data = card.read_block(number)
        except CardFormatError:
            data = None
        except (OSError, RuntimeError, TimeoutError):
            break
        if data is not None and len(data) == BLOCK_SIZE:
            blocks[number] = data.hex()
        if progress is not None and ((number + 1) % 8 == 0 or number == MAX_BLOCK):
            progress(number + 1, MAX_BLOCK + 1)
    return blocks


def record_snapshot(directory: Path, uid: str, blocks: list[str | None]) -> bool:
    """Count a readable snapshot by UID and hash, retaining its raw blocks."""
    if len(blocks) != MAX_BLOCK + 1 or not any(block is not None for block in blocks):
        return False
    # Hash includes nulls and positions, so partial captures are never confused
    # with complete ones; masked trailer keys are exactly as returned.
    image = json.dumps(blocks, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(image.encode("ascii")).hexdigest()
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("card inventory directory must be owner-private")
        dbfd = os.open("cards.sqlite3", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                       0o600, dir_fd=fd)
        try:
            info = os.fstat(dbfd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise PermissionError("card inventory must be an owner-private regular file")
        finally:
            os.close(dbfd)
        with sqlite3.connect(directory / "cards.sqlite3", timeout=5) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS card_versions (
                uid TEXT NOT NULL, content_sha256 TEXT NOT NULL,
                readable_blocks INTEGER NOT NULL, blocks_json TEXT NOT NULL,
                first_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                last_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                appearances INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY(uid, content_sha256))""")
            db.execute("""INSERT INTO card_versions(uid, content_sha256, readable_blocks, blocks_json)
                VALUES (?, ?, ?, ?) ON CONFLICT(uid, content_sha256) DO UPDATE SET
                appearances=appearances+1, last_seen=CURRENT_TIMESTAMP""",
                (uid, digest, sum(block is not None for block in blocks), image))
        return True
    finally:
        os.close(fd)


def list_snapshots(directory: Path, *, include_blocks: bool = False) -> list[dict]:
    path = directory / "cards.sqlite3"
    if not path.exists():
        return []
    with sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT uid, content_sha256, readable_blocks, blocks_json, "
                          "first_seen, last_seen, appearances FROM card_versions "
                          "ORDER BY last_seen DESC, uid, content_sha256").fetchall()
    results = []
    for row in rows:
        item = dict(row)
        blocks = item.pop("blocks_json")
        if include_blocks:
            item["blocks"] = json.loads(blocks)
        results.append(item)
    return results
