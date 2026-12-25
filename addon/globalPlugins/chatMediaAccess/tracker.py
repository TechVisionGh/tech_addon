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
    # Keys already handled in this chat, so scrolling or a rebuilt view never repeats a message.
    SEEN_LIMIT = 512

    def __init__(self):
        self.context = None
        self.known = ()
        self.seen = OrderedDict()
        self.previous_rows = ()
        self.recent_tails = deque(maxlen=30)
        self.awaiting = set()
        self.continuity = ""
        self.pending = deque(maxlen=30)
        self.history = deque(maxlen=30)
        self.streams = {}
        self.activity = None
        self.last_activity_at = 0.0
        # New announcements waiting to be copied into the lasting history.
        self.recorded = []
        self.received = []

    def reset(self, context=None):
        self.context = context
        self.known = ()
        self.seen.clear()
        self.previous_rows = ()
        self.recent_tails.clear()
        self.awaiting = set()
        self.continuity = ""
        self.pending.clear()
        self.history.clear()
        self.streams.clear()
        self.received.clear()
        self.activity = None
        self.last_activity_at = 0.0

    def update(self, context, messages, now, *, assistant=False, generating=False,
               streaming=False, media_announcement=None, text_announcement=None, outgoing_announcement=None, continuity="", recent_outgoing=None, recent_incoming=None):
        keys = tuple(message.key for message in messages)
        changed_chat = bool(continuity and self.continuity and continuity != self.continuity)
        if context != self.context or changed_chat:
            self.reset(context)
            self.known = keys
            self._remember(keys)
            self.previous_rows = tuple(messages)
            self.continuity = continuity
            if messages:
                self.recent_tails.append((messages[-1].incoming, messages[-1].text))
            return
        if not keys:
            return
        old_keys = set(self.known)
        # Only the last row of the previous view anchors new messages. A matching row
        # from the middle is not enough: scrolling or a virtualized view can put
        # older (backfilled) rows after it.
        tail_key = self.known[-1] if self.known else None
        anchor = max((i for i, key in enumerate(keys) if key == tail_key), default=-1)
        if anchor < 0 and not assistant and continuity and continuity == self.continuity:
            anchor = self.text_anchor(messages)
        same_chat = bool(continuity and continuity == self.continuity)
        self.continuity = continuity or self.continuity
        if anchor < 0 and not old_keys.isdisjoint(keys):
            # Partial overlap without the tail: a scroll. Stay quiet and keep the baseline,
            # so the next view that shows the tail again announces only what follows it.
            self._remember(keys)
            return
        if anchor < 0:
            self.streams.clear()
            self.awaiting.clear()
            if self.known:
                self.pending.clear()
                tail = messages[-1]
                if (not assistant and same_chat and len(messages) == 1
                        and tail.incoming and recent_incoming and recent_incoming(tail)
                        and (tail.incoming, tail.text) not in self.recent_tails
                        and not any(row.incoming and row.text == tail.text for row in self.previous_rows)):
                    if (tail.voice_note or tail.media_kind) and media_announcement:
                        self.record(media_announcement(tail), incoming=tail)
                    else:
                        text = text_announcement(tail.text) if text_announcement else tail.text
                        if text:
                            self.record(text, incoming=tail)
                # After an explicit send, WhatsApp can replace every
                # accessible row and expose just the new outgoing tail.
                if (not assistant and continuity and outgoing_announcement
                        and recent_outgoing and recent_outgoing(messages[-1])
                        and not any(row.text == messages[-1].text for row in self.previous_rows)):
                    text = outgoing_announcement(messages[-1])
                    if text:
                        self.record(text)
        else:
            waiting = self.awaiting.intersection(keys)
            self.awaiting.clear()
            handled = set()
            for i, message in enumerate(messages):
                # The same row can appear twice in the accessibility tree: speak it once.
                if message.key in handled:
                    continue
                handled.add(message.key)
                if message.key not in waiting and (i <= anchor or message.key in old_keys or message.key in self.seen):
                    continue
                if not message.incoming:
                    if not assistant and outgoing_announcement:
                        text = outgoing_announcement(message)
                        if text:
                            self.record(text)
                        else:
                            self.awaiting.add(message.key)
                elif assistant:
                    self.streams[message.key] = ("", now, "", False)
                elif (message.voice_note or message.media_kind) and media_announcement is not None:
                    self.record(media_announcement(message), incoming=message)
                elif message.text:
                    text = text_announcement(message.text) if text_announcement else message.text
                    if text:
                        self.record(text, incoming=message)
                else:
                    self.awaiting.add(message.key)
        self.known = keys
        self._remember(keys)
        self.recent_tails.append((messages[-1].incoming, messages[-1].text))
        self.previous_rows = tuple(messages)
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

    def text_anchor(self, messages):
        # WhatsApp sometimes rebuilds the accessible row objects after a
        # send. Exact, unique text across checks can re-establish the tail
        # once the caller has verified that the conversation title matches.
        previous = [(row.incoming, row.text) for row in self.previous_rows
                    if row.text and not (row.voice_note or row.media_kind)]
        current = [(row.incoming, row.text) if row.text and not (row.voice_note or row.media_kind)
                   else None for row in messages]
        return max((i for i, value in enumerate(current)
                    if value and previous.count(value) == 1 and current.count(value) == 1),
                   default=-1)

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

    def record(self, text, *, incoming=None):
        if incoming is not None:
            self.received.append((incoming.key, text))
        self.pending.append(text)
        self.history.append(text)
        self.recorded.append(text)

    def take_received(self):
        items, self.received = self.received, []
        return items

    def take_recorded(self):
        items, self.recorded = self.recorded, []
        return items

    def speech(self, *, summarize, summary):
        messages = list(self.pending)
        self.pending.clear()
        if summarize and len(messages) >= 4:
            return summary(len(messages))
        return "\n".join(messages)
