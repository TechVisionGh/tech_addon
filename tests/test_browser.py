import importlib
from itertools import count
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

plugins = Path(__file__).resolve().parents[1] / "addon/globalPlugins/chatMediaAccess"
test_package = ModuleType("_chat_media_browser_test")
test_package.__path__ = [str(plugins)]
roles = (
    "BUTTON MENUBUTTON EDITABLETEXT TOOLBAR DOCUMENT STATICTEXT GRAPHIC LINK "
    "HEADING ARTICLE SECTION LISTITEM TABLE TABLECELL TABLEROW LANDMARK DIALOG"
).split()
Role = SimpleNamespace(**{role: role for role in roles})
State = SimpleNamespace(EDITABLE="editable")
with patch.dict(sys.modules, {
    test_package.__name__: test_package,
    "comtypes": SimpleNamespace(COMError=type("COMError", (Exception,), {})),
    "controlTypes": SimpleNamespace(Role=Role, State=State),
}):
    browser = importlib.import_module(f"{test_package.__name__}.browser")
    tracker_module = importlib.import_module(f"{test_package.__name__}.tracker")
    Tracker, Message = tracker_module.Tracker, tracker_module.Message
    formatting = importlib.import_module(f"{test_package.__name__}.formatting")
    media = importlib.import_module(f"{test_package.__name__}.media")
    vision = importlib.import_module(f"{test_package.__name__}.vision")


class Node:
    ids = count(1)

    def __init__(self, role=Role.SECTION, name="", attrs=None, app="whatsapp.root",
                 children=(), value=""):
        self.role = role
        self.name = name
        self.value = value
        self.IA2Attributes = attrs or {}
        self.IAccessibleObject = SimpleNamespace(uniqueID=next(self.ids))
        self.windowHandle = 1
        self.appModule = SimpleNamespace(appName=app)
        self.states = {State.EDITABLE} if role == Role.EDITABLETEXT else set()
        self.parent = self.next = self.previous = None
        self.firstChild = children[0] if children else None
        self.lastChild = children[-1] if children else None
        for i, child in enumerate(children):
            child.parent = self
            if i:
                child.previous = children[i - 1]
                children[i - 1].next = child


class DesktopTests(unittest.TestCase):
    def make_chat(self, *, desktop=True, url="", explicit_main=True):
        composer = Node(Role.EDITABLETEXT, app="msedgewebview2" if desktop else "chrome")
        header = Node(name="Test conversation", attrs={"tag": "header"})
        incoming = Node(attrs={"class": "message-in"},
                        children=[Node(Role.STATICTEXT, "Ama: Hello")])
        outgoing = Node(attrs={"class": "message-out"},
                        children=[Node(Role.STATICTEXT, "My own message")])
        footer = Node(attrs={"tag": "footer"}, children=[composer])
        main = Node(attrs={"id": "main"} if explicit_main else {},
                    app="whatsapp.root" if desktop else "chrome",
                    children=[header, incoming, outgoing, footer])
        document = Node(Role.DOCUMENT, value=url, children=[main])
        return composer, document

    def test_desktop_handles_embedded_renderer_and_blank_document_url(self):
        composer, _ = self.make_chat()
        context, rows, _ = browser.snapshot(composer)
        self.assertEqual(context[0], "whatsapp.desktop")
        self.assertEqual([row.text for row in rows if row.incoming], ["Ama: Hello"])
        self.assertFalse(rows[-1].incoming)

    def test_desktop_can_find_chat_pane_through_composer_footer(self):
        composer, _ = self.make_chat(explicit_main=False)
        self.assertEqual(browser.snapshot(composer)[0][0], "whatsapp.desktop")

    def test_desktop_reads_accessible_message_sections_without_html_classes(self):
        composer = Node(Role.EDITABLETEXT)
        header = Node(name="Test conversation", attrs={"tag": "header"})
        old = Node(name="Ama: Previous message. For more options, press Enter")
        new = Node(Role.LISTITEM, "Ama: New message. For more options, press Enter")
        sent = Node(name="You: My own reply. For more options, press Enter")
        thread = Node(attrs={"xml-roles": "log"}, children=[old, new, sent])
        footer = Node(attrs={"tag": "footer"}, children=[composer])
        main = Node(attrs={"id": "main"}, children=[header, thread, footer])
        Node(Role.DOCUMENT, children=[main])
        active, rows, _ = browser.snapshot(composer)
        self.assertEqual([row.text for row in rows if row.incoming],
                         ["Ama: Previous message", "Ama: New message"])
        self.assertFalse(rows[-1].incoming)
        self.assertEqual(browser.snapshot(composer)[1], rows)

    def test_announces_new_marked_row_with_focus_on_existing_message(self):
        header = Node(name="Test conversation", attrs={"tag": "header"})
        attrs = {"class": "x78zum5 xdt5ytf focusable-list-item x1klvx2g", "tag": "div"}
        old = Node(Role.LISTITEM, "Test contact Earlier text 03:24", attrs)
        thread = Node(children=[old])
        main = Node(attrs={"id": "main"}, children=[header, thread])
        Node(Role.DOCUMENT, children=[main])
        tracking = Tracker()
        active, rows, _ = browser.snapshot(old)
        tracking.update(active, rows, 0)
        self.assertFalse(tracking.pending)
        new = Node(Role.LISTITEM, "Test contact New text 03:25", attrs)
        new.parent = thread
        old.next = new
        new.previous = old
        thread.lastChild = new
        for time in (1, 2):
            active, rows, _ = browser.snapshot(old)
            tracking.update(active, rows, time)
        self.assertEqual(list(tracking.pending), ["Test contact New text 03:25"])

    def test_voice_note_uses_player_duration_and_sender_and_reads_exposed_transcript(self):
        marker = {"class": "focusable-list-item"}
        sender = Node(Role.LISTITEM, "Ama Voice message 14:21", marker, children=[
            Node(Role.BUTTON, "Play voice message"),
            Node(Role.STATICTEXT, "0:37"),
            Node(Role.STATICTEXT, "Transcript: Meet me outside."),
        ])
        header = Node(name="Test chat", attrs={"tag": "header"})
        pane = Node(attrs={"id": "main"}, children=[header, sender])
        Node(Role.DOCUMENT, children=[pane])
        _, rows, _ = browser.snapshot(sender)
        self.assertTrue(rows[0].voice_note)
        self.assertEqual((rows[0].sender, rows[0].duration_seconds), ("Ama", 37))
        self.assertEqual(browser.voice_transcript(sender), "Meet me outside.")

    def test_voice_note_ignores_delivery_time_and_normal_text(self):
        voice = browser.voice
        self.assertEqual(voice.details("Ama Voice message 14:21",
                                      ["Play voice message"], ["14:21"]), ("Ama", None))
        self.assertIsNone(voice.details("Ama Please replay the voice message 14:21", [], []))
        self.assertEqual(voice.details("Voice message from Ama, 1:02 14:21", [], []),
                         ("Ama", 62))

    def test_typing_status_does_not_change_conversation_identity(self):
        contact = Node(Role.STATICTEXT, "Test chat")
        status = Node(Role.STATICTEXT, "online")
        header = Node(attrs={"tag": "header"}, children=[contact, status])
        composer = Node(Role.EDITABLETEXT)
        main = Node(attrs={"id": "main"}, children=[header, composer])
        Node(Role.DOCUMENT, children=[main])
        active, _, state = browser.snapshot(composer)
        self.assertIsNone(state)
        status.name = "Ama is typing…"
        updated, _, state = browser.snapshot(composer)
        self.assertEqual(updated, active)
        self.assertEqual(state, ("typing", "Ama"))
        status.name = "typing..."
        self.assertEqual(browser.snapshot(composer)[2], ("typing", ""))
        status.name = "Ama is recording audio…"
        self.assertEqual(browser.snapshot(composer)[2], ("recording", "Ama"))

    def test_typing_announces_once_per_session(self):
        tracker = Tracker()
        self.assertTrue(tracker.new_activity(("typing", "Ama"), 1))
        self.assertFalse(tracker.new_activity(("typing", "Ama"), 1.5))
        self.assertFalse(tracker.new_activity(None, 2))
        self.assertFalse(tracker.new_activity(("typing", "Ama"), 2.1))
        self.assertFalse(tracker.new_activity(None, 3.2))
        self.assertTrue(tracker.new_activity(("typing", "Ama"), 4))
        tracker.reset("different chat")
        self.assertTrue(tracker.new_activity(("typing", "Ama"), 5))
        self.assertTrue(tracker.new_activity(("recording", "Ama"), 5.5))
        self.assertFalse(tracker.new_activity(("recording", "Ama"), 6))
        self.assertEqual(browser.exposed_media("Ama Photo 14:21", [], []), ("image", "Ama"))

    def test_last_chat_message_reads_existing_outgoing_without_polling(self):
        marker = "focusable-list-item"
        older = Node(Role.LISTITEM, "Ama Earlier 03:25", {"class": marker})
        latest = Node(Role.LISTITEM, "You: Already sent 03:26", {"class": marker})
        header = Node(name="Test chat", attrs={"tag": "header"})
        composer = Node(Role.EDITABLETEXT)
        pane = Node(attrs={"id": "main"}, children=[header, older, latest, composer])
        Node(Role.DOCUMENT, children=[pane])
        message = browser.latest_whatsapp_message(composer)
        self.assertEqual(message.text, "You: Already sent 03:26")
        self.assertFalse(message.incoming)
        self.assertEqual(browser.snapshot(composer)[1][-1].text, "")

    def test_saved_desktop_pane_reads_new_media_while_browser_has_focus(self):
        composer, _ = self.make_chat()
        anchor = browser.desktop_anchor(composer)
        active, first, _ = browser.desktop_sample(anchor)
        tracker = Tracker()
        tracker.update(active, first, 0)
        chrome = Node(Role.EDITABLETEXT, app="chrome")
        self.assertIsNone(browser.desktop_anchor(chrome))
        row = Node(Role.LISTITEM, "Ama Sticker 03:25",
                   {"class": "focusable-list-item message-in"})
        pane = anchor[2]
        older = pane.lastChild.previous
        row.previous = older
        row.next = pane.lastChild
        row.parent = pane
        older.next = row
        pane.lastChild.previous = row
        # Use the same row type as the existing thread before falling back
        # to the browser's nested web markers.
        older.IA2Attributes["class"] += " focusable-list-item"
        older.name = "You: Prior 03:24"
        active_after, rows, _ = browser.desktop_sample(anchor)
        self.assertEqual(active_after, active)
        self.assertEqual((rows[-1].media_kind, rows[-1].sender), ("sticker", "Ama"))
        tracker.update(active_after, rows, 1, media_announcement=lambda note: note.media_kind)
        self.assertEqual(list(tracker.pending), ["sticker"])

    def test_media_selects_only_identifiable_artwork(self):
        artwork = Node(Role.GRAPHIC, "A dog wearing sunglasses")
        artwork.location = SimpleNamespace(width=100, height=100)
        row = Node(Role.LISTITEM, "Ama Sticker 03:25",
                   {"class": "focusable-list-item"}, children=[artwork])
        target = media.target_in(row, browser.ScanBudget())
        self.assertEqual((target.kind, target.description),
                         ("sticker", "A dog wearing sunglasses"))
        row.name = "View once photo"
        self.assertIsNone(media.target_in(row, browser.ScanBudget()))

    def test_png_encoder_preserves_pixel_color(self):
        import struct
        import zlib

        png = vision.png_from_bgra(bytes((10, 20, 30, 0)), 1, 1)
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        size = struct.unpack(">I", png[33:37])[0]
        self.assertEqual(zlib.decompress(png[41:41 + size]), bytes((0, 30, 20, 10)))
        with self.assertRaises(ValueError):
            vision.png_from_bgra(b"", 1, 1)

    def test_foreground_sample_uses_the_pane_discovered_from_focus(self):
        composer, _ = self.make_chat()
        anchor = browser.desktop_anchor(composer)
        expected = browser.desktop_sample(anchor)
        self.assertTrue(expected[1])
        lookup = unittest.mock.Mock(side_effect=AssertionError("foreground pane was already located"))
        mocked_ia2 = SimpleNamespace(getNVDAObjectFromEvent=lookup)
        with patch.dict(sys.modules, {"NVDAObjects.IAccessible": mocked_ia2}):
            self.assertEqual(browser.desktop_sample(anchor), expected)
        lookup.assert_not_called()

    def test_background_reacquires_live_pane_instead_of_cached_pane(self):
        composer, _ = self.make_chat()
        anchor = browser.desktop_anchor(composer)
        expected, _, _ = browser.desktop_sample(anchor)
        replacement_composer, _ = self.make_chat()
        replacement = replacement_composer.parent.parent
        replacement.IAccessibleObject.uniqueID = anchor[2].IAccessibleObject.uniqueID
        status = Node(name="")
        status.description = "Ama, typing…"
        header = replacement.firstChild
        header.firstChild = header.lastChild = status
        status.parent = header
        mocked_ia2 = SimpleNamespace(getNVDAObjectFromEvent=lambda *locator: replacement)
        with patch.dict(sys.modules, {"NVDAObjects.IAccessible": mocked_ia2}):
            active, _, activity = browser.desktop_sample(anchor, background=True)
        self.assertEqual(active, expected)
        self.assertEqual(activity, ("typing", "Ama"))

    def test_live_activity_uses_status_text_even_if_control_has_a_name(self):
        status = Node(name="Contact status", attrs={"live": "polite"})
        status.IAccessibleTextObject = SimpleNamespace(
            nCharacters=14, text=lambda start, end: "Ama is typing…",
        )
        header = Node(name="Test chat", attrs={"tag": "header"}, children=[status])
        composer = Node(Role.EDITABLETEXT)
        message = Node(Role.LISTITEM, "Ama is typing…")
        main = Node(attrs={"id": "main"}, children=[header, message, composer])
        Node(Role.DOCUMENT, children=[main])
        anchor = browser.desktop_anchor(composer)
        self.assertEqual(browser.desktop_activity_event(status, anchor), ("typing", "Ama"))
        self.assertEqual(browser.desktop_sample(anchor)[2], ("typing", "Ama"))
        self.assertIsNone(browser.desktop_activity_event(message, anchor))

    def test_browser_url_boundary_still_applies(self):
        composer, document = self.make_chat(desktop=False, url="https://example.org/")
        self.assertIsNone(browser.snapshot(composer))
        document.value = "https://web.whatsapp.com/"
        self.assertEqual(browser.snapshot(composer)[0][0], "web.whatsapp.com")

    def test_desktop_watches_conversation_even_with_non_editor_focus(self):
        composer, _ = self.make_chat()
        composer.role = Role.BUTTON
        self.assertEqual(browser.snapshot(composer)[0][0], "whatsapp.desktop")


if __name__ == "__main__":
    unittest.main()
