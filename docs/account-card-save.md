# Account-backed fork-card saving across machines (C3)

Status: the fork-side server path is implemented and host-tested.  A card
saved on host A is restored on host B through a real local `/mkdx/v1`
service, and the local Banapass server on B answers the guest's
`/player/getData` from the restored card JSON.  This is the fork's own
service, not TeknoParrot Card Saving Online, not a Namco All.Net/AMAuthd
service, and it makes no interoperability claim.

- Code: `agdx/account_service.py` (service + SQLite store),
  `agdx/identity.py` (client, sync rules, CLI), `agdx/play.py` (opt-in
  session hooks).
- Tests: `tests/test_account_sync.py` (8 integration cases) plus
  `tests/test_identity.py`; full fork suite 262 tests OK.
- Config: `[Account] ServiceUrl`, `[Account] CardSync`, `[Account] CACert` in
  `mkdxhook.ini` (also editable in the settings window, tab
  **☁ Conta e sincronização**).

## 1. What moves

The fork card is a JSON document (`recompdata/cards/<access>.json`), not an
MKBP image.  The service stores the **whole document** per account: the
guest's `data.player_save`, the card AMID/name/chip/access code and the
embedded `identity` sub-document (account id, OnlineName, counters and the
card-save revision/hash).  A second machine therefore restores both the card
identity and the progress the guest reads.

Two hashes are kept per stored revision:

- `card_sha256` — the whole stored document (canonical JSON);
- `save_sha256` — the saved-progress view (`agdx/identity.py`,
  `card_save_sha256`): access/chip/AMID/player name/data payload with the
  server's `*_time` stamps excluded.

The progress view is the idempotency key: replaying an identical guest save
with only new timestamps never advances the revision.

## 2. Service

Run it with:

```sh
python3 run.py identity serve --bind 127.0.0.1 --port 8080
# data: <data>/account-service/account.db (SQLite, WAL)
```

The service answers the fork's existing `/mkdx/v1` identity subset
(`accounts`, `identity/login`, `identity`, `identity/plates`,
`identity/result`, `identity/card`, `accounts/{id}/cards`) and the fork-card
save route:

| Method and path | Result |
|---|---|
| `GET /mkdx/v1/accounts/{id}/card-save` | `200` `{account_id, revision, format, card, card_sha256, save_sha256, access_code, chip_id, updated_at, backups}`; `401` no/invalid token; `403` token belongs to another account; `404` no saved card |
| `POST /mkdx/v1/accounts/{id}/card-save` | `200` the accepted snapshot plus `"idempotent"`; `409 card_save_conflict` with `current_revision`/`current_save_sha256`; `409 card_mismatch`; `422` malformed card/format/revision |

The upload body is:

```json
{
  "card": {"access_code": "3076...", "chip_id": "7F5C...", "data": {}},
  "format": "arcadegdx-card/1",
  "expected_revision": 1
}
```

`format` is optional and defaults to `arcadegdx-card/1`.

Authentication is the account's Bearer token from `identity/login` (stored
only as a SHA-256 digest in `account_tokens`).  A token is always scoped to
one account.  The first accepted save for an account binds the card
(chip + access code) if none is bound yet; later saves must match the bound
card.

## 3. Revision, conflict and replay rules

- First upload uses `expected_revision: 0`; the service stores revision 1.
- Changed progress with `expected_revision` equal to the stored revision is
  accepted and stores revision+1.
- Changed progress with a stale revision is **not** applied: `409
  card_save_conflict` carries the current revision and hashes.
- Replaying the stored progress is `200` with `"idempotent": true` and the
  current revision, even with a stale revision; it never increments twice.
  A metadata-only change (for example OnlineName) with the same progress view
  updates the document without a revision bump.
- Every save runs in one `BEGIN IMMEDIATE` SQLite transaction, so the
  revision check and the write are atomic.  A rejected upload leaves the
  previous row untouched.
- Replaced revisions go to `card_save_backups` (last 5 per account).  The
  `backups` field of a snapshot lists them.

## 4. Client

```sh
python3 run.py identity login --service http://host:8080 --name MARIO --pin 1234
python3 run.py identity sync-push --active
python3 run.py identity sync-pull
python3 run.py identity sync-status
```

`sync-push` stamps the card's own save revision/hash first (one bump for a
changed guest payload), writes the card atomically, then uploads it with the
last service revision this machine saw (`<data>/card-sync.json`, keyed by
access code; it contains no token).  A `409` is surfaced as a conflict, not
retried as an overwrite.

`sync-pull` verifies the service document against both returned hashes and
writes it atomically.  It refuses to discard a local card that is different
or that changed since the last sync unless `--force` is given; the replaced
file is copied to `cards/backup/cardsync-<time>/` first.

Automatic sync is **off by default**.  With:

```ini
[Account]
ServiceUrl = http://host:8080
CardSync = 1
```

the play flow downloads the active card before the session starts (also
before the world seat resolves its OnlineName) and uploads it after the game
exits.  Without the opt-in, a service URL and a stored token, no network is
attempted.  A sync failure is printed and never blocks play.

### Settings window

`run.py --config` → tab **☁ Conta e sincronização** (`AccountSyncTab` in
`agdx/config.py`) edits the same settings without the CLI:

| Control | What it does |
|---|---|
| *URL do serviço* | `[Account] ServiceUrl` (saved when the field is committed). |
| *Sincronizar o cartão ativo ao entrar e sair do jogo (CardSync)* | `[Account] CardSync`; off by default. |
| *CA do serviço (PEM)* + *Procurar…* | `[Account] CACert`; empty = system trust. |
| *Conta* / *PIN* / *Entrar* / *Criar conta* | Login or account creation; the bearer token goes to `<data>/identity.token.json` (0600) and is never shown, put in the INI or put in a card. |
| *Apagar token guardado* | Removes that token file (logout). |
| Status block | Opt-in state, service, CA, token presence + account id, active card, local card revision, last synced revision/time, remote revision once checked, and the conflict state. |
| *Verificar serviço* | Reads the account's card-save revision from the service (no card change). |
| *Enviar (push)* / *Baixar (pull)* | Confirmation first, then the same `sync_push`/`sync_pull` as the CLI in a worker thread with a progress dialog and an error/conflict dialog. *Forçar o pull* is the CLI's `--force`. |

The token is only ever displayed as "stored/not stored" (plus the public
account id); the PIN field is a password field and is cleared after use.

### TLS trust

The client keeps certificate verification on.  By default it uses Python's
trust store: the OS CA bundle, or `SSL_CERT_FILE`/`SSL_CERT_DIR` when set.
For a service with a private CA (the deployed test service uses a self-signed
CA) either:

- set `[Account] CACert = /path/to/ca.crt` (or `ARCADEGDX_ACCOUNT_CA`, or the
  settings window's *CA do serviço* field), or
- install the CA in the system store (for example
  `sudo cp ca.crt /usr/local/share/ca-certificates/mkdx-card-sync.crt &&
  sudo update-ca-certificates`), or
- export `SSL_CERT_FILE=/path/to/ca.crt` for the process.

`CACert` is a public certificate, not a credential; the bearer token stays in
the separate 0600 file.  Without trust the request fails with
`CERTIFICATE_VERIFY_FAILED` (exit 3) instead of silently disabling
verification.

## 5. Security and local behavior

- The token lives only in `<data>/identity.token.json` (0600), never in a
  card or in `mkdxhook.ini`; exported cards carry no credential.
- The service stores token digests, never tokens, and answers `401` for
  missing/expired/revoked tokens and `403` for another account's token.
- A profile that never logs in keeps its local card and its offline
  Banapass server exactly as before; the local server remains the only card
  writer during a session.

## 6. Evidence and remaining gates

Proven here: two-host save/fetch over a real local HTTP service; guest
`/player/getData` reply equality at the JSON level; conflict + idempotent
replay; account-scoped tokens; service restart persistence; pull refusal and
forced backup; opt-in defaults with no network; `[Account]` settings
persistence and `sync-status`/`sync-config` CLI; the settings-window controls,
status/conflict display and token never being shown (offscreen Qt tests);
and `CACert` trust against the deployed TLS test service (with no CA the
request is refused with `CERTIFICATE_VERIFY_FAILED`).

Remaining: a physical two-machine run with the real game (the test simulates
hosts with two data folders), a production CA and public deployment (both
operator-side: the current endpoint is a test deployment with a self-signed
CA), and any real guest-visible proof beyond the JSON-level server reply.
This is not TeknoParrot's account/Card Saving Online, not Namco All.Net or
AMAuthd, and it adds no guest field or route.
