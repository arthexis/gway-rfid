from __future__ import annotations

from gway_rfid.irq_exchange import Exchange


class Chip:
    PCD_IDLE, PCD_AUTHENT, PCD_TRANSCEIVE = 0, 14, 12
    CommIEnReg, CommIrqReg, CommandReg = 2, 4, 1
    FIFOLevelReg, FIFODataReg, BitFramingReg = 10, 9, 13
    ErrorReg, ControlReg, MAX_LEN = 6, 12, 16
    MI_OK, MI_NOTAGERR, MI_ERR = 0, 1, 2

    def __init__(self):
        self.regs = {2: 0, 4: 0, 6: 0, 10: 0, 12: 0}
        self.result = 1
        self.data = []

    def Write_MFRC522(self, reg, value):
        if reg == 4:
            if value & 0x80:
                self.regs[4] |= value & 0x7f
            else:
                self.regs[4] &= ~value
        elif reg == 9:
            pass
        else:
            self.regs[reg] = value
            if reg == 1 and value in (12, 14):
                self.regs[4] |= self.result

    def Read_MFRC522(self, reg):
        if reg == 9:
            return self.data.pop(0)
        return self.regs.get(reg, 0)

    def SetBitMask(self, reg, bits):
        if reg != self.FIFOLevelReg:
            self.regs[reg] = self.regs.get(reg, 0) | bits

    def ClearBitMask(self, reg, bits):
        self.regs[reg] = self.regs.get(reg, 0) & ~bits


class GPIO:
    def __init__(self, chip, wired=True):
        self.chip, self.wired, self.cleaned = chip, wired, False

    def open(self): pass
    def high(self):
        return not (self.wired and self.chip.regs[2] & 0x40 and self.chip.regs[4] & 0x40)
    def drain(self): pass
    def close(self): self.cleaned = True


def test_irq_probe_verifies_wire_and_restores_registers(monkeypatch):
    monkeypatch.setattr('gway_rfid.irq_exchange.time.sleep', lambda _: None)
    chip = Chip()
    chip.regs[2], chip.regs[4] = 0x80, 0x14
    gpio = GPIO(chip)
    exchange = Exchange(chip, gpio)
    exchange.open()
    assert exchange.mode == 'irq'
    assert chip.regs[2] == 0x80 and chip.regs[4] == 0x14
    exchange.close()
    assert gpio.cleaned


def test_unwired_input_falls_back_and_releases_gpio(monkeypatch):
    monkeypatch.setattr('gway_rfid.irq_exchange.time.sleep', lambda _: None)
    chip = Chip()
    gpio = GPIO(chip, wired=False)
    exchange = Exchange(chip, gpio)
    exchange.open()
    assert exchange.mode == 'poll' and gpio.cleaned


def test_no_card_and_received_frame():
    chip = Chip()
    exchange = Exchange(chip)
    assert exchange(chip.PCD_TRANSCEIVE, [0x26])[0] == chip.MI_NOTAGERR
    chip.result = 0x20
    chip.regs[10], chip.regs[12], chip.data = 2, 0, [0x04, 0x00]
    assert exchange(chip.PCD_TRANSCEIVE, [0x26]) == (chip.MI_OK, [0x04, 0x00], 16)


def test_error_and_missing_completion_do_not_report_success():
    chip = Chip()
    exchange = Exchange(chip, timeout=0.002, poll_delay=0.001)
    chip.result = 0
    assert exchange(chip.PCD_TRANSCEIVE, [0x26])[0] == chip.MI_ERR
    chip.result, chip.regs[6] = 0x20, 0x08
    assert exchange(chip.PCD_TRANSCEIVE, [0x26])[0] == chip.MI_ERR


def test_lost_irq_reverts_to_polling():
    chip = Chip()
    gpio = GPIO(chip)
    gpio.wait = lambda *_args, **_kwargs: False
    exchange = Exchange(chip, gpio, timeout=0.002)
    exchange.mode, exchange._gpio_owned = 'irq', True
    chip.result = 0
    assert exchange(chip.PCD_TRANSCEIVE, [0x26])[0] == chip.MI_ERR
    assert exchange.mode == 'poll' and gpio.cleaned


def test_irq_claim_failure_falls_back_without_releasing_other_consumer():
    chip = Chip()
    gpio = GPIO(chip)
    def busy():
        raise OSError('line busy')
    gpio.open = busy
    exchange = Exchange(chip, gpio)
    exchange.open()
    assert exchange.mode == 'poll'
    assert not gpio.cleaned


def test_startup_event_drain_failure_downgrades_and_releases(monkeypatch):
    monkeypatch.setattr('gway_rfid.irq_exchange.time.sleep', lambda _: None)
    chip = Chip()
    gpio = GPIO(chip)
    def fail_drain():
        raise OSError('queue failed')
    gpio.drain = fail_drain
    exchange = Exchange(chip, gpio)
    exchange.open()
    assert exchange.mode == 'poll' and gpio.cleaned


def test_close_disables_interrupt_and_releases_gpio():
    chip = Chip()
    gpio = GPIO(chip)
    exchange = Exchange(chip, gpio)
    exchange._gpio_owned = True
    chip.regs[4] = 0x40
    exchange.close()
    assert chip.regs[2] == 0x80 and chip.regs[4] == 0
    assert gpio.cleaned
