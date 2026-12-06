"""Chat tracking independent of Windows and NVDA."""

from collections import deque
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Message:
    key: str
    text: str = ""
    incoming: bool = False
    voice_note: bool = False
    sender: str = ""
    duration_seconds: int | None = None
    media_kind: str = ""


class Tracker:
    def __init__(self):
        self.context = None
        self.known = ()
        self.pending = deque(maxlen=30)
        self.history = deque(maxlen=30)
        self.streams = {}
        self.activity = None
        self.last_activity_at = 0.0
        # New announcements waiting to be copied into the lasting history.
        self.recorded = []

    def reset(self, context=None):
        self.context = context
        self.known = ()
        self.pending.clear()
        self.history.clear()
        self.streams.clear()
        self.activity = None
        self.last_activity_at = 0.0

    def update(self, context, messages, now, *, assistant=False, generating=False,
               streaming=False, media_announcement=None, text_announcement=None, outgoing_announcement=None):
        keys = tuple(message.key for message in messages)
        if context != self.context:
            self.reset(context)
            self.known = keys
            return
        if not keys:
            return
        # Require a previous tail anchor. Rescans after reloads or large
        # jumps silently establish a new baseline.
        old_keys = set(self.known)
        anchor = max((i for i, key in enumerate(keys) if key in old_keys), default=-1)
        if anchor < 0:
            # A different chat in the same pane, or a reload. Speech still
            # waiting from the previous view must stay quiet.
            self.streams.clear()
            if self.known:
                self.pending.clear()
        else:
            for message in messages[anchor + 1:]:
                if message.key in old_keys:
                    continue
                if not message.incoming:
                    if not assistant and outgoing_announcement:
                        text = outgoing_announcement(message)
                        if text:
                            self.record(text)
                    continue
                if message.incoming:
                    if assistant:
                        self.streams[message.key] = ("", now, "", False)
                    elif (message.voice_note or message.media_kind) and media_announcement is not None:
                        self.record(media_announcement(message))
                    elif message.text:
                        text = text_announcement(message.text) if text_announcement else message.text
                        if text:
                            self.record(text)
        self.known = keys
        if not assistant:
            return

        by_key = {message.key: message.text for message in messages}
        for key, (previous, changed, spoken, finished) in list(self.streams.items()):
            if key not in by_key:
                del self.streams[key]
                continue
            if finished:
                continue
            current = by_key[key]
            if current != previous:
                changed = now
            if current and current.startswith(spoken):
                remaining = current[len(spoken):]
                if not generating and now - changed >= 2.5:
                    if remaining.strip():
                        self.record(remaining.strip())
                    spoken = current
                    finished = True
                elif streaming and generating:
                    boundaries = list(re.finditer(r"[.!?](?:[”’\")]*)\s+", remaining))
                    if boundaries:
                        segment = remaining[:boundaries[-1].end()]
                        self.record(segment.strip())
                        spoken += segment
            self.streams[key] = (current, changed, spoken, finished)

    def new_activity(self, activity, now):
        if activity is None:
            if now - self.last_activity_at >= 1.0:
                self.activity = None
            return False
        self.last_activity_at = now
        if activity == self.activity:
            return False
        kind, sender = activity
        if self.activity == (kind, "") and sender:
            self.activity = activity
            return False
        self.activity = activity
        return True

    def record(self, text):
        self.pending.append(text)
        self.history.append(text)
        self.recorded.append(text)

    def take_recorded(self):
        items, self.recorded = self.recorded, []
        return items

    def speech(self, *, summarize, summary):
        messages = list(self.pending)
        self.pending.clear()
        if summarize and len(messages) >= 4:
            return summary(len(messages))
        return "\n".join(messages)
