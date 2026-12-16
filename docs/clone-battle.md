# Clone battles in Arcade GDX (E7)

Clone battles let a Banapass card record a **clone** — its identity, kart
loadout, driving style and a bounded trace — that another seat can later
face. This is the fork port of the main project's E8 independent clone
plane (`services/mkdx_auth/clone.py`, `guest_avatar.py`, `tools/world/clone.py`,
`tools/re/clone_guest.py`; main-project doc `docs/plans/clone-battle.md`).

> The record schema is **ours**: `mkdx-clone/1`. It is not TeknoParrot's
> clone schema/service, not an All.Net packet and not a captured retail
> `/avatar/getData` body. There is no interop claim.

## Proven vs. live gaps

| Piece | Status in the fork |
| --- | --- |
| Guest element decode: `/avatar/getData` `reply[1]` is an array of 24-element clones; element → 0xA8 source record → 0x9C runtime record (`0x705870` parser, `0x7602F0` materialiser, style ×0.001, item levels **not** copied) | **Proven** (decoded in the main project; ported 1:1 into `agdx/clone.py`, host-tested) |
| `mkdx-clone/1` record validation, one active clone per owner, stable `clone_id`, revision bumps, challenge counters/history, owner-scoped delete | **Proven** (host tests, `tests/test_clone.py`; main-project two-profile service test is the reference) |
| Save / import / export of clone records | **Implemented** (local JSON files + CLI + GUI; see below) |
| Host-side data available to the guest clone flow | **Implemented**: `agdx/server.py` answers `/avatar/getData` from the clone store when enabled (was `[0]`/`h_default` before). Excludes the current card's own clone, newest first, capped at the guest's three 0x9C slots |
| Guest consumes the reply through `CloneLoad (sel=33)` → materialisation → `CloneBattle (sel=32)` → race handoff | **Proven in the main project** with its test-only service + forced-mode hooks. **Not re-driven in the fork** (no long game route was run for this port) |
| Dedicated clone challenge race `sel=34`, its result (`sel=45/46`) and clone-exp screens | **Live gap** — not driven in the fork; not claimed |
| Retail `/avatar/getData` capture; element 10 / runtime `+0x58` and element 23 / `0xA8+0x38` semantics | **Live gap** — structurally decoded, semantically unnamed; fork keeps the guest constructor defaults (`-1` / `"0"`) |
| `Data/RivalCarParam/Clone/*.bin` (210 files) | Authored AI parameter/scenario data, **not** player clone records; untouched |
| Multi-seat exchange over the GN world relay (`agdx/world.py`) | **Not integrated** — clone battles are a local-file plane; move records between seats with import/export (below). The GN room/matching is unchanged |

## The record: `mkdx-clone/1`

One active clone per owner. In the fork the owner is a Banapass card:
`owner_id` is the card's `access_code` (also written as `account_id`, the
main-plane name, so records move between the two implementations).
Re-recording replaces the record, keeps the stable `clone_id`
(`clone_` + first 24 hex of `sha256("mkdx-clone/1:" + owner)`), bumps
`revision` and preserves challenge counters/history.

```json
{
  "schema": "mkdx-clone/1",
  "clone_id": "clone_<24 hex>",
  "owner_id": "30764352518498791337",
  "account_id": "30764352518498791337",
  "display_name": "MARIO",
  "revision": 2,
  "identity": {
    "name": "MARIO", "rank_id": "silver", "rank_name": "Silver",
    "plate_id": "plate-silver", "plate_label": "RANK PLATE - SILVER",
    "chara": 3, "chara_type": 1, "kart": 7, "kart_color": 2,
    "avatar_id": 4, "namcam_frame": 5,
    "place_id": "JPN00123", "prefecture_id": 13,
    "honor_type_id": 1, "honor_id": 2
  },
  "loadout": {"items": [{"id": 1, "level": 2}, {"id": 14, "level": 1}, {"id": 5, "level": 3}]},
  "style": {"speed_rate": 1.10, "drift_rate": 0.90, "start_dash": 0.50, "intelligence": 2},
  "trace": {
    "course_id": "mkdx_course", "mode": 1,
    "inputs": [{"t_ms": 0, "throttle": 255, "brake": 0, "steer": 0, "buttons": 0}],
    "lines": [{"t_ms": 0, "x": 1.0, "y": 0.0, "z": 2.0, "speed": 10.0}],
    "lap_times_ms": [45000, 45500],
    "items_used": [{"t_ms": 1200, "item_id": 1}]
  },
  "source": {"schema": "mkdx-clone/1", "game": "MK_AGP3_FINAL", "game_version": "1.18.16",
             "mode": 1, "generator": "Arcade GDX clone plane (fork E7)",
             "synthetic": true, "compatibility": "none"},
  "trace_hash": "<sha256 of canonical trace>",
  "challenges": 1, "wins": 1, "losses": 0,
  "created_at": "...", "updated_at": "...",
  "synthetic": true, "compatibility": "none"
}
```

Field rules (carried over from the main project): `style` maps 1:1 to the
four runtime clone fields; trace limits are inputs ≤ 20 000, lines ≤ 2 000,
lap times ≤ 16, items used ≤ 64, `t_ms` 0..3 600 000 non-decreasing, and at
least one trace section must be non-empty. The public
`name/rank/plate` are refreshed from the owner's Banapass card on read when
the card is known (recorded game-side fields are kept). Note the guest-side
quirk: wire item **levels** are parsed into the 0xA8 record but never copied
to the 0x9C runtime record, which keeps the constructor's `1`.

### Guest element (24 fields)

`agdx/clone.py` carries `ELEMENT_FIELDS` / `RUNTIME_MAP` verbatim from the
main project (element index → 0xA8 offset → 0x9C offset, with the
materialisation notes). `record_to_element()` maps a record onto the
element: identity → elements 0–10, loadout → the three `(ItemID, ItemLv)`
pairs (11–16), rank ladder index → 17, style ×1000 → 18–21, friend flag 0,
flags `"0"`. Missing loadout slots keep the guest defaults `(-1, 1)`.

## Storage

```
recompdata/clones/<access_code>.json   ← one file per owner card
```

Each file is `{"record": {...}, "challenges_history": [...]}` (internal
wrapper); **export** writes the bare record. Writes are atomic
(temp file + `os.replace`). Corrupt files are skipped, never fatal.
A new Arcade GDX data folder inherits `clones/` from the previous one
exactly like `cards/`/`saves/` (`agdx/paths.py: carry_over`).

## Configuration

Off by default, opt-in like the main project's `--avatar-clone-file`:

```ini
[Options]
CloneBattles = 0

[Clone]
Dir =                  ; absolute path overrides recompdata/clones (AGDX_CLONE_DIR / MKDX_CLONE_DIR win)
MaxGuestClones = 3     ; 1..3, matches the guest's three 0x9C runtime slots
Enabled = 0            ; fallback only when [Options] CloneBattles is absent
```

The settings window has the same switch (**Options → Batalhas de clone /
Clone battles**) and re-reads it per request, so toggling it does not need
a server restart. When disabled — or on any store error — `/avatar/getData`
answers the guest-shaped empty reply `[0, []]` (previously `[0]`).

## CLI

```sh
python3 run.py clone record --owner <access_code> --trace trace.json \
    --style '{"speed_rate":1.1}' \
    --loadout '{"items":[{"id":1,"level":2}]}' \
    --identity '{"chara":3,"kart":7,"place_id":"JPN00123"}'
python3 run.py clone record --owner <access_code> --laps 45000,45500   # lap-only shortcut trace
python3 run.py clone list [--exclude <access_code>]
python3 run.py clone show --owner <access_code>        # or --clone clone_...
python3 run.py clone challenge --clone clone_... --account <challenger> \
    --outcome challenger_win --course mkdx_course --laps 44500
python3 run.py clone history --clone clone_...
python3 run.py clone export --owner <access_code> --out mario.clone.json
python3 run.py clone import mario.clone.json [--owner <access_code>]
python3 run.py clone to-guest mario.clone.json [--out body.json]   # or --store
python3 run.py clone decode-reply reply.json    # / layout / decode-hex <0xA8 hex> / stats
```

`record` without `--owner` uses the active `[Card] AccessCode`; `--card`
resolves identity defaults (name/rank/plate) from that card file.
All commands print JSON and exit `1` with `{"error": {...}}` on stderr for
invalid records. `--dir` overrides the clones directory.

To share a clone with another seat/installation: export on one side,
import on the other (the receiving owner wins; `clone_id` is re-derived
from it, counters/history ride along in the exported record). Importing a
main-project `mkdx_auth` export works the same way (`account_id` is
accepted as the owner; the derived `clone_id` then matches the main
project's).

## GUI

**Controls & Banapass → Batalhas de clone / Clone battles** lists the
recorded clones with their identity, item loadout, style, laps, trace hash
and win/loss record, and offers: refresh, import, export, delete, open
folder, and *record the active card's clone* from the form fields
(character/kart/colours, style in thousandths, three item slots, one lap
time). The GUI-recorded trace is a single synthetic lap — a placeholder.
Record a real driving trace with `clone record --trace ...`.

## How the guest sees it

```
Play → local server (127.0.0.1:9201) starts with the game
     → guest posts its 11-element own summary to /avatar/getData (ignored
       beyond excluding the current card)
     → server replies [0, [element, ...]] from recompdata/clones
       (newest first, without the current card's clone, ≤ MaxGuestClones)
     → guest parser 0x705870 fills the 0xA8 vector; CloneLoad 0x7602F0
       materialises up to three 0x9C records for CloneBattle
```

**Next gate (live):** a fork game route through `sel=21 (mode 1) → 29 →
30 → 31 → 60 → 36 → 33 → 32 → 37 → 40` against this server, then the
dedicated `sel=34` challenge race and result/exp screens. Until that route
is run, in-game clone battles in the fork are *wired but not live-claimed*.
