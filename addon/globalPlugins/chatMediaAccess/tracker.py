"""Chat tracking independent of Windows and NVDA."""

from collections import OrderedDict, deque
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
    SEEN_LIMIT = 512

    def __init__(self):
        self.context = None
        self.known = ()
        self.seen = OrderedDict()
        self.pending = deque(maxlen=30)
        self.history = deque(maxlen=30)
        self.streams = {}
        self.activity = None
        self.last_activity_at = 0.0

    def reset(self, context=None):
        self.context = context
        self.known = ()
        self.seen.clear()
        self.pending.clear()
        self.history.clear()
        self.streams.clear()
        self.activity = None
        self.last_activity_at = 0.0

    def update(self, context, messages, now, *, assistant=False, generating=False,
               streaming=False, media_announcement=None):
        keys = tuple(message.key for message in messages)
        if context != self.context:
            self.reset(context)
            self.known = keys
            self._remember(keys)
            return
        if not keys:
            return
        # A matching row from the middle of the old view isn't enough: a
        # scroll or another virtualized view can attach historical rows there.
        old_keys = set(self.known)
        tail = self.known[-1] if self.known else None
        anchor = max((i for i, key in enumerate(keys) if key == tail), default=-1)
        if anchor < 0:
            if old_keys.isdisjoint(keys):
                self.streams.clear()
                self.known = keys  # disjoint view or reload: establish a quiet baseline
        else:
            for message in messages[anchor + 1:]:
                if message.key in self.seen:
                    continue
                self._remember((message.key,))
                if not message.incoming:
                    continue
                if assistant:
                    self.streams[message.key] = ("", now, "", False)
                elif (message.voice_note or message.media_kind) and media_announcement is not None:
                    self.record(media_announcement(message))
                elif message.text:
                    self.record(message.text)
            self.known = keys
        self._remember(keys)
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

    def _remember(self, keys):
        for key in keys:
            self.seen[key] = None
            self.seen.move_to_end(key)
        while len(self.seen) > self.SEEN_LIMIT:
            self.seen.popitem(last=False)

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

    def speech(self, *, summarize, summary):
        messages = list(self.pending)
        self.pending.clear()
        if summarize and len(messages) >= 4:
            return summary(len(messages))
        return "\n".join(messages)
