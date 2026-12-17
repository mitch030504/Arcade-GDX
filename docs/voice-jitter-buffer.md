# Voice jitter buffer and packet-loss concealment

Host voice in online rooms (fork parity E6) sends 20 ms Opus frames as `MKXV`
datagrams. The 2026-12-16 audio-quality harness measured clean codec
correlation of 0.90-0.93 but only 0.65-0.77 at 10 % loss, 0.40-0.47 at 60 ms
jitter and 0.34-0.42 with adjacent-pair reordering: the receiver decoded and
played packets in arrival order, with no jitter buffer and no concealment
(Opus in-band FEC was enabled on the encoder but never used on decode).

This change adds both, entirely on the receive path. The `MKXV` wire format
is unchanged: sequence numbers already in the header order the stream.

## Receive path

`VoiceSession.receive_packet(slot, seq, payload)` feeds one payload with its
wire sequence number through a per-sender `JitterBuffer` and returns the PCM
frames that are due for playout. `VoiceSession.tick(now)` releases due frames
without a new arrival (the helper's 50 ms Qt timer calls it). The Qt helper
then hands the PCM to its existing playback queue.

Streams are keyed by sender slot, so two speakers do not share a sequence
space. At most 8 streams are kept; the least recently active is evicted (its
counters are folded into the aggregate). Each stream is bounded to 16
buffered packets (320 ms); a full buffer drops its oldest frame and advances
playout instead of growing.

## Playout clock

Each stream anchors `seq -> time` at the first packet of a talk spurt:

```
due(seq) = origin_time + (seq - origin_seq) * 20 ms
```

A packet is inserted by 32-bit sequence number (wrap-aware), and due slots
are released in order. A slot with no packet is a hole.

- **Hole with later packets buffered:** released as a concealment slot. If
  the next sequence number is buffered, its in-band FEC is used; otherwise
  decoder PLC. After 5 consecutive holes (100 ms) the buffer skips to the
  next buffered packet so one long outage cannot stall the stream.
- **Idle > 250 ms or a sequence jump > 100 frames:** the stream restarts
  (packets cleared, clock re-anchored); a new spurt may re-converge delay.
- **Reorder during the pre-roll:** if nothing has been emitted yet, an older
  packet arriving first extends the stream backwards (its due time comes
  from the same clock) instead of being counted late.
- **Late** (slot already passed), **duplicate** (still buffered) and
  **overflow** packets are counted and dropped.

## Adaptive target delay

Arrival jitter is an EWMA (alpha 1/16) of `|arrival - expected arrival|`,
where the expected arrival is the previous arrival plus `seq_delta * 20 ms`
(the reference stays at the newest sequence, so reordered packets also feed
it). The target is:

```
target = clamp(40 ms, 20 ms + 2 * jitter, 200 ms)
```

Within a spurt the applied delay only grows (a cut would remove audio): when
the target rises by more than 5 ms, the playout origin shifts forward. It
shrinks one 20 ms step at a time after 50 hole-free frames when the target
has fallen 10 ms below the applied delay. At a spurt restart the applied
delay re-converges to the current target.

Defaults are constructor arguments of `VoiceSession` (`jitter_buffer`,
`jitter_min_delay_ms`, `jitter_max_delay_ms`, `jitter_max_packets`,
`jitter_max_streams`) and of `JitterBuffer` for the estimator tuning. The INI
does not expose them yet.

## FEC / PLC decoding

`OpusCodec` gained three decode entry points:

- `decode(packet)` - normal decode (unchanged);
- `decode_fec(packet)` - `opus_decode(..., decode_fec=1)`: reconstructs the
  *previous* frame from the in-band FEC carried by `packet`; the packet is
  still decoded normally afterwards;
- `conceal()` - `opus_decode` with a NULL packet: decoder PLC.

A hole uses FEC only when the next packet is already buffered (the jitter
buffer's lookahead provides that), and falls back to PLC when FEC is absent
or fails. libopus does not expose whether a packet really carries FEC data -
with the flag set and none present it performs PLC itself - so `fec` counts
the FEC path whenever the next packet was used. A fake codec without
`decode_fec`/`conceal` still works: the hole is counted dropped.

## Counters

`VoiceStats` adds `frames_fec`, `frames_concealed`, `frames_late`,
`frames_duplicate`, `frames_overflow`, `frames_skipped`, `jitter_ms`,
`jitter_target_ms`, `jitter_delay_ms`, `jitter_depth`, `jitter_max_depth` and
`jitter_streams`; `summary()` appends them as
`jbuf=late:.. dup:.. overflow:.. skipped:.. fec:.. plc:.. depth:../.. delay:..ms target:..ms streams:..`.

## Measurement

`/var/tmp/opencode/fork-voice-jitter/measure_voice.py` is a small offline
equivalent of the audio-quality harness: the harness's flite speech source
and Opus settings, the real `MKXV` encode/parse, impairments applied to the
packet stream, the receive path driven by a simulated clock plus the helper's
50 ms timer, and the harness's own `segmental.py` windowed correlation
(200 ms windows, 50 % hop, best lag within +-40 ms of the envelope lag).

| run | raw (before) | jitter buffer PLC only | jitter buffer + FEC |
|---|---|---|---|
| clean | 0.927 | 0.927 | 0.927 |
| 10 % loss | 0.212 | 0.883 | **0.906** |
| 60 ms jitter | 0.485 | 0.927 | **0.927** |
| pair reorder | 0.419 | 0.927 | **0.927** |

(median window correlation over 4 s; full envelope/window data in
`analysis/measurements.json` and the session `REPORT.md`.)

Latency tradeoff: the clean case now plays out two frames (40 ms) later than
before; under 60 ms jitter the applied delay adapts to about 61 ms. That is
the price of ordering and concealing; the previous path had zero buffering
and correspondingly lost 0.4-0.5 correlation under the same impairments. The
50 ms helper timer can add up to one tick before a concealed frame is
released; normal arrivals drain immediately.

## Limits

- No sender timestamps in the wire format, so jitter is estimated from
  arrival spacing, not RTP-style transit time. A clock offset is invisible;
  clock drift appears as slow jitter.
- One Opus decoder serves all senders (as before); simultaneous speakers
  interleave decoder state. Per-sender decoders would be the next step if
  multi-speaker quality matters.
- The Qt sink is still drained on the 50 ms timer, and its mono/stereo channel
  behavior is unchanged (see the audio-quality report).
