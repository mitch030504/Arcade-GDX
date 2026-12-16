# Hosting the online authority/relay

Arcade GDX online matching is peer-to-authority: one host runs `agdx online serve`
(the independent GN authority + L2 relay), every cabinet connects to it over UDP.
Players only need outbound UDP; no router port forwarding and no VPN.

## Local host (same PC / LAN)

The launcher starts an embedded authority automatically when `OnlineMatching = 1`
and `WorldService = auto` (default). Nothing else is needed.

For a standalone authority on one machine:

```sh
python3 run.py online serve --bind 0.0.0.0 --relay-host <address players use>
```

## Public internet host

Requirements: a small always-on Linux host with a public IPv4 address, and
**UDP 20200** (authority/control) plus **UDP 20201** (relay) reachable.
Bandwidth is tiny (a few MB per race); voice adds ~24 kbit/s per talker.

Example on Ubuntu (Oracle Cloud Always Free `VM.Standard.E2.1.Micro` works):

```sh
# copy run.py + agdx/ (or a release) to /opt/arcade-gdx
sudo tee /etc/systemd/system/mkdx-online.service >/dev/null <<'UNIT'
[Unit]
Description=Arcade GDX online authority + relay
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/opt/arcade-gdx
ExecStart=/usr/bin/python3 /opt/arcade-gdx/run.py online serve --bind 0.0.0.0 --relay-host YOUR.PUBLIC.IP
Restart=always
RestartSec=2
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload && sudo systemctl enable --now mkdx-online
```

Open the two UDP ports in both the cloud security list and the host firewall
(e.g. `sudo iptables -I INPUT 5 -p udp --dport 20200 -j ACCEPT`, same for 20201,
then persist with `iptables-persistent`).

Check from any cabinet/player machine:

```sh
python3 run.py online status --host YOUR.PUBLIC.IP --port 20200
```

## Player configuration

```ini
[Options]
OnlineMatching = 1

[Network]
WorldService = 0
WorldHost = YOUR.PUBLIC.IP
WorldControlPort = 20200
WorldRelayPort = 20201
```

Direct-LAN cabinets can instead use `run.py online lan-prepare` with unique
Cabinet IDs and no authority (`WorldMode = lan`).

## Hosting the account / card-save service

Card saving across machines uses the same host but a separate TCP service
(`agdx/account_service.py`); see `docs/account-card-save.md` for the contract.
It can share the VPS with the GN authority:

```sh
python3 run.py identity serve --bind 0.0.0.0 --port 8080 \
  --data-dir /var/lib/arcade-gdx-account
```

Open **TCP 8080** (or put it behind a TLS reverse proxy) and set on each
machine:

```ini
[Account]
ServiceUrl = http://YOUR.PUBLIC.IP:8080
CardSync = 1        ; 0 = no automatic network in play (default)
; CACert = /path/to/ca.crt   ; only for a private/self-signed TLS certificate
```

With TLS, keep the URL `https://…`: the client always verifies the
certificate. A privately signed certificate needs `[Account] CACert` (or the
CA installed in the system store, or `SSL_CERT_FILE`); it never falls back to
an unverified connection.

The bearer token stays in `<data>/identity.token.json` (0600) on the player
machine; the service stores only token digests and card documents, never a
token inside a card.

## Boundaries

This is our own independent service: not Namco All.Net/AMAuthd, not
TeknoParrot's service, no interoperability claim. Chat and voice are host-side
overlays; the guest has no chat/voice protocol.
