"""Host-side text-chat overlay model (fork parity E5).

The guest has no text-chat protocol, so the chat UI lives on the host next to
the game.  This class is the whole display/key policy in one place and has no
Qt, socket or file dependency: the overlay helper (``agdx/chatvoice.py``)
feeds it key events and received lines and renders what it returns.  The
transport is the room plane's bounded chat log (``agdx/world_gn.py`` ops
``chat`` / ``chat-history``); the names are the participants' card-profile
display names, never a TeknoParrot account.  Nothing here talks to the guest.

Semantics ported from the main project's proven C++ overlay
(``launcher/src/chat_overlay.{h,cpp}``):

Keys (tokens are upper-cased for control keys, single printable characters
keep their case so a typed ``t`` stays a ``t``):

  ============  =====================================================
  OpenKey (T)   open the composer (or type the key when already open)
  Enter         send the trimmed line; on an empty composer, close
  Esc           cancel and close (nothing is sent)
  F5..F8        send quick phrase 1..4
  Backspace     delete one character
  Up / Down     scroll the visible history
  printable     appends while the composer is open
  ============  =====================================================

The panel is visible while composing, while there are unread lines, and
auto-hides 8 s after the last activity (``tick``); the in-memory log itself
stays for the next open.  The log is bounded to 200 lines and is never
written to disk.
"""
from __future__ import annotations

import enum
from dataclasses import dataclass

MAX_LINES = 200
MAX_COMPOSER = 200
AUTO_HIDE_SECONDS = 8.0
DEFAULT_QUICK_PHRASES = ("Good luck!", "Good game!", "Nice race!", "One more?")
DEFAULT_QUICK_KEYS = ("F5", "F6", "F7", "F8")


class ChatAction(enum.Enum):
    NONE = "none"
    OPEN = "open"
    SEND = "send"
    CLOSE = "close"
    QUICK_PHRASE = "quick_phrase"


@dataclass
class ChatLine:
    seq: int = 0
    slot: int = -1
    name: str = ""
    text: str = ""
    own: bool = False


class ChatOverlay:
    """Composer + bounded history + client-side mute.  Pure state machine."""

    def __init__(self, local_name: str = "PLAYER", *,
                 open_key: str = "T",
                 quick_keys: tuple[str, ...] = DEFAULT_QUICK_KEYS,
                 quick_phrases: list[str] | tuple[str, ...] | None = None,
                 plate: str = ""):
        self.local_name = local_name or "PLAYER"
        self.plate = plate
        self.open_key = (open_key or "T").upper()
        self.quick_keys = tuple(k.upper() for k in quick_keys)
        self.quick = list(quick_phrases) if quick_phrases else list(DEFAULT_QUICK_PHRASES)
        self._open = False
        self._composer = ""
        self._lines: list[ChatLine] = []
        self._outgoing = ""
        self._unread = 0
        self._scroll = 0
        self._sent = 0
        self._received = 0
        self._suppressed = 0
        self._muted: set[int] = set()
        self._last_activity = -1.0e9

    # -- identity ---------------------------------------------------------

    def set_identity(self, name: str, plate: str = "") -> None:
        if name:
            self.local_name = name
        self.plate = plate

    # -- input ------------------------------------------------------------

    def key(self, raw: str) -> ChatAction:
        token = str(raw or "").upper()
        if token == self.open_key:
            if not self._open:
                self._open = True
                self._composer = ""
                self._unread = 0
                self._scroll = 0
                return ChatAction.OPEN
            if len(raw) == 1 and len(self._composer) < MAX_COMPOSER:
                # The proven C++ overlay appends the lower-case key here
                # (pressing T while composing types a literal "t").
                self._composer += raw.lower()
            return ChatAction.NONE
        if token in ("ENTER", "RETURN"):
            if not self._open:
                return ChatAction.NONE
            text = self._composer.strip(" \t")
            self._composer = ""
            self._open = False
            if not text:
                return ChatAction.CLOSE
            self._push_line(ChatLine(slot=-1, name=self.local_name,
                                     text=text, own=True))
            self._outgoing = text
            self._sent += 1
            return ChatAction.SEND
        if token in ("ESC", "ESCAPE"):
            if not self._open:
                return ChatAction.NONE
            self._open = False
            self._composer = ""
            return ChatAction.CLOSE
        if token == "BACKSPACE":
            if self._open and self._composer:
                self._composer = self._composer[:-1]
            return ChatAction.NONE
        if token == "UP":
            self.scroll(1)
            return ChatAction.NONE
        if token == "DOWN":
            self.scroll(-1)
            return ChatAction.NONE
        if token in self.quick_keys:
            text = self._quick_phrase(self.quick_keys.index(token))
            if not text:
                return ChatAction.NONE
            self._push_line(ChatLine(slot=-1, name=self.local_name,
                                     text=text, own=True))
            self._outgoing = text
            self._sent += 1
            return ChatAction.QUICK_PHRASE
        if len(raw) == 1:
            ch = raw[0]
            if self._open and 32 <= ord(ch) < 127 and len(self._composer) < MAX_COMPOSER:
                self._composer += ch
        return ChatAction.NONE

    def _quick_phrase(self, index: int) -> str:
        return self.quick[index] if index < len(self.quick) else ""

    # -- transport --------------------------------------------------------

    def receive(self, seq: int, slot: int, name: str, text: str,
                own: bool) -> None:
        """A line from the room's chat log.  ``own`` folds the transport echo
        of this player's optimistic line into that line instead of drawing
        the same sentence twice."""
        if self.muted(slot):
            self._suppressed += 1
            return
        if own or (slot < 0 and name == self.local_name):
            for line in reversed(self._lines):
                if line.own and line.text == text:
                    line.seq = seq
                    return
            own = True
        self._push_line(ChatLine(seq=seq, slot=slot, name=name,
                                 text=text, own=own))
        self._received += 1
        if not self._open:
            self._unread += 1

    def take_outgoing(self) -> str:
        text, self._outgoing = self._outgoing, ""
        return text

    # -- client-side mute ---------------------------------------------------

    def set_muted(self, slot: int, muted: bool) -> None:
        if muted:
            self._muted.add(int(slot))
        else:
            self._muted.discard(int(slot))

    def muted(self, slot: int) -> bool:
        return int(slot) in self._muted

    # -- time and display ---------------------------------------------------

    def tick(self, now: float) -> None:
        if self._open:
            self._last_activity = now
            return
        if self._unread == 0:
            self._scroll = 0
            self._last_activity = -1.0
            return
        if self._last_activity < 0.0:
            # Start the auto-hide window on the first tick after the last line.
            self._last_activity = now
            return
        if now - self._last_activity >= AUTO_HIDE_SECONDS:
            self._unread = 0
            self._scroll = 0
            self._last_activity = -1.0

    def visible(self) -> bool:
        return self._open or self._unread > 0

    def composing(self) -> bool:
        return self._open

    def composer(self) -> str:
        return self._composer

    def unread(self) -> int:
        return self._unread

    def line_count(self) -> int:
        return len(self._lines)

    def lines(self) -> list[ChatLine]:
        return list(self._lines)

    def scroll(self, delta: int) -> None:
        nxt = self._scroll + int(delta)
        self._scroll = max(0, min(nxt, len(self._lines)))

    def scroll_offset(self) -> int:
        return self._scroll

    def rows(self, max_rows: int = 6) -> list[str]:
        """Rows for the renderer, oldest first.  The last row is the composer
        when it is open.  Empty when there is nothing to draw."""
        out: list[str] = []
        if max_rows == 0:
            return out
        composer_rows = 1 if self._open else 0
        history_rows = max_rows - composer_rows if max_rows > composer_rows else 0
        total = len(self._lines)
        begin = 0
        if total > history_rows:
            begin = total - history_rows
            if self._scroll > 0:
                begin -= min(self._scroll, begin)
        for line in self._lines[begin:]:
            if len(out) >= history_rows:
                break
            name = line.name or "?"
            if line.own:
                name += " (you)"
            out.append(f"{name}: {line.text}")
        if self._open:
            out.append(f"> {self._composer}_")
        return out

    def status_line(self) -> str:
        status = "chat "
        status += "open" if self._open else ("unread" if self._unread > 0 else "idle")
        status += f" lines={len(self._lines)} unread={self._unread}"
        if self.plate:
            status += f" plate={self.plate}"
        return status

    def set_quick_phrases(self, phrases: list[str]) -> None:
        if phrases:
            self.quick = list(phrases)

    def quick_phrases(self) -> list[str]:
        return list(self.quick)

    def sent(self) -> int:
        return self._sent

    def received(self) -> int:
        return self._received

    def suppressed(self) -> int:
        return self._suppressed

    def _push_line(self, line: ChatLine) -> None:
        self._lines.append(line)
        if len(self._lines) > MAX_LINES:
            del self._lines[:len(self._lines) - MAX_LINES]
        self._scroll = 0
