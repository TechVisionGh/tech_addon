"""Read accessibility objects in the focused Chromium conversation."""

import re
from time import monotonic
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from comtypes import COMError
from controlTypes import Role, State

from .formatting import clean_sender
from .tracker import Message
from . import voice


BROWSERS = {"chrome", "msedge"}
DESKTOP_APPS = {"whatsapp.root", "whatsapp", "whatsappdesktop"}
HOSTS = {"chatgpt.com", "web.whatsapp.com"}
IGNORED_TEXT = {Role.BUTTON, Role.MENUBUTTON, Role.EDITABLETEXT, Role.TOOLBAR}
CHATGPT_HEADINGS = {"chatgpt said", "chatgpt said:", "you said", "you said:"}


def attributes(obj):
    return getattr(obj, "IA2Attributes", {}) or {}


def identity(obj):
    return getattr(getattr(obj, "IAccessibleObject", None), "uniqueID", None)


def same_node(first, second):
    """NVDA returns a fresh object each time, so compare by accessible identity."""
    if first is second:
        return True
    if first is None or second is None:
        return False
    key = identity(first)
    return (key is not None and key == identity(second)
            and getattr(first, "windowHandle", None) == getattr(second, "windowHandle", None))


def siblings(obj, *, reverse=False):
    for _ in range(40):
        if obj is None:
            break
        yield obj
        obj = obj.previous if reverse else obj.next


def ancestors(obj):
    for _ in range(24):
        if obj is None:
            break
        yield obj
        obj = obj.parent


def app_name(obj):
    module = getattr(obj, "appModule", None)
    return (getattr(module, "appName", "") or "").lower()


def is_desktop(focus):
    if app_name(focus) in DESKTOP_APPS:
        return True
    # Embedded WebView objects can be attributed to the renderer.
    if app_name(focus) == "msedgewebview2":
        return any(app_name(node) in DESKTOP_APPS for node in ancestors(focus))
    return False


def context(focus):
    desktop = is_desktop(focus)
    if not desktop and app_name(focus) not in BROWSERS:
        return None
    document = None
    main = None
    composer = False
    compose_pane = None
    message_pane = None
    inside_message = False
    for node in ancestors(focus):
        attrs = attributes(node)
        if node.role == Role.DOCUMENT:
            document = node
            break
        if (attrs.get("id") == "prompt-textarea"
                or (node.role == Role.EDITABLETEXT and (
                    State.EDITABLE in node.states or "ProseMirror" in attrs.get("class", "").split()
                ))):
            composer = True
        if desktop and compose_pane is None and attrs.get("tag") == "footer":
            compose_pane = node.parent
        if desktop and main is None and message_pane is None:
            inside_message = inside_message or marked_desktop_row(node)
            if inside_message and direct_header(node) is not None:
                message_pane = node
        if main is None and (
            attrs.get("id") == "main" or attrs.get("tag") == "main"
            or getattr(node, "landmark", None) == "main"
        ):
            main = node
    if document is None and desktop:
        document = getattr(getattr(focus, "treeInterceptor", None), "rootNVDAObject", None)
    if document is None or not identity(document):
        return None
    if desktop:
        pane = main or compose_pane or message_pane
        if pane is None:
            return None
        return "whatsapp.desktop", (document.windowHandle, identity(document)), pane
    url = urlsplit(document.value or "")
    if url.scheme != "https" or url.hostname not in HOSTS or not identity(document):
        return None
    if url.hostname == "chatgpt.com":
        if not composer:
            return None
        if main is None:
            # Some ChatGPT layouts expose the composer outside main.
            # Only use the document after validating the origin and editor.
            main = document
    if main is None:
        return None
    return url.hostname, (document.windowHandle, identity(document), url.path), main


class Sample(tuple):
    """(context, rows, activity) with the chat title kept separately.

    The title is not part of the identity because group headers change
    while people type, which used to reset tracking in group chats.
    """

    def __new__(cls, context, rows, activity, title=""):
        sample = super().__new__(cls, (context, rows, activity))
        sample.title = title
        return sample


class ScanBudget:
    """Limits accessibility reads. A part never outlives its parent."""

    def __init__(self, seconds=0.085, nodes=300, parent=None):
        self.end = monotonic() + seconds
        if parent is not None:
            self.end = min(self.end, parent.end)
        self.nodes = nodes
        self.parent = parent

    def available(self):
        return (self.nodes > 0 and monotonic() < self.end
                and (self.parent is None or self.parent.available()))

    def take(self):
        self.nodes -= 1
        if self.parent is not None:
            self.parent.take()

    def part(self, nodes, seconds):
        return ScanBudget(seconds, nodes, parent=self)

    def walk(self, root, *, reverse=False, skip=lambda node: False,
             stop_at=lambda node: False):
        stack = [(root, 0)]
        while stack and self.available():
            node, depth = stack.pop()
            if node is None:
                continue
            self.take()
            if depth:
                stack.append((node.previous if reverse else node.next, depth))
            if skip(node):
                continue
            yield node
            if depth < 18 and not stop_at(node):
                child = node.lastChild if reverse else node.firstChild
                stack.append((child, depth + 1))


def refresh_budget():
    """One limit for a whole automatic check, so NVDA stays responsive."""
    return ScanBudget(0.09, 600)


def label(node):
    return (node.name or "").strip()


def text_from(root, budget, *, omit_headings=False):
    lines = []
    length = 0
    for node in budget.walk(root, skip=lambda n: n.role in IGNORED_TEXT):
        if node.firstChild:
            continue
        if node.role not in {Role.STATICTEXT, Role.GRAPHIC, Role.LINK, Role.HEADING}:
            continue
        value = label(node)
        if not value or omit_headings and value.casefold() in CHATGPT_HEADINGS:
            continue
        lines.append(value)
        length += len(value)
        if length >= 6000:
            break
    return " ".join(lines)[:6000]


def chatgpt(main, budget, context_key):
    rows = []
    generating = False
    def is_turn(node):
        return attributes(node).get("tag") == "article" or node.role == Role.ARTICLE

    for node in budget.walk(main, reverse=True, stop_at=is_turn):
        attrs = attributes(node)
        if node.role == Role.BUTTON and (
            attrs.get("id") == "stop-button"
            or label(node).casefold() in {"stop generating", "stop streaming"}
        ):
            generating = True
        if not is_turn(node):
            continue
        key = attrs.get("id") or identity(node)
        if not key:
            continue
        # Inspect the turn heading before reading its content. If the
        # author cannot be established, keep the turn only as an anchor.
        heading = ""
        for index, child in enumerate(budget.walk(node)):
            if child.role == Role.HEADING:
                heading = label(child).casefold()
                break
            if index >= 18:
                break
        incoming = heading in {"chatgpt said", "chatgpt said:"}
        content = text_from(node, budget, omit_headings=True) if incoming and not rows else ""
        rows.append(Message(str(key), content, incoming))
        if len(rows) >= 8:
            break
    return Sample(context_key, list(reversed(rows)), generating, "ChatGPT")


def whatsapp_direction(attrs):
    classes = attrs.get("class", "").split()
    data_id = attrs.get("data-id", "")
    if "message-out" in classes or data_id.startswith("true_"):
        return False
    if "message-in" in classes or data_id.startswith("false_"):
        return True
    return None


USAGE_HINT = re.compile(r"\bfor more options\b.*$", re.IGNORECASE)
OUTGOING_LABEL = re.compile(r"^(?:you\s*[:,]|(?:message )?sent by you\b)", re.IGNORECASE)
SENT_ROW_LABEL = re.compile(
    r"^you\s+(?P<body>.+\s+\d{1,2}:[0-5]\d(?:\s*[AP]M)?)\s+(?:sent|delivered|read|pending)$",
    re.IGNORECASE | re.DOTALL,
)
MESSAGE_TIME = re.compile(r"\b[0-2]?\d:[0-5]\d\b")


def recent_outgoing_text(message, now=None):
    if message.incoming or message.voice_note or message.media_kind:
        return False
    return recent_message_time(message, now)


def recent_message_time(message, now=None):
    stamp = re.search(r"\b(\d{1,2}:[0-5]\d)(?:\s*([AP]M))?\s*$",
                      message.text, re.IGNORECASE)
    if stamp is None or not message.text[:stamp.start()].strip():
        return False
    now = now or datetime.now()
    fmt = "%I:%M%p" if stamp[2] else "%H:%M"
    value = stamp[1].zfill(5) + (stamp[2] or "").upper()
    return any(value == (now - timedelta(minutes=offset)).strftime(fmt)
               for offset in (0, 1))


def desktop_message_label(node):
    if node.role not in {Role.SECTION, Role.LISTITEM}:
        return ""
    return label(node)


def marked_desktop_row(node):
    return (
        node.role in {Role.SECTION, Role.LISTITEM}
        and "focusable-list-item" in attributes(node).get("class", "").split()
    )


def desktop_row(node, value):
    if not value:
        return False
    if marked_desktop_row(node) and MESSAGE_TIME.search(value):
        return True
    if USAGE_HINT.search(value):
        return True
    for index, parent in enumerate(ancestors(node.parent)):
        if index >= 4:
            break
        attrs = attributes(parent)
        if parent.role in {Role.TABLE, Role.TABLECELL}:
            return False
        if attrs.get("xml-roles") == "log" or attrs.get("role") == "log":
            return True
    if not MESSAGE_TIME.search(value):
        return False
    return any(MESSAGE_TIME.search(desktop_message_label(sibling))
               for sibling in (node.previous, node.next) if sibling is not None)


def voice_labels(row, budget):
    controls = []
    text = []
    for node in budget.walk(row):
        if same_node(node, row):
            continue
        if node.role == Role.BUTTON:
            controls.append(label(node))
        elif node.role in {Role.STATICTEXT, Role.GRAPHIC}:
            text.append(label(node))
    return controls, text


def voice_transcript(focus):
    try:
        active = context(focus)
        if active is None or not active[0].startswith("whatsapp."):
            return ""
        for node in ancestors(focus):
            if node == active[2]:
                break
            if marked_desktop_row(node) or whatsapp_direction(attributes(node)) is not None:
                controls, text = voice_labels(node, ScanBudget())
                value = USAGE_HINT.sub("", label(node)).strip()
                if voice.details(value, controls, text) is not None:
                    return voice.exposed_transcript(text)
    except (AttributeError, COMError, RuntimeError, ValueError):
        pass
    return ""


def direct_header(pane):
    return next((node for node in siblings(pane.firstChild)
                 if attributes(node).get("tag") == "header"), None)


ACTIVITY_STATUS = re.compile(
    r"^(?:(?P<sender>[^\r\n]+?)\s+(?:(?:is|are)\s+)?)?"
    r"(?P<activity>typing(?: a message)?|recording(?: (?:audio|(?:a )?voice (?:message|note)))?)[ .…]*$",
    re.IGNORECASE,
)
MEDIA_KIND = {"sticker": "sticker", "photo": "image", "image": "image",
              "picture": "image", "video": "video", "gif": "gif"}
MEDIA_LABEL = re.compile(r"^(?:(?P<sender>.+?)\s+)?(?P<kind>sticker|photo|image|picture|video|gif)"
                         r"[ ,.:]+[0-2]?\d:[0-5]\d(?:\s*[AP]M)?$", re.IGNORECASE)


# Media in unlabelled Desktop grid rows can be exposed only as a
# button. The row may have neither a message text nor a timestamp.
MEDIA_CONTROL = re.compile(
    r"^(?:(?:open|view|show|play)\s+(?:(?:the|a|an)\s+)?)?(?:animated\s+)?(photo|image|picture|sticker|video|gif)(?:\s+message)?"
    r"(?:\s*(?:[,.:]\s*)?[0-2]?\d:[0-5]\d(?:\s*[AP]M)?)?$",
    re.IGNORECASE,
)
PICTURE_IN_PICTURE = re.compile(r"^picture[- ]in[- ]picture(?:\b|$)", re.IGNORECASE)


NAMED_MEDIA = re.compile(
    r"^(?:animated\s+)?(?P<kind>sticker|gif)\s+(?:from|by)\s+(?P<sender>.+?)(?:\s+[0-2]?\d:[0-5]\d)?$",
    re.IGNORECASE,
)
EMOJI_SYMBOL = re.compile(r"[\U0001F1E6-\U0001F1FF\U0001F300-\U0001FAFF\u2600-\u27BF\u20e3]")
EMOJI_ONLY = re.compile(r"^[\s#*0-9\u200d\ufe0f\u20e3\U0001F1E6-\U0001F1FF\U0001F300-\U0001FAFF\u2600-\u27BF]+$")


def exposed_media(value, controls, text):
    match = MEDIA_LABEL.fullmatch(value) or NAMED_MEDIA.fullmatch(value)
    if match:
        kind = match["kind"].lower()
        sender = clean_sender(match["sender"] or "")
        sender = re.sub(rf"\s+{re.escape(kind)}$", "", sender, flags=re.IGNORECASE)
        return MEDIA_KIND[kind], sender
    for item in (*controls, *text):
        name = " ".join(item.split()).strip(" .")
        named = NAMED_MEDIA.fullmatch(name)
        if named:
            return MEDIA_KIND[named["kind"].lower()], clean_sender(named["sender"])
        control = MEDIA_CONTROL.fullmatch(name)
        kind = MEDIA_KIND[control[1].lower()] if control else ""
        if not kind and PICTURE_IN_PICTURE.match(name):
            kind = "image"
        if kind:
            timestamp = MESSAGE_TIME.search(value)
            sender = value[:timestamp.start()] if timestamp else ""
            return kind, clean_sender(sender)
    return "", ""


ACTIVITY_DIRECTION_MARKS = dict.fromkeys(map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"))


def activity_from_text(value):
    # Some WebView builds combine the participant name and live status
    # with a comma or a line break, and others expose the status alone.
    candidate = " ".join(value.translate(ACTIVITY_DIRECTION_MARKS).split())
    match = ACTIVITY_STATUS.fullmatch(candidate)
    if not match:
        return None
    sender = clean_sender(match["sender"] or "")
    kind = "typing" if match["activity"].lower().startswith("typing") else "recording"
    return kind, sender


def node_activity(node):
    name = label(node)
    attrs = attributes(node)
    sources = [name, getattr(node, "value", "") or "",
               getattr(node, "description", "") or ""]
    if attrs.get("live") or attrs.get("container-live") or attrs.get("xml-roles") == "status" or node.role == Role.STATICTEXT:
        try:
            text = getattr(node, "IAccessibleTextObject", None)
            if text is not None:
                length = text.nCharacters
                if 0 < length <= 160:
                    sources.append(text.text(0, length) or "")
        except (AttributeError, COMError, OSError, RuntimeError, ValueError):
            # A disappearing status object must not discard the entire sample.
            pass
    activity = None
    for value in sources:
        status = activity_from_text(value)
        if status and (activity is None or status[1]):
            activity = status
    return activity


def desktop_activity_event(obj, anchor, title=""):
    try:
        pane = anchor[2]
        if not is_desktop(obj):
            return None
        activity = node_activity(obj)
        in_header = False
        row = None
        for node in ancestors(obj):
            if attributes(node).get("tag") == "header":
                in_header = True
            if same_node(node, pane):
                return activity if in_header else None
            if title and row is None and node.role == Role.TABLEROW:
                row = node
            if row is not None and node.role == Role.TABLE and label(node).casefold() == "chat list":
                return chat_list_activity(label(row), title)

    except (AttributeError, COMError, OSError, RuntimeError, ValueError):
        pass
    return None


INFO_BUTTON = re.compile(r"^(?:group info|contact info|profile details|community info)[\s:,]+(?P<name>.+)$",
                         re.IGNORECASE)


def title_candidate(name):
    folded = name.casefold()
    return bool(name) and not activity_from_text(name) and folded != "online" \
        and not folded.startswith("last seen") and folded != "click here for group info"


def whatsapp_header(header, budget):
    title = ""
    named = ""
    info_name = ""
    activity = None
    for node in budget.walk(header):
        name = label(node)
        status = node_activity(node)
        if status and (activity is None or status[1]):
            activity = status
        if same_node(node, header) or not title_candidate(name):
            continue
        if not title and node.role in {Role.STATICTEXT, Role.HEADING}:
            title = name
        elif not info_name and node.role == Role.BUTTON:
            match = INFO_BUTTON.match(name)
            if match and match["name"].strip():
                info_name = " ".join(match["name"].split())
        elif not named and node.role in {Role.SECTION, Role.LINK}:
            # Group names can be exposed as a named container, not text.
            named = name
    if info_name:
        title = info_name
    elif named and (not title or title.count(",") >= 1):
        # A comma list of participants is a group subtitle, not its name.
        title = named
    if not title:
        value = label(header)
        if title_candidate(value):
            title = value
    return title, activity


ROW_MARKED, ROW_STANDARD, ROW_GRID, ROW_LOOSE = range(4)
# Outgoing messages carry a delivery status icon.
STATUS_WORDS = {"read", "delivered", "sent", "pending", "msg-dblcheck", "msg-check", "msg-time"}


def skip_chrome(node):
    return attributes(node).get("tag") in {"header", "footer"}


def marked_inside(row, max_depth=3):
    """True when a labelled message item sits just inside a grid row."""
    queue = [(row.firstChild, 1)]
    for _ in range(12):
        if not queue:
            break
        node, depth = queue.pop(0)
        if node is None:
            continue
        if marked_desktop_row(node):
            return True
        queue.append((node.next, depth))
        if depth < max_depth:
            queue.append((node.firstChild, depth + 1))
    return False


def row_kind(node, desktop):
    """Which known message row layout this node is, or None."""
    attrs = attributes(node)
    if desktop and marked_desktop_row(node):
        value = desktop_message_label(node)
        if (MESSAGE_TIME.search(value) or voice.VOICE.search(value)
                or exposed_media(value, [value], [])[0]):
            return ROW_MARKED
    if whatsapp_direction(attrs) is not None:
        return ROW_STANDARD
    # Newer WhatsApp builds expose the conversation as a grid of rows
    # with no label or class on the row itself.
    if node.role == getattr(Role, "TABLEROW", None):
        if desktop and marked_inside(node):
            # The labelled message item sits inside the grid row. Return
            # None so the walk continues down and reads that item instead.
            return None
        return ROW_GRID
    if desktop and desktop_row(node, desktop_message_label(node)):
        return ROW_LOOSE
    return None


def grid_scan(row, budget):
    """Read a grid row in one walk: text, buttons, leaf labels and direction."""
    lines, controls, texts = [], [], []
    direction = None
    message_body = False
    nodes = budget.walk(row, skip=lambda n: n.role in {Role.EDITABLETEXT, Role.TOOLBAR})
    next(nodes, None)  # The outer grid row has no message content of its own.
    for node in nodes:
        attrs = attributes(node)
        if direction is None:
            direction = whatsapp_direction(attrs)
        message_body = message_body or "copyable-text" in attrs.get("class", "").split()
        name = label(node)
        if not name:
            continue
        if name.casefold() in STATUS_WORDS:
            # Only outgoing messages show a delivery status.
            direction = False if direction is None else direction
            continue
        if node.role in {Role.BUTTON, Role.MENUBUTTON}:
            controls.append(name)
        elif node.role in {Role.STATICTEXT, Role.GRAPHIC}:
            texts.append(name)
        if not node.firstChild and node.role in {Role.STATICTEXT, Role.GRAPHIC, Role.LINK, Role.HEADING}:
            lines.append(name)
        elif not lines and node.role in {Role.SECTION, Role.LISTITEM, Role.TABLECELL} \
                and MESSAGE_TIME.search(name):
            # Some builds put the whole message in one container's label.
            lines.append(name)
    return " ".join(lines)[:6000], direction, controls, texts, message_body


def grid_message(node, key, budget, latest_only, *, opening=False, include_outgoing=False):
    row_budget = budget.part(160, 0.08) if latest_only else (
        budget.part(120, 0.04) if opening else budget.part(60, 0.02)
    )
    text, direction, controls, texts, message_body = grid_scan(node, row_budget)
    value = USAGE_HINT.sub("", label(node) or text).strip(" ,.;")
    note = voice.details(value, controls, texts)
    media_kind, sender = exposed_media(value, controls, texts)
    # A grid wrapper may expose only a sender and time while its child
    # contains the actual emoji. Retain both if the wrapper omitted it.
    if not note and not media_kind and text and not EMOJI_SYMBOL.search(value):
        emoji = " ".join(part for part in texts if EMOJI_SYMBOL.search(part) and EMOJI_ONLY.fullmatch(part))
        if emoji:
            time = MESSAGE_TIME.search(value)
            value = (value[:time.start()].rstrip() + " " + emoji + " " + value[time.start():]
                     if time else emoji).strip()
    # Date dividers and notices carry no message time or media control.
    emoji_only = bool(EMOJI_SYMBOL.search(value) and EMOJI_ONLY.fullmatch(value))
    if not (note or media_kind or MESSAGE_TIME.search(value) or (message_body and value) or emoji_only):
        return None
    incoming = direction if direction is not None else not OUTGOING_LABEL.match(value)
    if not (incoming or latest_only or include_outgoing):
        return Message(str(key), "", False)
    if note is not None:
        sender, seconds = note
        return Message(str(key), incoming=bool(incoming), voice_note=True,
                       sender=sender, duration_seconds=seconds)
    if media_kind:
        return Message(str(key), value, bool(incoming), sender=sender, media_kind=media_kind)
    return Message(str(key), value, bool(incoming))


def row_message(node, kind, main, desktop, text_budget, latest_only, *, opening=False, include_outgoing=False):
    attrs = attributes(node)
    key = attrs.get("data-id") or attrs.get("id") or identity(node)
    if not key:
        return None
    direction = whatsapp_direction(attrs)
    value = desktop_message_label(node) if desktop else ""
    if kind == ROW_GRID:
        return grid_message(node, key, text_budget, latest_only, opening=opening, include_outgoing=include_outgoing)
    if direction is None and not value:
        return None
    if desktop and direction is None:
        # Direction can be on the row wrapper instead of the
        # focusable object inside it.
        for index, parent in enumerate(ancestors(node.parent)):
            if index >= 3 or parent == main:
                break
            direction = whatsapp_direction(attributes(parent))
            if direction is not None:
                break
    value = USAGE_HINT.sub("", value).strip(" ,.;")
    sent_label = SENT_ROW_LABEL.fullmatch(value) if desktop else None
    if sent_label and direction is not True:
        direction = False
        value = "You: " + sent_label["body"]
    incoming = direction if direction is not None else not OUTGOING_LABEL.match(value)
    if not (incoming or latest_only or include_outgoing):
        return Message(str(key), "", False)
    controls, text = voice_labels(node, text_budget)
    timestamp = MESSAGE_TIME.search(value)
    if timestamp and not text and not value[timestamp.end():].strip():
        sender_label = clean_sender(value[:timestamp.start()]).casefold()
        for control in controls:
            details = re.search(r"\bchat details for\s+(.+)$", control, re.IGNORECASE)
            if details and clean_sender(details[1]).casefold() == sender_label:
                return None
    note = voice.details(value, controls, text)
    if note is not None:
        sender, seconds = note
        return Message(str(key), incoming=bool(incoming), voice_note=True,
                       sender=sender, duration_seconds=seconds)
    media_kind, sender = exposed_media(value, controls, text)
    body = (value or text_from(node, text_budget))[:6000]
    if media_kind:
        return Message(str(key), body, bool(incoming), sender=sender, media_kind=media_kind)
    return Message(str(key), body, bool(incoming))


def conversation_header(main, budget, *, desktop):
    header = direct_header(main)
    if header is None and desktop:
        search = budget.part(120, 0.03)
        for node in search.walk(main, stop_at=lambda item: whatsapp_direction(attributes(item)) is not None):
            if attributes(node).get("tag") == "header":
                header = node
                break
    return header


def whatsapp(main, budget, context_key, *, latest_only=False, unread=None, unread_seen=(), include_outgoing=False, incoming_only=False):
    desktop = context_key[0] == "whatsapp.desktop"
    header = conversation_header(main, budget, desktop=desktop)
    if header is None:
        return None
    title, activity = whatsapp_header(header, budget.part(100, 0.06 if desktop else 0.03))
    pane_id = identity(main)
    # A missing title must not drop the check. Group headers can expose only
    # "X is typing" while a message arrives, which used to reset tracking.
    if not pane_id:
        return None
    unread_count = matching_unread_count(title, unread)
    rows = []
    text_budget = None
    row_limit = 1 if latest_only else max(8, min(unread_count + 4, 30))
    # Read mixed row layouts in newest-first order using the same
    # bounded budget. Picking only one layout can hide stickers or GIFs.
    order = []
    if latest_only or unread_count:
        row_budget = budget.part(800, 0.24)
    elif desktop:
        row_budget = budget.part(600, 0.20)
    else:
        row_budget = budget.part(300, 0.06)
    kind = None
    walker = row_budget.walk(
        main, reverse=True, skip=skip_chrome, stop_at=lambda node: kind is not None)
    for node in walker:
        kind = row_kind(node, desktop)
        if kind is None:
            continue
        if unread_count:
            attrs = attributes(node)
            key = str(attrs.get("data-id") or attrs.get("id") or identity(node))
            order.append(key)
            if key in unread_seen:
                continue
        if text_budget is None:
            text_budget = (budget.part(700, 0.18) if latest_only or unread_count
                           else budget.part(360, 0.075 if desktop else 0.045))
        message = row_message(node, kind, main, desktop, text_budget, latest_only,
                              opening=bool(unread_count), include_outgoing=include_outgoing)
        if message is not None and (not incoming_only or message.incoming):
            rows.append(message)
            if len(rows) >= row_limit:
                break
    sample = Sample((*context_key, pane_id), list(reversed(rows)), activity, title)
    sample.unread_count = unread_count
    sample.unread_order = tuple(reversed(order))
    return sample


def is_main_pane(node):
    attrs = attributes(node)
    return (attrs.get("id") == "main" or attrs.get("tag") == "main"
            or getattr(node, "landmark", None) == "main")


def has_footer_child(node):
    return any(attributes(child).get("tag") == "footer" for child in siblings(node.firstChild))


def whatsapp_root(focus):
    """The WhatsApp document holding focus, wherever focus is inside it."""
    desktop = is_desktop(focus)
    if not desktop and app_name(focus) not in BROWSERS:
        return None, None
    top = None
    for node in ancestors(focus):
        if node.role == Role.DOCUMENT:
            if desktop:
                return "whatsapp.desktop", node
            url = urlsplit(node.value or "")
            if url.scheme == "https" and url.hostname == "web.whatsapp.com":
                return url.hostname, node
            return None, None
        if desktop and (app_name(node) in DESKTOP_APPS or app_name(node) == "msedgewebview2"):
            top = node
    if desktop:
        root = getattr(getattr(focus, "treeInterceptor", None), "rootNVDAObject", None)
        return "whatsapp.desktop", root or top
    return None, None


CHAT_LIST_IDS = {"side", "pane-side"}


def search_pane(starts, budget, *, max_depth=5):
    """Breadth first search of one or more panels for the conversation pane.

    Panels are searched together, level by level, so a shallow pane is found
    before deep, busy panels are read. The first pass only checks the cheap
    "main" marker; the slower header and footer test runs afterwards.
    """
    if not isinstance(starts, (list, tuple)):
        starts = [starts]
    queue = [(node, 0) for node in starts]
    candidates = []
    # Reserve part of the budget for checking structurally valid panes
    # when the app does not expose an id or main landmark.
    markers = budget.part(max(1, int(budget.nodes * 0.7)),
                          max(0, (budget.end - monotonic()) * 0.7))
    while queue and markers.available():
        node, depth = queue.pop(0)
        markers.take()
        attrs = attributes(node)
        if attrs.get("id") == "main" or attrs.get("tag") == "main":
            return node
        if attrs.get("id") in CHAT_LIST_IDS or node.role == getattr(Role, "TABLE", None):
            continue
        child = node.firstChild
        if child is not None:
            candidates.append(node)
        if depth < max_depth:
            for _ in range(30):
                if child is None or not markers.available():
                    break
                queue.append((child, depth + 1))
                child = child.next
    for node in candidates:
        if not budget.available():
            break
        budget.take()
        if direct_header(node) is not None and (
                getattr(node, "landmark", None) == "main" or has_footer_child(node)):
            # Only the open conversation has a message box footer under its header.
            return node
    return None


def document_conversation(focus, budget):
    host, root = whatsapp_root(focus)
    if host != "whatsapp.desktop" or root is None or not identity(root):
        return None
    def skip(node):
        return attributes(node).get("id") in CHAT_LIST_IDS or node.role == Role.TABLE
    for node in budget.walk(root, reverse=True, skip=skip):
        if is_main_pane(node):
            return host, (root.windowHandle, identity(root)), node
    return None


def find_conversation(focus, budget=None):
    """Locate the open chat from anywhere in WhatsApp, such as the chat list.

    The conversation sits beside the chat list. Levels inside the chat list
    are skipped, then the panels beside each higher level are searched,
    nearest first. Returns the same (host, context key, pane) shape as
    context().
    """
    host, root = whatsapp_root(focus)
    if root is None or not identity(root):
        return None
    budget = budget or ScanBudget(0.25, 900)
    if host == "whatsapp.desktop" and focus.role == Role.DOCUMENT:
        active = document_conversation(focus, budget.part(450, 0.15))
        if active is not None:
            return active
    chain = []
    for node in ancestors(focus):
        if same_node(node, root) or node.role == Role.DOCUMENT:
            break
        chain.append(node)
    # Start at the chat list's outer panel, so no chat rows are searched.
    start = next((index for index, node in enumerate(chain)
                  if attributes(node).get("id") == "side"), 0)
    pane = None
    for node in chain[start:]:
        if not budget.available():
            break
        parent = node.parent
        if parent is None:
            break
        panels = []
        sibling = parent.firstChild
        for _ in range(30):
            if sibling is None:
                break
            if not same_node(sibling, node):
                panels.append(sibling)
            sibling = sibling.next
        if panels:
            pane = search_pane(panels, budget.part(400, budget.end - monotonic()))
        if pane is not None:
            break
    if pane is None and budget.available():
        pane = search_pane(root, budget, max_depth=14)
    if pane is None:
        return None
    if host == "whatsapp.desktop":
        return host, (root.windowHandle, identity(root)), pane
    path = urlsplit(root.value or "").path
    return host, (root.windowHandle, identity(root), path), pane


def anchor_message(anchor, *, incoming_only=False):
    sample = desktop_sample(anchor, background=True, latest_only=True, incoming_only=incoming_only)
    if sample and sample[1]:
        return sample[1][-1]
    return None


def chat_list_preview(focus):
    """Read only the focused chat-list row, never another conversation."""
    row = None
    for node in ancestors(focus):
        if node.role == Role.TABLEROW and row is None:
            row = node
        elif node.role == Role.TABLE:
            if row is not None and label(node).casefold() == "chat list":
                preview = " ".join(label(row).split())
                if MESSAGE_TIME.search(preview) or re.search(r"\byesterday\b", preview, re.IGNORECASE):
                    key = identity(row)
                    if key:
                        return Message(str(key), preview[:6000], True)
            break
    return None


UNREAD_PREFIX = re.compile(r"^(?:view status\s+)?(\d+) unread messages?\s+(.+)$", re.IGNORECASE)
CHAT_LIST_TIMESTAMP = re.compile(r"\b(?:[0-2]?\d:[0-5]\d|yesterday)\b", re.IGNORECASE)



def chat_list_activity(preview, title):
    """Read a transient status for the open chat from its chat-list label."""
    preview = " ".join(preview.translate(ACTIVITY_DIRECTION_MARKS).split())
    title = " ".join(title.translate(ACTIVITY_DIRECTION_MARKS).split())
    preview = re.sub(r"^view status\s+", "", preview, flags=re.IGNORECASE)
    unread = UNREAD_PREFIX.fullmatch(preview)
    if unread:
        preview = unread[2]
    match = re.fullmatch(
        rf"{re.escape(title)}(?:\s*[,–-]\s*|\s+)(?:(\d{{1,2}}:[0-5]\d(?:\s*[AP]M)?|yesterday)\s+)?(.+)",
        preview, re.IGNORECASE,
    )
    if not match:
        return None
    status = match[2].strip()
    # A plain preview can also be the last chat message. Without a
    # trailing live-status ellipsis, require an explicit sender and verb.
    explicit = re.fullmatch(
        r".+?\s+(?:is|are)\s+(?:typing(?: a message)?|recording(?: audio| a voice message| a voice note)?)",
        status, re.IGNORECASE,
    )
    if not status.endswith(("…", "...")) and not explicit:
        return None
    return activity_from_text(status)


def desktop_chat_list_activity(pane, title):
    """Poll the active chat's preview even when WhatsApp emits no event."""
    if not title:
        return None
    _, root = whatsapp_root(pane)
    if root is None:
        return None
    budget = ScanBudget(0.075, 350)
    for node in budget.walk(root, skip=lambda item: same_node(item, pane)):
        if node.role != Role.TABLE or label(node).casefold() != "chat list":
            continue
        for row in budget.walk(node, stop_at=lambda item: item.role == Role.TABLEROW):
            if row.role == Role.TABLEROW:
                activity = chat_list_activity(label(row), title)
                if activity:
                    return activity
        break
    return None


def chat_list_unread(focus):
    preview = chat_list_preview(focus)
    if preview is None:
        return None
    match = UNREAD_PREFIX.fullmatch(preview.text)
    if match is None:
        return None
    title = CHAT_LIST_TIMESTAMP.split(match[2], maxsplit=1)[0].strip()
    return (title, int(match[1])) if title else None


def matching_unread_count(title, unread):
    if unread is None:
        return 0
    expected, count = unread
    normalize = lambda label: " ".join(label.casefold().split()).strip("* ")
    return count if title and normalize(title) == normalize(expected) else 0


def latest_message(focus, anchor=None, *, remember=None, incoming_only=False):
    """Return (status, message). status: ok, preview, no_whatsapp, no_chat or unreadable.

    Pressed on request, so the search may take longer than automatic checks.
    """
    try:
        active = context(focus)
        if active is not None and not active[0].startswith("whatsapp."):
            active = None
        host, root = whatsapp_root(focus)
        in_whatsapp = root is not None
        same_document = (in_whatsapp and host == "whatsapp.desktop"
                         and anchor is not None
                         and (root.windowHandle, identity(root)) == anchor[1])
        if active is None and anchor is not None and (not in_whatsapp or same_document):
            # The chat used last, found while focus was in it, is the fastest
            # and most reliable route from the chat list or another app.
            message = anchor_message(anchor, incoming_only=incoming_only)
            if message is not None:
                return "ok", message
        if active is None and in_whatsapp:
            active = find_conversation(focus, ScanBudget(1.0, 3000))
        if active is None:
            preview = chat_list_preview(focus) if in_whatsapp else None
            if preview is not None:
                return "preview", preview
            return ("no_chat" if in_whatsapp else "no_whatsapp"), None
        host, context_key, pane = active
        if remember is not None and host == "whatsapp.desktop":
            remember(anchor_for(active))
        snapshot = whatsapp(pane, ScanBudget(0.30, 1500), (host, *context_key), latest_only=True, incoming_only=incoming_only)
        if snapshot and snapshot[1]:
            return "ok", snapshot[1][-1]
        preview = chat_list_preview(focus) if in_whatsapp else None
        if preview is not None:
            return "preview", preview
        return "unreadable", None
    except (AttributeError, COMError, RuntimeError, ValueError):
        return "unreadable", None


def latest_whatsapp_message(focus):
    return latest_message(focus)[1]


def anchor_for(active):
    pane = active[2]
    handle = getattr(pane, "event_windowHandle", None) or pane.windowHandle
    object_id = getattr(pane, "event_objectID", None)
    child_id = getattr(pane, "event_childID", None) or identity(pane)
    return (*active, (handle, -4 if object_id is None else object_id, child_id))


def desktop_anchor(focus, *, search=False):
    try:
        active = context(focus)
        if active is None and search:
            active = find_conversation(focus)
        if active and active[0] == "whatsapp.desktop":
            return anchor_for(active)
    except (AttributeError, COMError, RuntimeError, ValueError):
        pass
    return None


def web_typing_anchor(focus, title):
    if not title:
        return None
    active = context(focus)
    if active is not None and active[0] == "web.whatsapp.com":
        return anchor_for(active), title
    return None


def background_web_activity(saved):
    """Read only the saved WhatsApp Web chat header from a background tab."""
    try:
        anchor, title = saved
        _, context_key, pane, locator = anchor
        from NVDAObjects.IAccessible import getNVDAObjectFromEvent

        if all(item is not None for item in locator):
            try:
                fresh = getNVDAObjectFromEvent(*locator)
            except (COMError, OSError, RuntimeError, ValueError):
                fresh = None
            if fresh is not None:
                if not same_node(fresh, pane):
                    return None
                pane = fresh
        host, root = whatsapp_root(pane)
        if host != "web.whatsapp.com" or (
            root.windowHandle, identity(root), urlsplit(root.value or "").path
        ) != context_key:
            return None
        header = direct_header(pane)
        if header is None:
            return None
        current_title, activity = whatsapp_header(header, ScanBudget(0.06, 100))
        if current_title.casefold() != title.casefold():
            return None
        return activity
    except (AttributeError, COMError, OSError, RuntimeError, ValueError):
        return None


def desktop_sample(anchor, *, background=False, latest_only=False, unread=None, unread_seen=(), include_outgoing=False, incoming_only=False):
    try:
        host, context_key, pane, locator = anchor
        if background:
            try:
                from NVDAObjects.IAccessible import getNVDAObjectFromEvent

                fresh = getNVDAObjectFromEvent(*locator) if all(item is not None for item in locator) else None
                if same_node(fresh, pane):
                    pane = fresh
            except (ImportError, COMError, OSError, RuntimeError, ValueError):
                # Retain the existing IA2 pane when a fresh lookup is
                # temporarily unavailable.
                pass
        budget = ScanBudget(0.30, 1500) if latest_only else ScanBudget(0.30, 900)
        sample = whatsapp(pane, budget, (host, *context_key), latest_only=latest_only, unread=unread, unread_seen=unread_seen, include_outgoing=include_outgoing, incoming_only=incoming_only)
        if sample is not None and not latest_only and sample[2] is None:
            try:
                activity = desktop_chat_list_activity(pane, sample.title)
            except (AttributeError, COMError, OSError, RuntimeError, ValueError):
                activity = None
            if activity:
                updated = Sample(sample[0], sample[1], activity, sample.title)
                updated.unread_count = sample.unread_count
                updated.unread_order = sample.unread_order
                sample = updated
        return sample
    except (AttributeError, COMError, RuntimeError, ValueError):
        return None


def snapshot(focus, *, include_outgoing=False):
    try:
        active = context(focus)
        if active is None:
            return None
        host, context_key, main = active
        if host == "chatgpt.com":
            return chatgpt(main, refresh_budget(), (host, *context_key))
        return whatsapp(main, refresh_budget(), (host, *context_key), include_outgoing=include_outgoing)
    except (AttributeError, COMError, RuntimeError, ValueError):
        # Controls may disappear between any two accessibility calls.
        return None


# Words kept in support reports. Everything else is masked so a report
# shows the shape of WhatsApp's labels without any message content.
REPORT_WORDS = {
    "you", "is", "are", "and", "typing", "recording", "audio", "voice", "message",
    "note", "photo", "image", "picture", "sticker", "video", "gif", "for", "more",
    "options", "press", "enter", "online", "last", "seen", "transcript", "play",
    "pause", "people", "participants", "from", "sent", "by", "view", "once",
    "am", "pm", "group", "info", "click", "here", "unread", "messages", "today",
    "yesterday", "header", "footer", "main", "read", "delivered", "pending", "react",
    "reply", "forward", "edited", "deleted", "this", "was", "msg", "dblcheck", "check",
    "time", "contact", "details", "profile", "menu", "search", "call", "starred", "pinned",
    "side", "pane", "app", "wrapper", "web", "two", "three", "panel", "conversation", "os", "win",
    "chat", "chats", "list", "archived", "status", "channels", "communities", "muted",
}
REPORT_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def mask(text):
    text = REPORT_WORD.sub(
        lambda match: match.group() if match.group().casefold() in REPORT_WORDS else "w", text or "")
    return re.sub(r"\d", "9", text)[:120]


def role_name(node):
    role = getattr(node, "role", None)
    return getattr(role, "name", role)


def report_line(node, depth):
    attrs = attributes(node)
    classes = " ".join(c for c in attrs.get("class", "").split() if not c.startswith("x"))
    extra = " ".join(f"{key}={mask(str(attrs[key]))}" for key in ("xml-roles", "live", "id")
                     if attrs.get(key))
    return (f"{'  ' * min(depth, 14)}{role_name(node)} tag={attrs.get('tag', '')} "
            f"class={classes[:60]} {extra} label={mask(label(node))!r}").rstrip()


def report_tree(root, budget, lines, *, max_depth=12):
    depths = {identity(root): 0}
    for node in budget.walk(root):
        parent = getattr(node, "parent", None)
        depth = 0 if same_node(node, root) else depths.get(identity(parent), 0) + 1
        depths[identity(node)] = depth
        if depth <= max_depth:
            lines.append(report_line(node, depth))


def media_attempt_report(focus, result):
    """Capture a small masked trace before a dialog can move focus."""
    lines = [f"result: {result}", f"app: {app_name(focus)}  focus: {role_name(focus)}"]
    try:
        scope = focus
        for depth, node in enumerate(ancestors(focus)):
            if depth >= 12:
                break
            lines.append(f"ancestor {depth}: " + report_line(node, 0))
            if node.role == Role.DOCUMENT:
                break
            if (node.role == getattr(Role, "DIALOG", None)
                    or attributes(node).get("xml-roles") == "dialog"):
                scope = node
        lines.append("media command subtree:")
        report_tree(scope, ScanBudget(0.12, 50), lines, max_depth=7)
    except (AttributeError, COMError, OSError, RuntimeError, ValueError) as error:
        lines.append(f"error: {type(error).__name__}")
    return "\n".join(lines)


def structure_report(focus, *, budget=None):
    """Describe the chat's accessibility structure with all content masked."""
    lines = ["Chat Media Access structure report 29", "build: 1.0.9 WhatsApp inbox"]
    try:
        active = context(focus) or find_conversation(focus)
        lines.append(f"app: {app_name(focus)}  desktop: {is_desktop(focus)}  focus: {role_name(focus)}")
        if focus.role in {Role.SECTION, Role.BUTTON, Role.GRAPHIC}:
            lines.append("focused subtree:")
            report_tree(focus, ScanBudget(0.15, 45), lines, max_depth=7)
        if active is None:
            lines.append("context: not recognized")
            for depth, node in enumerate(ancestors(focus)):
                lines.append(f"ancestor {depth}: " + report_line(node, 0))
                if node.role == Role.DOCUMENT:
                    break
                parent = node.parent
                sibling = parent.firstChild if parent is not None else None
                for _ in range(8):
                    if sibling is None:
                        break
                    if not same_node(sibling, node):
                        lines.append("  beside: " + report_line(sibling, 0)
                                     + f" header={direct_header(sibling) is not None}"
                                     + f" footer={has_footer_child(sibling)}")
                    sibling = sibling.next
            lines.append("deep search for the conversation:")
            host_name, root = whatsapp_root(focus)
            found = None
            if root is not None:
                for node in ScanBudget(2.0, 6000).walk(
                        root, skip=lambda n: attributes(n).get("id") in CHAT_LIST_IDS):
                    attrs = attributes(node)
                    if attrs.get("id") == "main" or attrs.get("tag") == "main" or (
                            direct_header(node) is not None and has_footer_child(node)):
                        found = node
                        break
            if found is None:
                lines.append("  none found: no chat seems to be open")
            else:
                path = [found, *list(ancestors(found.parent))[:10]]
                for depth, node in enumerate(path):
                    lines.append(f"  up {depth}: " + report_line(node, 0))
            if found is None:
                return "\n".join(lines)
            active = host_name, (), found
        host, _context_key, pane = active
        desktop = host == "whatsapp.desktop"
        lines.append(f"context: {host}")
        lines.append("pane children:")
        for child in siblings(pane.firstChild):
            lines.append(report_line(child, 1))
        header = direct_header(pane)
        if header is not None:
            lines.append("header:")
            report_tree(header, ScanBudget(0.1, 40), lines, max_depth=6)
        rows = []
        kinds = {}
        for node in ScanBudget(0.2, 600).walk(pane, reverse=True, skip=skip_chrome,
                                              stop_at=lambda n: row_kind(n, desktop) is not None):
            kind = row_kind(node, desktop)
            if kind is not None:
                rows.append(node)
                kinds[kind] = kinds.get(kind, 0) + 1
                if len(rows) >= 3:
                    break
        names = {ROW_MARKED: "marked", ROW_STANDARD: "standard", ROW_GRID: "grid", ROW_LOOSE: "loose"}
        lines.append("row layouts found: " + (", ".join(f"{names[k]}={v}" for k, v in kinds.items()) or "none"))
        for index, row in enumerate(rows, 1):
            lines.append(f"row {index} (newest first):")
            report_tree(row, ScanBudget(0.1, 60), lines)
            message = row_message(row, row_kind(row, desktop), pane, desktop, ScanBudget(0.1, 200), True)
            if message is not None:
                lines.append(f"  read as: incoming={message.incoming} voice={message.voice_note} "
                             f"media={message.media_kind or '-'} text={mask(message.text)!r}")
            else:
                lines.append("  read as: skipped")
        if desktop:
            if header is not None:
                title, header_status = whatsapp_header(header, ScanBudget(0.20, 150))
                preview_status = desktop_chat_list_activity(pane, title)
                lines.append(f"typing diagnostics: title found={bool(title)}; "
                             f"header={header_status[0] if header_status else 'none'}; "
                             f"list preview={preview_status[0] if preview_status else 'none'}")
        status, _message = latest_message(focus)
        lines.append(f"newest message status: {status}")
    except (AttributeError, COMError, RuntimeError, ValueError) as error:
        lines.append(f"error: {type(error).__name__}")
    return "\n".join(lines)
