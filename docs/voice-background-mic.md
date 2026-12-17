# Microphone release when the helper is in the background

Host voice has two capture modes: push-to-talk (the `V` key while held) and
**open mic** (`[Voice] Mode = open`, hands-free). Open mic used to keep the
microphone open for as long as the mode was on, even when the chat/voice
helper window had lost focus, the game had taken the foreground, or the
helper had been minimised or hidden. The TeknoParrot parity audit
(`tp-final-audit`, row Y10) flagged that as a privacy gap: TP's microphone is
never open while the game is in the background (`MKDX118.xml:204-215`).

## Behaviour

- The helper tracks a **background** flag. Losing window activation, hiding
  or minimising sets it; activation, show and restore clear it.
- While backgrounded `VoiceSession.should_transmit()` is false, so
  `wants_capture()` is false and the helper's capture controller stops the
  `QAudioSource` on the next 50 ms tick. The microphone is released, not
  just ignored.
- Capture reopens only when the helper regains focus (or is shown/restored),
  and only if the mode still wants it (open mic, not muted, codec available).
- A held PTT is dropped when the helper goes to the background (its key
  release may have gone to another window). Returning to the foreground does
  **not** re-arm it: PTT stays released until the key is pressed again, so
  there is no stuck PTT and no surprise open microphone.
- Mute, mode cycling and playback are unchanged; playback is not stopped in
  the background (only capture is a privacy surface).

## Where

- `agdx/voice.py`: `VoiceSession.set_background(bool)` /
  `in_background()`; `should_transmit()` checks the flag before mode gating.
  This class is pure state, so the whole matrix is unit-tested.
- `agdx/chatvoice.py`: `ChatVoiceClientCore.set_focus(bool)` drives it, and
  `CaptureController` owns the single capture source: `sync(wanted)` opens it
  at most once, closes it exactly when capture is no longer wanted, and
  reports open/close counts plus the last error.
- The Qt helper maps `focusIn`/`focusOut`, `ActivationChange`,
  `WindowStateChange` (minimise/restore) and `show`/`hide` events to
  `set_focus()`. A Wayland layer surface may receive keys without Qt widget
  focus, so `ActivationChange` remains the authoritative deactivation signal
  there (measured 2026-12-16).

## Startup state

The helper starts in the foreground (background flag off), matching the
pre-change behaviour: on a platform that never delivers an activation event
to the overlay, open mic keeps working as before. The first deactivation,
hide or minimise closes the microphone; after that it follows the events.

## Tests

`tests/test_chatvoice.py`:

- `BackgroundMicTests` drives a fake audio source through
  `CaptureController`: opened once in the foreground, closed on background,
  never reopened while unfocused, reopened on regain; open-mic encoding is
  gated off in the background; PTT is dropped on focus loss and stays
  released on focus regain; a failing device is reported, not fatal.
- `OffscreenFocusSmokeTests` runs the real helper window under
  `QT_QPA_PLATFORM=offscreen` with the capture controller replaced by a
  recorder and sends real `QFocusEvent`s through the window's event
  handlers: the recorded `wanted` sequence must go true → false → true.
  No microphone is touched (the recorder never opens a device).

## Limits

- Only the helper window's own activation is observable; if the window is
  never deactivated (some compositors), the microphone state is unchanged
  from before this change.
- The capture decision is polled by the 50 ms helper timer, so the device is
  released at most one tick (plus Qt's stop latency) after focus loss.
