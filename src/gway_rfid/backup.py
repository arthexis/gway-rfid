"""Private, fail-before-write backup of the readable Classic 1K card image."""
from __future__ import annotations

import json
import os
import secrets
import stat
from pathlib import Path

from .card import BLOCK_SIZE, MAX_BLOCK, CardFormatError


def backup_card(card, directory: Path) -> Path:
    """Read all 64 blocks and persist the raw readable bytes before mutation.

    Some cards mask secret key bytes in trailer reads. The backup preserves
    everything returned by the card, but cannot recreate unreadable keys.
    """
    blocks = []
    for number in range(MAX_BLOCK + 1):
        data = card.read_block(number)
        if len(data) != BLOCK_SIZE:
            raise CardFormatError("incomplete card backup")
        blocks.append(data.hex())
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:
            raise PermissionError("card backup directory must be owner-private")
        name = "card-" + secrets.token_hex(16) + ".json"
        out = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
                      0o600, dir_fd=fd)
        try:
            payload = json.dumps({"schema": 1, "kind": "classic-1k-readable-blocks",
                                  "trailer_keys_may_be_masked": True, "blocks": blocks},
                                 separators=(",", ":")).encode("ascii")
            with os.fdopen(out, "wb", closefd=False) as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            os.close(out)
        os.fsync(fd)
        return directory / name
    finally:
        os.close(fd)
