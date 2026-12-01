from __future__ import annotations

import signal

import pytest

from gway_rfid import service
from gway_rfid.core import Tag


def test_invalid_poll_interval() -> None:
    with pytest.raises(ValueError, match="interval"):
        service.run(interval=0)


def test_service_closes_reader_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    class Reader:
        closed = False

        def open(self) -> None:
            pass

        def scan(self) -> None:
            raise RuntimeError("reader lost")

        def close(self) -> None:
            self.closed = True

    reader = Reader()
    monkeypatch.setattr(signal, "signal", lambda *_: None)
    with pytest.raises(RuntimeError, match="reader lost"):
        service.run(reader=reader)
    assert reader.closed


def test_main_uses_configured_bcm_irq(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}
    monkeypatch.setenv("GWAY_RFID_IRQ_GPIO", "4")
    monkeypatch.setattr("sys.argv", ["gway-rfid-service"])
    monkeypatch.setattr(service, "run", lambda **kwargs: seen.update(kwargs))
    service.main()
    assert seen["irq_gpio"] == 4


def test_main_uses_no_irq_without_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}
    monkeypatch.delenv("GWAY_RFID_IRQ_GPIO", raising=False)
    monkeypatch.setattr("sys.argv", ["gway-rfid-service"])
    monkeypatch.setattr(service, "run", lambda **kwargs: seen.update(kwargs))
    service.main()
    assert seen["irq_gpio"] is None


def test_blocking_card_read_does_not_look_like_removal(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [0.0]
    tag = Tag(bytes.fromhex("01020304"))

    class Reader:
        scans = iter([tag, None, tag, None, None, None, None])
        def open(self): pass
        def close(self): pass
        def scan(self):
            try:
                return next(self.scans)
            except StopIteration:
                raise RuntimeError("finished")

    class Interaction:
        scans = 0
        removals = 0
        def scanned(self, uid, at):
            self.scans += 1
            clock[0] += 3.0
        def removed(self): self.removals += 1
        def held(self, uid, at): pass
        def close(self): pass

    interaction = Interaction()
    monkeypatch.setattr(signal, "signal", lambda *_: None)
    monkeypatch.setattr(service.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(service.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    with pytest.raises(RuntimeError, match="finished"):
        service.run(interval=0.5, reader=Reader(), interaction=interaction)
    assert interaction.scans == 1
    assert interaction.removals == 1
