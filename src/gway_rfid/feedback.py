"""Optional, bounded local LCD and sound feedback for card presence."""
from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

LOG = logging.getLogger(__name__)


class Feedback:
    def __init__(self, lcd: Path | None = None, sound: Path | None = None):
        self.lcd = lcd or Path.home() / ".local/bin/lcd"
        self.sound = sound or Path.home() / ".local/bin/codex-sound-hook"

    def show(self, uid: str, detail: str, *, seconds: int = 10):
        # No card payload or command text is ever passed to the display.
        top = "RFID " + uid[-11:]
        bottom = "".join(c if 32 <= ord(c) <= 126 else "?" for c in detail)[:16]
        try:
            subprocess.run([str(self.lcd), "show", top, bottom, "--seconds", str(seconds)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=2, check=False,
                           env={**os.environ, "GWAY_LCD_SOUND_FORCE_LOCAL": "1"})
        except (OSError, subprocess.SubprocessError):
            LOG.warning("RFID LCD feedback unavailable")

    def scanned(self, uid: str):
        self.show(uid, "HOLD TO READ")
        try:
            subprocess.Popen([str(self.sound), "rfid-scan", "ok"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True,
                             env={**os.environ, "GWAY_LCD_SOUND_FORCE_LOCAL": "1"})
        except OSError:
            LOG.warning("RFID sound feedback unavailable")

    def progress(self, uid: str, completed: int, total: int):
        """Show attempted blocks, not a claim that all blocks were readable."""
        filled = min(8, max(0, completed * 8 // total))
        self.show(uid, "READ [" + "#" * filled + "." * (8 - filled) + "]", seconds=120)
