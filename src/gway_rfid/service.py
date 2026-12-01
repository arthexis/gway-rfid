"""Persistent MFRC522 observation and trusted held-card command service."""
from __future__ import annotations

import argparse
import fcntl
import os
import logging
import signal
import time
from pathlib import Path

from gway_rfid.backends.mfrc522 import MFRC522Reader
from gway_rfid.presence import PresenceTracker

LOG = logging.getLogger("gway_rfid.service")


def run(*, interval: float = 0.15, reader: object | None = None, irq_gpio: int | None = None,
        interaction: object | None = None) -> None:
    if interval <= 0:
        raise ValueError("interval must be positive")
    stopping = False
    pause_until = 0.0
    paused = False

    def stop(_signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True

    def pause(_signum: int, _frame: object) -> None:
        nonlocal pause_until
        pause_until = time.monotonic() + 45.0

    def resume(_signum: int, _frame: object) -> None:
        nonlocal pause_until
        pause_until = 0.0

    signal.signal(signal.SIGUSR1, pause)
    signal.signal(signal.SIGUSR2, resume)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    device = reader if reader is not None else MFRC522Reader(efficient=True, irq_gpio=irq_gpio)
    if interaction is None and reader is None:
        from gway_rfid.card_interaction import CardInteraction
        from gway_rfid.feedback import Feedback
        config = Path.home() / ".config/gway-rfid"
        interaction = CardInteraction(device, Feedback(),
            trust_dir=config / "trusted-shell-issuers", encryption_key=config / "card-encryption.key",
            inventory_dir=Path.home() / ".local/state/gway-rfid/inventory")
    tracker = PresenceTracker()
    try:
        device.open()
        LOG.info("RFID reader opened")
        if reader is None:
            LOG.info("RFID command wait mode: %s", device.status()["wait_mode"])
        while not stopping:
            writer_active = False
            if paused and pause_until <= time.monotonic():
                fd = os.open("/run/lock/gway-rfid-exclusive.lock", os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
                try:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        writer_active = True
                finally:
                    os.close(fd)
            if pause_until > time.monotonic() or writer_active:
                if not paused:
                    device.close()
                    if interaction is not None and tracker.uid is not None:
                        # A writer may leave the same card on the reader. Do
                        # not reinterpret the blind interval as a fresh hold.
                        interaction.attempted = True
                    paused = True
                    LOG.info("RFID reader temporarily released for exclusive operation")
                time.sleep(interval)
                continue
            if paused:
                device.open()
                if tracker.uid is not None:
                    tracker.last_seen = time.monotonic()
                paused = False
                LOG.info("RFID reader resumed")
            now = time.monotonic()
            events = tracker.observe(device.scan(), now)
            for event in events:
                if event.kind == "scanned":
                    LOG.info("rfid.scanned generation=%s", event.generation)
                    if interaction is not None:
                        interaction.scanned(event.uid, event.at)
                        # Card reads block polling. Do not count that blind
                        # interval as evidence that the card was removed.
                        tracker.last_seen = time.monotonic()
                elif event.kind == "removed" and interaction is not None:
                    interaction.removed()
            if interaction is not None and tracker.uid is not None:
                started = time.monotonic()
                interaction.held(tracker.uid, started)
                tracker.last_seen += time.monotonic() - started
            time.sleep(interval)
    finally:
        try:
            device.close()
        finally:
            if interaction is not None:
                interaction.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Gway RFID observation service")
    parser.add_argument("--interval", type=float, default=0.15)
    parser.add_argument("--irq-gpio", type=int, default=os.environ.get("GWAY_RFID_IRQ_GPIO"),
                        help="Candidate IRQ BCM GPIO; verified at startup, otherwise timed polling")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    run(interval=args.interval, irq_gpio=args.irq_gpio)


if __name__ == "__main__":
    main()
