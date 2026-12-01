from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gway_rfid.card_interaction import CardInteraction
from gway_rfid.core import Tag
from gway_rfid.shell_cards import ShellProgram, encode_program, encrypt_program, write_program
from gway_rfid.storage import MemoryBlockTransport


def make_interaction(monkeypatch, tmp_path):
    reader = Mock()
    feedback = Mock()
    interaction = CardInteraction(reader, feedback, trust_dir=tmp_path,
                                  encryption_key=tmp_path / "missing", hold_seconds=6)
    program = SimpleNamespace(label="REBOOT TEST")
    read = Mock(return_value=(program, b"signed bytes"))
    monkeypatch.setattr(interaction, "_read_verified", read)
    monkeypatch.setattr("gway_rfid.card_interaction.wait_for_card", lambda *_: Tag(bytes.fromhex("01020304")))
    execute = Mock(return_value=0)
    monkeypatch.setattr("gway_rfid.card_interaction.load_automatic_trust", lambda _: {})
    monkeypatch.setattr("gway_rfid.card_interaction.execute_program", execute)
    return interaction, feedback, read, execute


def test_quick_scan_never_executes(monkeypatch, tmp_path):
    interaction, feedback, read, execute = make_interaction(monkeypatch, tmp_path)
    interaction.scanned("01020304", 10)
    interaction.held("01020304", 15.9)
    interaction.removed()
    assert read.call_count == 1
    execute.assert_not_called()
    feedback.scanned.assert_called_once_with("01020304")
    feedback.show.assert_called_with("01020304", "REBOOT TE | HOLD")


def test_hold_rereads_and_executes_once_per_presentation(monkeypatch, tmp_path):
    interaction, _feedback, read, execute = make_interaction(monkeypatch, tmp_path)
    interaction.scanned("01020304", 10)
    interaction.held("01020304", 16)
    interaction.close()
    interaction.held("01020304", 17)
    assert read.call_count == 2
    assert execute.call_count == 1
    interaction.removed()
    interaction.scanned("01020304", 20)
    interaction.held("01020304", 26)
    interaction.close()
    assert execute.call_count == 2


def test_changed_card_never_executes(monkeypatch, tmp_path):
    interaction, feedback, _read, execute = make_interaction(monkeypatch, tmp_path)
    monkeypatch.setattr("gway_rfid.card_interaction.wait_for_card", lambda *_: Tag(b"other"))
    interaction.scanned("01020304", 10)
    interaction.held("01020304", 16)
    execute.assert_not_called()
    feedback.show.assert_called_with("01020304", "CARD REMOVED")


def test_untrusted_or_unreadable_card_never_executes(monkeypatch, tmp_path):
    interaction, feedback, read, execute = make_interaction(monkeypatch, tmp_path)
    read.side_effect = ValueError("invalid signature")
    interaction.scanned("01020304", 10)
    interaction.held("01020304", 16)
    interaction.held("01020304", 17)
    assert read.call_count == 2
    execute.assert_not_called()
    feedback.show.assert_called_with("01020304", "NOT TRUSTED")


def test_actual_encrypted_signed_content_runs_only_on_hold(monkeypatch, tmp_path):
    key = Ed25519PrivateKey.generate()
    trust = tmp_path / "trusted"
    trust.mkdir(mode=0o700)
    (trust / "ops.pem").write_bytes(key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    secret = tmp_path / "encryption"
    secret.write_bytes(b"Z" * 32)
    secret.chmod(0o600)
    image = MemoryBlockTransport()
    program = ShellProgram("echo safe", "ops", "TEST", 10)
    write_program(image, encrypt_program(encode_program(program, key), b"Z" * 32), encrypted=True)
    reader = Mock()
    reader.read_block.side_effect = lambda block, *_a, **_k: image.read_block(block)
    reader.scan.return_value = Tag(bytes.fromhex("01020304"))
    feedback = Mock()
    interaction = CardInteraction(reader, feedback, trust_dir=trust, encryption_key=secret)
    execute = Mock(return_value=0)
    monkeypatch.setattr("gway_rfid.card_interaction.execute_program", execute)
    interaction.scanned("01020304", 0)
    execute.assert_not_called()
    feedback.show.assert_called_with("01020304", "TEST | HOLD")
    interaction.held("01020304", 6)
    interaction.close()
    assert execute.call_count == 1


def test_unsafe_trust_directory_rejects_automatic_commands(tmp_path):
    import pytest
    from gway_rfid.shell_cards import load_automatic_trust
    tmp_path.chmod(0o777)
    with pytest.raises(PermissionError):
        load_automatic_trust(tmp_path)


def test_automatic_trust_rejects_symlinked_issuer(tmp_path):
    import pytest
    from gway_rfid.shell_cards import load_automatic_trust
    (tmp_path / "issuer.pem").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        load_automatic_trust(tmp_path)
