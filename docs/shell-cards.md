# Shell programs stored on RFID cards

A shell card contains the complete UTF-8 POSIX shell program, not a UID lookup
or a reference to a host-local script. Pipelines, quoting, redirections and
multiple lines are preserved byte-for-byte. The card also carries its issuer,
label, timeout and Ed25519 signature. Copying those data blocks to a different
UID preserves the program and signature.

This opt-in capability implements issue #22. It is separate from the managed
`argv` envelope in codec.py and from observation-only scanner issues #9/#13.
The observer acknowledges a presentation on the local LCD and with a sound.
The command label is displayed with a `HOLD` hint; once a held read starts,
`READING...` and then a block progress bar stay visible until the result.
The bar measures blocks attempted, not blocks successfully read; a partial
result is identified separately.
A quick scan only reads card information. A continuously held card is reread
after six seconds and runs once per presence only when the signed content is
valid and the issuer is trusted. No UID-to-command database is used.

On a held presentation the observer attempts a raw Classic 1K read independently
of command decoding, including for unrecognized or untrusted cards. Readable
blocks are kept in `~/.local/state/gway-rfid/inventory/cards.sqlite3` (private to
the service account); `gway-rfid inventory` lists IDs, content hashes, readable
block counts, first/last seen and appearances. Pass `--include-blocks` only when
the potentially sensitive data should be displayed. Keep the card in place until
the LCD shows `READ SAVED` or `PARTIAL SAVED`. Brief scans cannot be counted against a content version
because the content has not been read. Repeated held reads count once per
presentation and UID plus SHA-256 of the numbered readable blocks identifies a
version. Missing blocks are represented explicitly in the hash, so a partial
read is a separate partial version, not proof that the card was rewritten.
No entry is made if no block is readable. Only supported Classic 1K block reads
with the configured card access key are attempted; access restrictions, other
card types, removal and masked trailer keys may prevent a full copy. The
inventory is never used to authorize a command and encrypted card payloads
remain encrypted in the stored copy.

## Format

The existing 16-byte `GWY1` header is unchanged. `flags=1` means a signed shell
program and `flags=3` means an AES-256-GCM encrypted signed shell program.
Other flags are rejected. The existing managed
`argv` decoder rejects the shell envelope's fields. Payload blocks begin at
block 2, skip sector trailers, and occupy only the declared length. The Classic
1K layout provides 736 bytes for the *entire signed envelope*. Script capacity
is lower and depends on the label and issuer lengths. Oversized programs fail
before image creation or physical-reader access. Programs are never silently
truncated or replaced with a local path. Encryption adds 28 bytes (a random
12-byte nonce and a 16-byte authentication tag) to the signed envelope. The
encryption context authenticates the format version and flags. An Ed25519
signature is still checked after decryption; encryption is not the signature.

Canonical CBOR map, shown here conceptually as JSON:

```json
{
  "v": 1,
  "kind": "shell",
  "script": "printf '%s\\n' 'hello world' | tr a-z A-Z\n",
  "issuer": "operations",
  "label": "HELLO",
  "timeout": 30,
  "sig": "64 binary Ed25519 signature bytes on the wire"
}
```

The signature covers `b"gway-rfid:shell:v1\x00"` followed by the canonical map
without `sig`. This domain separation prevents reuse of an ordinary managed
command signature. UID is deliberately excluded. Header content ID remains the
first 64 bits of SHA-256 over the complete signed payload; it is a corruption
check, never an authentication substitute. Version must be integer 1; timeout
must be an integer from 1 through 300 seconds. Unknown fields, malformed CBOR,
noncanonical representations, invalid UTF-8 and NUL-containing scripts fail.

Writes invalidate the header, write and verify each required data block, then
commit and verify the header. Manufacturer block 0 and sector trailers are
never written. Failures during payload writing leave an invalid header.
MFRC522 writes authenticate and read back each data block. A write is not a
whole-card backup; sector access keys are not changed.

## Writer and reader trust

Only writers need the private key. Reader nodes need an explicitly supplied
trust directory containing `<issuer>.pem` Ed25519 public keys. Issuer names are
restricted to 1–32 letters, digits, underscores or hyphens, starting with a
letter or digit. Revocation is removal of the public-key file: each explicit
run reloads trust and rechecks the signature; there is no trusted UID cache.

For a test writer, prepare keys outside the checkout (never put credentials or
private keys in a command program):

```sh
umask 077
mkdir -p ~/.config/gway-rfid/writer ~/.config/gway-rfid/trusted-shell-issuers
openssl genpkey -algorithm ED25519 -out ~/.config/gway-rfid/writer/operations.pem
openssl pkey -in ~/.config/gway-rfid/writer/operations.pem -pubout \
  -out ~/.config/gway-rfid/trusted-shell-issuers/operations.pem
```

Create `program.sh` containing the complete program you want to store, for
example `date -u > /tmp/gway-card-demo.txt`.

## Hardware-free image workflow

```sh
gway-rfid command write --image /tmp/command-card.bin \
  --script-file program.sh --issuer operations --label DEMO \
  --signing-key ~/.config/gway-rfid/writer/operations.pem

gway-rfid command inspect --image /tmp/command-card.bin \
  --trusted-issuers ~/.config/gway-rfid/trusted-shell-issuers

gway-rfid command run --image /tmp/command-card.bin \
  --trusted-issuers ~/.config/gway-rfid/trusted-shell-issuers
```

Images are exactly 1024 bytes and newly created with permissions `0600`.
Replacing an existing image requires `--overwrite`. Inspection reports metadata
and signature status; program text is hidden unless `--show-script` is supplied.
Unverified inspection is supported without a trust directory and explicitly
reports `verified: false`. Inspection never executes.

## Physical cards

For a physical write, use a disposable Classic 1K card and select either
`--reader mfrc522 --current --overwrite` or
`--reader mfrc522 --uid HEX --overwrite`. The observer is cooperatively paused
while the tool holds its exclusive reader lock, then resumed on exit. The
observer also recovers after an unexpected writer exit. Keep the card in place
until the write and readback finish. See the backup requirements below.

Default block access uses the factory key A. For a different provisioned key,
use `--card-key-file /protected/path` containing exactly six raw bytes and
`--card-key-type A` or `B`. Access keys never appear in command arguments or
normal output. No key probing or access-bit rewriting is performed.

## Execution contract

`command run` and an observer hold are trusted-code execution as the invoking non-root user.
It is **not a sandbox**. A trusted issuer may execute arbitrary code with that
account's filesystem and network permissions. Signature verification does not
prove a program is harmless. Keep the trust directory and writer key under
operator control; do not grant its keys to unknown writers.

Execution refuses root, verifies the current trust/signature, then starts fixed
`/bin/sh -s` with the program on stdin, a working directory of `/`, and only
`PATH=/usr/local/bin:/usr/bin:/bin` and `LANG=C.UTF-8` in the environment. Neither
program text nor caller credentials enter process arguments. Stdout and stderr
are discarded rather than retained in reports. Programs must write intended
artifacts explicitly. Exit status is returned as JSON and as the CLI status.

The effective timeout is the smaller of the signed timeout and the local
`--max-timeout` (default 30, maximum 300 seconds). On timeout or completion,
remaining children in the process group are killed and the shell is reaped.
This does not constrain a trusted program that deliberately creates a separate
session. A hold is attempted once per continuous observed presence; removing
and re-presenting a card can run it again. A process restart can also treat a
still-present card as a new presence. If another card command is running, a
new hold reports busy rather than silently queueing or starting another command.

## Encrypted cards and safe physical writing

An optional owner-private raw 32-byte AES key is passed as
`--encryption-key-file`. The writer also needs the issuer's Ed25519 private
key. A reader needs the same AES key and the issuer's trusted Ed25519 public
key; never copy private keys or card backups into a repository. The observer
loads `~/.config/gway-rfid/card-encryption.key` for encrypted cards and public
issuer files from `~/.config/gway-rfid/trusted-shell-issuers/`. It fails closed
if keys are missing, unsafe, invalid, or revoked. Signed-only cards remain
supported. Script text is passed through an anonymous memory file on Linux;
the label is displayed only after signature verification.

For physical writes, add `--current --overwrite` to select the card currently
on the reader, or `--uid HEX --overwrite` to wait for an exact presented UID.
`--wait-seconds` bounds the latter wait. The tool coordinates exclusively with
the observer and rechecks identity during backup and writing. Before the first
write, it reads all 64 blocks and fsyncs an owner-only backup in
`~/.local/state/gway-rfid/backups/` (or `--backup-dir`); an unreadable block
aborts the write. Classic cards may hide sector keys on read, so even a complete
readable-block backup cannot restore unreadable keys or guarantee a card clone.
Backups can contain sensitive data and are not a card registry.

## Validation boundaries

CI uses generated test keys, memory transports, card images, fake MFRC522
hardware and harmless local shell programs. No test accesses live SPI, changes
services or writes a physical tag. Field acceptance still needs a disposable
card tamper rejection and portability to a second node. An operator-authorized
disposable-card encrypted write, verified readback, and harmless held-command
execution were separately observed on gway-001. Do not infer field results
from CI or merge status.
