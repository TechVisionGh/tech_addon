"""Interpret accessible voice-note metadata without accessing audio."""

import re


VOICE = re.compile(r"\b(?:voice (?:message|note)|audio message)\b", re.IGNORECASE)
CLOCK = re.compile(r"(?<!\d)(\d{1,3}):([0-5]\d)(?!\d)")
CONTROL = re.compile(r"^(?:(?:play|pause) )?(?:voice (?:message|note)|audio message)(?:$|[ :,.])", re.IGNORECASE)
TRANSCRIPT = re.compile(r"^(?:voice (?:message|note) )?(?:transcript|transcription):\s*(.+)", re.IGNORECASE | re.DOTALL)


def details(row, controls, text_labels):
    """Return sender and duration when this is recognizably a voice note."""
    marker = VOICE.search(row)
    player = next((name for name in controls if CONTROL.match(name)), None)
    times_after_marker = list(CLOCK.finditer(row, marker.end())) if marker else []
    tail = row[marker.end():].strip(" ,.:()") if marker else ""
    explicit = re.match(
        r"^from\s+([^,]+?)(?=\s+\d{1,3}:|,|$)", tail, re.IGNORECASE
    )
    label_indicates_voice = marker and (
        marker.start() == 0 and not tail
        or len(times_after_marker) >= 2 and CLOCK.match(tail)
        or explicit is not None
    )
    if not player and not label_indicates_voice:
        return None

    sender = row[:marker.start()].strip(" ,.:–-") if marker else ""
    sender = re.sub(r"(?:^|\s+)(?:play|pause)$", "", sender, flags=re.IGNORECASE)
    if not sender and explicit:
        sender = explicit.group(1).strip()
    if not marker and player:
        # Voice rows may expose only a sender and the time of delivery.
        first_time = CLOCK.search(row)
        if first_time and not row[first_time.end():].strip():
            sender = row[:first_time.start()].strip(" ,.:–-")
    # One isolated time in a row label can be the time of delivery.
    # Use the player duration or a separate duration before that time.
    duration = CLOCK.search(player or "")
    if duration is None and len(times_after_marker) >= 2:
        duration = times_after_marker[0]
    if duration is None:
        row_clocks = list(CLOCK.finditer(row))
        sent_at = row_clocks[-1].group() if row_clocks else None
        candidates = [match for item in text_labels if (match := CLOCK.fullmatch(item))]
        if candidates and (len(candidates) > 1 or candidates[0].group() != sent_at):
            duration = candidates[0]
    seconds = int(duration[1]) * 60 + int(duration[2]) if duration else None
    return sender, seconds


def exposed_transcript(text_labels):
    for item in text_labels:
        match = TRANSCRIPT.match(item)
        if match and match[1].strip():
            return match[1].strip()
    return ""
