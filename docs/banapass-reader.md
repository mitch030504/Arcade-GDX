# The Banapass card reader: virtual card and the physical path

The loader (`bngrw.dll`) is the game's card-reader library, so it decides what
card the game sees. There are two sources, selected by `[Card] Reader` in
`mkdxhook.ini`:

| `Reader` | What the game gets |
|---|---|
| `virtual` (default) | The Banapass card the settings window manages: `[Card] AccessCode` / `ChipId` / `Name`, delivered when the game asks and the player presses the Card key or **Encostar cartão**. Progress is kept by the local server in `recompdata/cards/<access>.json`. Nothing changes here. |
| `pn53x` | A card read from a physical PN532/PN53x reader (USB serial), or from the simulated reader. The virtual card is **not** used while this is set. |

The physical path is software above the reader transport, ported from the main
project's `systemes3recomp/src/runtime/card_phys.c`:

```
PN53x transport -> InListPassiveTarget -> authenticate sector 0 (key A 60 90 D0 06 32 F5)
                 -> read block 0/1 -> NBGIC record decode (Blowfish + XOR) -> 168-byte bngrw block
```

A card is an ordinary MIFARE Classic 1K. Block 1 holds the record the game
judges: version word `0x0200`, `NBGIC` + generation digit, an eight-byte
Blowfish block and an XOR check byte. Generations 6 and 7 are the only ones the
game's three validators all accept. The 20-digit access code printed on a card
is not in blocks 0/1: it is `[Card] AccessOverride` when supplied, otherwise a
deterministic value derived from block 0 (and the log says which).

## Configuration

```ini
[Card]
Reader = pn53x
; a real reader:
ReaderPort = COM4
; or the simulated one, optionally backed by a file:
; ReaderPort = sim
; ReaderPort = sim:C:\ArcadeGDX\card.mfd
; optional, for the Blowfish check:
KeyDll = C:\ArcadeGDX\bngrw_original.dll
; optional access code override:
AccessOverride = 30764352518498791337
```

Relative paths are resolved from the game folder. `[Card] Reader` values other
than `pn53x` mean `virtual`, so a typo cannot silently take the player's card
away.

### Transports

| `ReaderPort` | Transport |
|---|---|
| `sim` | Simulated PN53x over an in-memory MIFARE Classic 1K image (a blank cabinet card: Namco keys in every sector, an `NBGIC6` record). |
| `sim:PATH` | The same, backed by a raw 1024-byte MIFARE image at `PATH`. A missing file is created blank; every successful block write is saved. This is the file-backed card image: the full insert/read/authenticate/write flow runs with no hardware. |
| `COM4`, `COM10` | A PN532 HSU on that COM port (115200 8N1, `\\.\COMxx` under Wine). This is the real USB reader. |
| `/dev/ttyUSB0` | The same on a Linux host build. |
| `pcsc...` | Refused by name: this fork does not compile the optional PC/SC transport. |

The reader wakes a PN532 that is powered down (`55 55` + 14 zeros), sends
`SAMConfiguration`, and then polls at most four times a second
(`AGDX_CARD_PHYS_INTERVAL_MS` overrides). A card is delivered once per
insertion: the same card sitting in the field is not delivered again until it
is removed. `AGDX_TRACE_CARD_PHYS=1` prints every PN53x command and reply.

### Keys

The eight generation keys live in the game's original `bngrw.dll` (eight
`0x88`-byte entries, `NBGIC0`..`NBGIC7`). Arcade GDX replaces that DLL with the
loader, so the original is normally not in the game folder; without
`KeyDll` the card is still identified by block 0 and its clear-text record
signature, but the Blowfish check cannot run. Point `KeyDll` at a copy of the
original DLL to enable it.

## The simulated reader

`sim` is a real PN53x command handler over a MIFARE Classic 1K image, not a
stub that always says yes:

- `InListPassiveTarget` reports the UID and SAK from the image (or none when
  the card is absent);
- authentication is checked against the sector trailer's key A/B;
- reads and writes require an authenticated sector; block 0 is read-only;
- a fault can be injected for the error paths: no response (timeout), a bad
  frame prefix, a short reply, or an auth/read/write status failure.

The image is the standard raw 1024-byte dump (16 sectors x 4 blocks x 16
bytes), so an existing MIFARE image can be dropped in.

## Tests

```sh
sh hook/test/run.sh        # includes card_phys_test
```

`hook/test/card_phys_test.c` covers, without hardware: discovery and card
presence, block 0/1 reads, authentication (including a wrong key), record
decode (valid, bad XOR, rejected generation, non-NBGIC), block write and
read-back, block 0 refusal, write without auth, out-of-range blocks, timeout /
bad prefix / short reply / status faults, the bngrw key-table scanner, the
168-byte block fields, file-backed persistence across a reload, the device tap
latch, `[Card] Reader` parsing, and the real serial transport on a pty
(framing, ACK, wake-up).

## Claim boundary

Proven here: the protocol, authentication, record decode, block build, block
write, the simulated transport and the serial framing, all in host tests.
Remaining: no physical PN532 or Banapassport was attached on this host, so an
in-game tap with real hardware is not claimed; the game-facing URL write-back
(`BngRwReqSendUrlTo`) is still answered without writing to the card (the local
server keeps progress); PC/SC is not compiled in this fork.
