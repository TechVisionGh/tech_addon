"""Find explicit WhatsApp media and capture only visible artwork."""

import ctypes
from itertools import islice
from ctypes import wintypes
from dataclasses import dataclass
import re

from comtypes import COMError
from controlTypes import Role, State

from . import browser


GENERIC = {"photo", "image", "picture", "sticker", "gif", "video", "graphic",
           "open image", "open photo", "open sticker", "view photo"}
RESTRICTED = re.compile(r"\b(?:view once|one[- ]time view|open once)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Target:
    obj: object | None
    kind: str
    description: str = ""
    preview: bool = False


def target_in(container, budget, *, picker=False, preview=False, focused_kind=""):
    # Keep captures away from the text around the media. Require a
    # unique graphic after excluding obvious profile pictures and icons.
    row_label = browser.USAGE_HINT.sub("", browser.label(container)).strip(" ,.;")
    if RESTRICTED.search(row_label):
        return None
    row_kind, _ = browser.exposed_media(row_label, [], [])
    candidates = {}
    unnamed_tiles = {}
    row_bounds = getattr(container, "location", None) if row_kind else None
    controls = []
    for node in budget.walk(container):
        name = browser.label(node)
        if RESTRICTED.search(name):
            return None
        attrs = browser.attributes(node)
        graphic = node.role == Role.GRAPHIC or attrs.get("tag") == "img" or (preview and attrs.get("tag") == "canvas")
        button = node.role == Role.BUTTON and (browser.MEDIA_CONTROL.fullmatch(
            " ".join(name.split()).strip(" .")
        ) or browser.NAMED_MEDIA.fullmatch(" ".join(name.split()).strip(" .")))
        if not graphic and not button:
            if (row_bounds and not name and attrs.get("tag") == "div"
                    and not browser.same_node(node, container) and not node.firstChild):
                rect = getattr(node, "location", None)
                if (rect and min(rect.width, rect.height) >= 80
                        and rect.width <= row_bounds.width * 0.85
                        and rect.height <= row_bounds.height
                        and row_bounds.left <= rect.left < rect.right <= row_bounds.right
                        and row_bounds.top <= rect.top < rect.bottom <= row_bounds.bottom):
                    unnamed_tiles[(rect.left, rect.top, rect.width, rect.height)] = node
            continue
        hint = " ".join((name, attrs.get("class", ""), attrs.get("id", ""))).lower()
        if any(word in hint for word in ("profile picture", "avatar", "emoji")):
            continue
        location = node.location
        states = getattr(node, "states", ())
        hidden = any(state is not None and state in states for state in (
            getattr(State, "INVISIBLE", None), getattr(State, "OFFSCREEN", None),
        ))
        if hidden or not location or location.width < 40 or location.height < 40:
            continue
        if button:
            # WhatsApp can expose the whole thumbnail as a focusable button.
            # Ignore small toolbar icons and generic playback controls.
            if min(location.width, location.height) >= 64:
                controls.append((node, browser.MEDIA_KIND[button[1].lower()]))
        if graphic:
            generic_label = (name.casefold() in GENERIC or browser.MEDIA_CONTROL.fullmatch(name)
                             or browser.NAMED_MEDIA.fullmatch(name) or browser.MEDIA_LABEL.fullmatch(name))
            description = name if not generic_label else ""
            # Screen coordinates are what the capture uses. Placeholder
            # layers can be separate accessible objects with identical bounds.
            rectangle = (getattr(location, "left", None), getattr(location, "top", None),
                         location.width, location.height)
            if None in rectangle:
                rectangle = (*rectangle, browser.identity(node))
            if rectangle not in candidates or description:
                candidates[rectangle] = (node, description)
    if not candidates and len(controls) == 1:
        node, kind = controls[0]
        return Target(node, kind)
    if len(candidates) != 1:
        if focused_kind and candidates and budget.available():
            bounds = getattr(container, "location", None)
            if bounds and min(bounds.width, bounds.height) >= 64:
                return Target(container, focused_kind)
        if row_kind and budget.available() and len(unnamed_tiles) == 1 and not candidates and not controls:
            return Target(next(iter(unnamed_tiles.values())), row_kind)
        # Report recognition separately when no safe crop is available.
        return Target(None, focused_kind or row_kind) if focused_kind or row_kind else None
    node, description = next(iter(candidates.values()))
    # The capture requires positive identification as chat artwork.
    kind, _sender = browser.exposed_media(
        row_label, [browser.label(node), *(browser.label(button) for button, _ in controls)], [],
    )
    kind = kind or focused_kind
    if not kind and browser.marked_desktop_row(container):
        return None
    if not kind and not browser.same_node(container, node) and not (picker or preview):
        return None
    return Target(node, kind or ("sticker" if picker else "image"), description, preview)


VIEWER_LABEL = re.compile(r"\b(?:media viewer|photo viewer|image viewer|photo preview|image preview)\b", re.IGNORECASE)
SECTION_VIEWER = re.compile(
    r"\breply\b.*\breact\b.*\bforward\b.*\bmenu\b", re.IGNORECASE
)
VIEWER_TOOLS = re.compile(r"^(?:zoom(?: in| out)?|download|next (?:image|photo)|previous (?:image|photo))$", re.IGNORECASE)


def viewer_target(chain, budget):
    # A desktop preview may open alongside the focused toolbar.
    neighbors = []
    for node in chain:
        if node.role == Role.DOCUMENT:
            break
        neighbors.extend((getattr(node, "next", None), getattr(node, "previous", None)))
    for dialog in (*chain, *neighbors):
        if dialog is None or not budget.available():
            continue
        if dialog.role != getattr(Role, "DIALOG", None) and "dialog" not in browser.attributes(dialog).get("xml-roles", "").split() and not VIEWER_LABEL.search(browser.label(dialog)):
            continue
        name = browser.label(dialog)
        if RESTRICTED.search(name):
            return Target(None, "image", preview=True)
        explicit = bool(VIEWER_LABEL.search(name))
        controls = []
        for node in budget.part(45, 0.05).walk(dialog):
            name = browser.label(node)
            if RESTRICTED.search(name):
                return Target(None, "image", preview=True)
            if node.role == Role.BUTTON:
                controls.append(name)
        if explicit or (any(name.strip().casefold() in {"close", "close viewer", "close preview", "close media viewer"} for name in controls)
                        and any(VIEWER_TOOLS.fullmatch(name) for name in controls)):
            target = target_in(dialog, budget, preview=True)
            if target and target.obj is not None:
                return Target(target.obj, target.kind, target.description, preview=True)
            return Target(None, "image", preview=True)
    return None


FOCUSED_MEDIA_LABEL = re.compile(r"\b(?:picture|photo|image|sticker|gif)$", re.IGNORECASE)


def focused_media_kind(chain):
    focus = chain[0]
    if focus.role != Role.BUTTON or not FOCUSED_MEDIA_LABEL.search(browser.label(focus)):
        return ""
    for row in chain[1:]:
        if browser.marked_desktop_row(row):
            return browser.exposed_media(browser.label(row), [], [])[0]
    return ""


PICKER_LABEL = re.compile(r"^(?P<kind>stickers?|gifs?|emojis?)(?: picker| panel| results| grid)?$", re.IGNORECASE)
PICKER_ITEM = {"BUTTON", "GRAPHIC", "LISTITEM", "GRIDCELL", "TABLECELL", "OPTION"}


def picker_selection(focus, chain):
    if browser.role_name(focus) not in PICKER_ITEM:
        return None
    for node in chain[1:7]:
        if node.role == Role.DOCUMENT or browser.marked_desktop_row(node):
            break
        name = browser.label(node).strip()
        match = PICKER_LABEL.fullmatch(name)
        if match:
            return match["kind"].lower().rstrip("s"), browser.label(focus).strip()
    return None


def picker_focus_label(focus):
    if browser.whatsapp_root(focus)[1] is None:
        return ""
    item = picker_selection(focus, list(islice(browser.ancestors(focus), 7)))
    return item[0] if item and not item[1] else ""


def selection(focus, *, latest=False):
    try:
        active = browser.context(focus)
        if active is not None and not active[0].startswith("whatsapp."):
            active = None
        if browser.whatsapp_root(focus)[1] is None:
            # Only WhatsApp Desktop or web.whatsapp.com, never other sites.
            return None
        # On request only, but still bounded so NVDA never freezes.
        budget = browser.ScanBudget(0.25, 800)
        chain = list(islice(browser.ancestors(focus), 16))
        if any(RESTRICTED.search(browser.label(node)) for node in chain[:6]):
            return None
        item = picker_selection(focus, chain)
        if item and not latest:
            kind, name = item
            if kind == "emoji":
                return Target(focus, kind, name) if name else Target(None, kind)
            target = target_in(focus, budget.part(80, 0.04), picker=True, focused_kind=kind)
            if target is not None and target.obj is not None:
                return target
            if name and not browser.MEDIA_CONTROL.fullmatch(name) and not browser.NAMED_MEDIA.fullmatch(name):
                return Target(focus, kind, name)
            return Target(None, kind)
        preview = viewer_target(chain, budget)
        if preview is not None:
            return preview
        if active is None and latest:
            # The chat list can have focus while a chat is open beside it.
            active = browser.find_conversation(focus)
        if latest and active:
            pane = active[2]
            for node in budget.walk(pane, reverse=True):
                if browser.row_kind(node, active[0] == "whatsapp.desktop") is not None:
                    target = target_in(node, budget.part(80, 0.03))
                    if target is not None:
                        return target
            return None
        chain = chain[:8]
        kind = focused_media_kind(chain)
        if kind:
            return target_in(focus, budget, focused_kind=kind)
        if focus.role == Role.SECTION and len(chain) > 1:
            if (active is None and browser.is_desktop(focus)
                    and SECTION_VIEWER.search(" ".join(browser.label(focus).split()))):
                target = target_in(focus, budget.part(140, 0.10), preview=True)
                return target or Target(None, "image", preview=True)
            # Some WhatsApp accessibility overlays are siblings of the
            # conversation pane. Inspect just the focused section for a
            # unique, explicitly named media control.
            target = target_in(focus, budget.part(120, 0.08))
            if target is not None:
                return target
        for index, node in enumerate(chain):
            if node.role == Role.BUTTON:
                target = target_in(node, budget.part(35, 0.025))
                if target is not None:
                    return target
            if browser.row_kind(node, browser.is_desktop(focus)) is not None:
                return target_in(node, budget)
            if node.role == Role.TABLEROW and browser.whatsapp_root(focus)[1] is not None:
                return target_in(node, budget)
            if index < 3 and re.search(r"\bsticker\b", browser.label(node), re.IGNORECASE):
                target = target_in(node, budget, picker=True)
                if target is not None:
                    return target
        # A graphic itself can be focused in the picker or photo preview.
        if focus.role == Role.GRAPHIC:
            return target_in(focus, budget)
    except (AttributeError, COMError, RuntimeError, ValueError):
        pass
    return None


class CaptureError(ValueError):
    """A capture check failed without exposing chat data."""


def foreground_capture_root(user32, media_window):
    """Resolve the capture surface from live Win32 window ownership."""
    foreground = user32.GetForegroundWindow()
    root = user32.GetAncestor(foreground, 2) if foreground else None
    media_root = user32.GetAncestor(media_window, 2) if media_window else None
    if not root or not media_root:
        raise CaptureError("media or foreground window is unavailable")
    if root != media_root:
        owner = user32.GetAncestor(root, 3)
        if not owner or owner != user32.GetAncestor(media_root, 3):
            raise CaptureError("media belongs to a different foreground window")
    return foreground, root


def capture(target):
    from screenBitmap import ScreenBitmap

    obj = target.obj
    bounds = obj.location
    if (not bounds or State.INVISIBLE in obj.states or State.OFFSCREEN in obj.states
            or not 40 <= bounds.width <= 3840 or not 40 <= bounds.height <= 2160):
        raise CaptureError("media bounds missing or hidden")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetForegroundWindow.argtypes = ()
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.WindowFromPoint.argtypes = (wintypes.POINT,)
    user32.WindowFromPoint.restype = wintypes.HWND
    foreground, root = foreground_capture_root(user32, obj.windowHandle)
    window = wintypes.RECT()
    if not user32.GetWindowRect(root, ctypes.byref(window)):
        raise CaptureError("foreground bounds unavailable")
    if (bounds.left < window.left or bounds.top < window.top
            or bounds.right > window.right or bounds.bottom > window.bottom):
        raise CaptureError("media bounds extend outside the foreground window")
    points = ((bounds.left + 2, bounds.top + 2), (bounds.right - 3, bounds.top + 2),
              (bounds.left + 2, bounds.bottom - 3), (bounds.right - 3, bounds.bottom - 3),
              ((bounds.left + bounds.right) // 2, (bounds.top + bounds.bottom) // 2))
    for point in points:
        owner = user32.WindowFromPoint(wintypes.POINT(*point))
        if not owner or user32.GetAncestor(owner, 2) != root:
            raise CaptureError("another window covers the media region")
    scale = min(1.0, 768 / max(bounds.width, bounds.height))
    width, height = max(1, int(bounds.width * scale)), max(1, int(bounds.height * scale))
    bitmap = ScreenBitmap(width, height)
    pixels = bitmap.captureImage(bounds.left, bounds.top, bounds.width, bounds.height)
    if foreground != user32.GetForegroundWindow():
        raise CaptureError("foreground window changed during capture")
    return bytes(pixels), width, height
