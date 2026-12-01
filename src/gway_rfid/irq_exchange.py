"""Bounded MFRC522 command completion with a verified optional IRQ line.

IRQ signals command completion; it does not independently detect a card.
The caller must continue sending REQA at its configured scan interval.
"""
from __future__ import annotations

import logging
import time

LOG = logging.getLogger(__name__)


class GpioIRQ:
    """Exclusively request a GPIO character-device line, never drive it."""

    def __init__(self, pin, chip="/dev/gpiochip0"):
        self.pin, self.chip, self.request = pin, chip, None

    def open(self):
        import gpiod
        from gpiod.line import Bias, Direction, Edge
        self.request = gpiod.request_lines(
            self.chip, consumer="gway-rfid-irq",
            config={self.pin: gpiod.LineSettings(direction=Direction.INPUT,
                    edge_detection=Edge.FALLING, bias=Bias.PULL_UP)})

    def high(self):
        from gpiod.line import Value
        return self.request.get_value(self.pin) == Value.ACTIVE

    def wait(self, timeout):
        if self.request.wait_edge_events(timeout):
            self.request.read_edge_events()
            return True
        return False

    def drain(self):
        for _ in range(16):
            if not self.request.wait_edge_events(0):
                return
            self.request.read_edge_events()
        raise OSError("IRQ event queue did not settle")

    def close(self):
        if self.request is not None:
            self.request.release()
            self.request = None


class Exchange:
    def __init__(self, chip, irq=None, *, timeout=0.05, poll_delay=0.001):
        self.chip, self.irq = chip, irq
        self.timeout, self.poll_delay = timeout, poll_delay
        self.mode = "poll"
        self._gpio_owned = False

    def open(self):
        if self.irq is None:
            return
        irq, c = self.irq, self.chip
        try:
            irq.open()
            self._gpio_owned = True
            enable = c.Read_MFRC522(c.CommIEnReg)
            flags = c.Read_MFRC522(c.CommIrqReg) & 0x7f
            try:
                # Generate a known Tx interrupt in software. A pull-up alone
                # must never be mistaken for proof of the wire.
                c.Write_MFRC522(c.CommIEnReg, 0xc0)
                c.Write_MFRC522(c.CommIrqReg, 0x7f)
                time.sleep(0.002)
                high = irq.high()
                c.Write_MFRC522(c.CommIrqReg, 0xc0)
                time.sleep(0.002)
                low = irq.high()
                asserted = c.Read_MFRC522(c.CommIrqReg) & 0x40
                c.Write_MFRC522(c.CommIrqReg, 0x40)
                time.sleep(0.002)
                released = irq.high()
                if high and not low and released and asserted:
                    self.mode = "irq"
            finally:
                c.Write_MFRC522(c.CommIEnReg, 0)
                c.Write_MFRC522(c.CommIrqReg, 0x7f)
                if flags:
                    c.Write_MFRC522(c.CommIrqReg, 0x80 | flags)
                c.Write_MFRC522(c.CommIEnReg, enable)
            irq.drain()
        except (RuntimeError, ValueError, OSError, ImportError) as exc:
            self.mode = "poll"
            LOG.warning("RFID IRQ unavailable; using timed polling (%s)", type(exc).__name__)
        if self.mode != "irq":
            self._release_gpio()
            LOG.info("RFID IRQ not verified; using timed polling")

    def _release_gpio(self):
        if self._gpio_owned:
            self.irq.close()
            self._gpio_owned = False

    def disable_irq(self):
        self._release_gpio()
        self.mode = "poll"

    def close(self):
        try:
            # Keep active-low polarity with all sources disabled, releasing
            # the open-drain IRQ line instead of leaving it asserted.
            self.chip.Write_MFRC522(self.chip.CommIEnReg, 0x80)
            self.chip.Write_MFRC522(self.chip.CommIrqReg, 0x7f)
        finally:
            self.disable_irq()

    def __call__(self, command, data):
        c = self.chip
        if command == c.PCD_AUTHENT:
            enabled, wanted = 0x13, 0x10
        elif command == c.PCD_TRANSCEIVE:
            enabled, wanted = 0x33, 0x30
        else:
            raise ValueError("unsupported reader command")
        c.Write_MFRC522(c.CommandReg, c.PCD_IDLE)
        if self.mode == "irq":
            try:
                self.irq.drain()
            except (OSError, RuntimeError, ValueError):
                self.disable_irq()
                LOG.warning("RFID IRQ event queue unavailable; using timed polling")
        c.Write_MFRC522(c.CommIEnReg, 0x80 | enabled)
        c.Write_MFRC522(c.CommIrqReg, 0x7f)
        c.SetBitMask(c.FIFOLevelReg, 0x80)
        for value in data:
            c.Write_MFRC522(c.FIFODataReg, value)
        c.Write_MFRC522(c.CommandReg, command)
        if command == c.PCD_TRANSCEIVE:
            c.SetBitMask(c.BitFramingReg, 0x80)
        deadline = time.monotonic() + self.timeout
        flags = 0
        low_checks = 0
        try:
            while time.monotonic() < deadline:
                flags = c.Read_MFRC522(c.CommIrqReg)
                if flags & (wanted | 0x03):
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if self.mode == "irq":
                    try:
                        if self.irq.high():
                            edge = self.irq.wait(remaining)
                            if not edge:
                                # The wire may have been removed after startup.
                                self.disable_irq()
                                LOG.warning("RFID IRQ timed out; using timed polling")
                        else:
                            # The edge may arrive between the register read and
                            # GPIO read; allow it to settle before declaring a
                            # stuck line, with a sleep to avoid spinning.
                            low_checks += 1
                            if low_checks >= 3:
                                self.disable_irq()
                                LOG.warning("RFID IRQ stuck asserted; using timed polling")
                            else:
                                time.sleep(min(self.poll_delay, remaining))
                    except (RuntimeError, ValueError, OSError):
                        self.disable_irq()
                        LOG.warning("RFID IRQ wait failed; using timed polling")
                else:
                    time.sleep(min(self.poll_delay, remaining))
            # Read once after a missed edge or timeout; register state is the
            # authority, not the GPIO notification itself.
            flags = c.Read_MFRC522(c.CommIrqReg)
            if not flags & (wanted | 0x03) or c.Read_MFRC522(c.ErrorReg) & 0x1b:
                return c.MI_ERR, [], 0
            if flags & 0x01:
                return c.MI_NOTAGERR, [], 0
            if not flags & wanted:
                return c.MI_ERR, [], 0
            if command != c.PCD_TRANSCEIVE:
                return c.MI_OK, [], 0
            size = c.Read_MFRC522(c.FIFOLevelReg)
            last_bits = c.Read_MFRC522(c.ControlReg) & 7
            bits = (size - 1) * 8 + last_bits if last_bits and size else size * 8
            data = [c.Read_MFRC522(c.FIFODataReg) for _ in range(min(size, c.MAX_LEN))]
            return c.MI_OK, data, bits
        finally:
            c.ClearBitMask(c.BitFramingReg, 0x80)
