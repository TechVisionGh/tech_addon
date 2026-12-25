"""Spoken text for announcements, kept free of NVDA objects so it can be tested."""

import re

def _plain_ngettext(singular, plural, count):
    return singular if count == 1 else plural


try:
    import addonHandler

    addonHandler.initTranslation()
except ImportError:  # Unit tests run without NVDA.
    def _(text):
        return text

# initTranslation installs ngettext on current NVDA versions. Keep a plain
# English fallback so a missing plural helper can never break speech.
ngettext = globals().get("ngettext") or _plain_ngettext


# A trailing delivery time adds noise to every spoken message.
TRAILING_TIME = re.compile(r"[\s,.;]*\b[0-2]?\d:[0-5]\d(?:\s*[AaPp]\.?\s?[Mm]\.?)?\s*$")
PLURAL_SENDER = re.compile(r"\band\b|^\d+\s+(?:people|participants|members)\b", re.IGNORECASE)


def clean_sender(name):
    """Tidy a WhatsApp sender label, including group senders shown as '~ Name'."""
    name = " ".join((name or "").split()).strip(" ,.:;–-")
    if "~" in name:
        before, _sep, after = name.partition("~")
        name = after.strip(" ,.:;–-") or before.strip(" ,.:;–-")
    return name


def without_time(text):
    stripped = TRAILING_TIME.sub("", text or "").strip(" ,.;")
    return stripped or (text or "").strip()


def plural_sender(sender):
    return bool(PLURAL_SENDER.search(sender or ""))


def duration(seconds):
    minutes, seconds = divmod(seconds, 60)
    parts = []
    if minutes:
        parts.append(ngettext("{count} minute", "{count} minutes", minutes).format(count=minutes))
    if seconds or not minutes:
        parts.append(ngettext("{count} second", "{count} seconds", seconds).format(count=seconds))
    return ", ".join(parts)


def voice_announcement(message):
    sender = clean_sender(message.sender)
    if not message.incoming:
        prefix = _("Your voice message")
    elif sender:
        prefix = _("Incoming voice message from {sender}").format(sender=sender)
    else:
        prefix = _("Incoming voice message")
    if message.duration_seconds is None:
        return prefix + ". " + _("Duration unavailable.")
    return prefix + ". " + duration(message.duration_seconds) + "."


def media_announcement(message):
    if message.voice_note:
        return voice_announcement(message)
    labels = {"sticker": _("Sticker"), "image": _("Image"),
              "video": _("Video"), "gif": _("GIF")}
    label = labels.get(message.media_kind, _("Media"))
    sender = clean_sender(message.sender)
    if message.incoming and sender:
        return _("{media} from {sender}.").format(media=label, sender=sender)
    return label + "."


UNSAVED_MARK = re.compile(r"(^|\s)~\s*")


def text_announcement(text):
    # Group senders who are not contacts appear as "~ Name".
    return without_time(UNSAVED_MARK.sub(r"\1", text or ""))


def outgoing_announcement(message):
    if message.voice_note:
        return voice_announcement(message)
    if message.media_kind:
        return _("You sent: {media}").format(media=media_announcement(message))
    text = text_announcement(message.text)
    text = re.sub(r"^you\s*[:,]\s*", "", text, flags=re.IGNORECASE)
    return _("You sent: {text}").format(text=text) if text else ""


def activity_announcement(activity):
    kind, sender = activity
    sender = clean_sender(sender)
    plural = plural_sender(sender)
    if kind == "recording":
        if not sender:
            return _("Someone is recording audio.")
        if plural:
            return _("{sender} are recording audio.").format(sender=sender)
        return _("{sender} is recording audio.").format(sender=sender)
    if not sender:
        return _("Someone is typing.")
    if plural:
        return _("{sender} are typing.").format(sender=sender)
    return _("{sender} is typing.").format(sender=sender)


def new_messages(count):
    return ngettext("{count} new message", "{count} new messages", count).format(count=count)


def history_entry(title, text):
    title = (title or "").strip()
    return _("{chat}: {text}").format(chat=title, text=text) if title else text
