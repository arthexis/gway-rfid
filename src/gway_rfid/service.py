"""Persistent MFRC522 observation service; command execution is not enabled."""
from __future__ import annotations

import argparse
import fcntl
import os
import json
import logging
import signal
import time

from gway_rfid.backends.mfrc522 import MFRC522Reader
from gway_rfid.presence import PresenceTracker

LOG = logging.getLogger("gway_rfid.service")


def run(*, interval: float = 0.15, reader: object | None = None, irq_gpio: int | None = None) -> None:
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
                    paused = True
                    LOG.info("RFID reader temporarily released for exclusive operation")
                time.sleep(interval)
                continue
            if paused:
                device.open()
                tracker = PresenceTracker()
                paused = False
                LOG.info("RFID reader resumed")
            for event in tracker.observe(device.scan(), time.monotonic()):
                if event.kind == "scanned":
                    LOG.info("rfid.scanned %s", json.dumps({"uid": event.uid, "generation": event.generation}))
            time.sleep(interval)
    finally:
        device.close()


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
