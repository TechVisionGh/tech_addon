"""Group chats, spoken text, history and local vision checks."""

import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from test_browser import (  # noqa: E402
    Message, Node, Role, Tracker, browser, formatting, media, vision,
)


def group_chat(subtitle="click here for group info"):
    """A group header whose name is not plain text and whose subtitle changes."""
    status = Node(Role.STATICTEXT, subtitle)
    name = Node(name="Family group", attrs={"tag": "span"})
    header = Node(attrs={"tag": "header"}, children=[Node(Role.GRAPHIC, ""), name, status])
    marker = {"class": "focusable-list-item"}
    old = Node(Role.LISTITEM, "~ Kofi Good morning all 03:24", marker)
    thread = Node(children=[old])
    composer = Node(Role.EDITABLETEXT)
    footer = Node(attrs={"tag": "footer"}, children=[composer])
    main = Node(attrs={"id": "main"}, children=[header, thread, footer])
    Node(Role.DOCUMENT, children=[main])
    return composer, status, thread, old, marker


def add_row(thread, row):
    last = thread.lastChild
    row.parent = thread
    row.previous = last
    last.next = row
    thread.lastChild = row


class GroupTests(unittest.TestCase):
    def test_changing_group_subtitle_keeps_tracking_and_announces(self):
        composer, status, thread, old, marker = group_chat()
        tracker = Tracker()
        sample = browser.snapshot(composer)
        tracker.update(sample[0], sample[1], 0, text_announcement=formatting.text_announcement)
        # Participants appear, then someone types and sends a message.
        status.name = "Ama, Kofi, Yaw, You"
        sample = browser.snapshot(composer)
        tracker.update(sample[0], sample[1], 1, text_announcement=formatting.text_announcement)
        status.name = "Yaw is typing…"
        add_row(thread, Node(Role.LISTITEM, "Yaw Who is coming tonight? 03:25", marker))
        sample = browser.snapshot(composer)
        self.assertEqual(sample[2], ("typing", "Yaw"))
        tracker.update(sample[0], sample[1], 2, text_announcement=formatting.text_announcement)
        self.assertEqual(list(tracker.pending), ["Yaw Who is coming tonight?"])

    def test_identity_ignores_title_and_title_is_still_reported(self):
        composer, status, *_ = group_chat("Ama, Kofi, You")
        first = browser.snapshot(composer)
        status.name = "Kofi and Ama are typing…"
        second = browser.snapshot(composer)
        self.assertEqual(first[0], second[0])
        self.assertEqual(second[2], ("typing", "Kofi and Ama"))
        self.assertTrue(first.title)

    def test_group_activity_phrases(self):
        cases = {
            "Ama and Kofi are typing…": ("typing", "Ama and Kofi"),
            "3 people are typing...": ("typing", "3 people"),
            "~ Kofi is recording audio…": ("recording", "Kofi"),
            "+233 24 123 4567 ~ Esi is typing…": ("typing", "Esi"),
            "typing…": ("typing", ""),
        }
        for text, expected in cases.items():
            self.assertEqual(browser.activity_from_text(text), expected, text)
        self.assertIsNone(browser.activity_from_text("Ama, Kofi, Yaw, You"))

    def test_group_media_sender_is_cleaned(self):
        self.assertEqual(browser.exposed_media("~ Kofi Photo 14:21", [], []), ("image", "Kofi"))

    def test_web_group_rows_use_message_direction(self):
        composer = Node(Role.EDITABLETEXT, app="chrome")
        header = Node(attrs={"tag": "header"}, children=[Node(Role.STATICTEXT, "Family group")])
        incoming = Node(attrs={"class": "message-in", "data-id": "false_1203@g.us_AB_233@c.us"},
                        children=[Node(Role.STATICTEXT, "Kofi"), Node(Role.STATICTEXT, "Hello 03:25")],
                        app="chrome")
        mine = Node(attrs={"class": "message-out", "data-id": "true_1203@g.us_CD"},
                    children=[Node(Role.STATICTEXT, "Hi 03:26")], app="chrome")
        footer = Node(attrs={"tag": "footer"}, children=[composer], app="chrome")
        main = Node(attrs={"id": "main"}, children=[header, incoming, mine, footer], app="chrome")
        Node(Role.DOCUMENT, value="https://web.whatsapp.com/", children=[main], app="chrome")
        _, rows, _ = browser.snapshot(composer)
        self.assertEqual([(r.text, r.incoming) for r in rows], [("Kofi Hello 03:25", True), ("", False)])


class FormattingTests(unittest.TestCase):
    def test_senders_and_times(self):
        self.assertEqual(formatting.clean_sender("~ Kofi"), "Kofi")
        self.assertEqual(formatting.clean_sender("+233 24 123 4567 ~ Kofi"), "Kofi")
        self.assertEqual(formatting.without_time("Kofi Hello 03:25"), "Kofi Hello")
        self.assertEqual(formatting.without_time("Meet at 10:30, 03:25"), "Meet at 10:30")
        self.assertEqual(formatting.without_time("Bye 3:25 PM"), "Bye")
        self.assertEqual(formatting.without_time("10:30"), "10:30")
        self.assertEqual(formatting.text_announcement("~ Kofi Good morning 03:24"), "Kofi Good morning")
        self.assertEqual(formatting.text_announcement("Price is 5~6 cedis"), "Price is 5~6 cedis")

    def test_plurals_and_activity(self):
        self.assertEqual(formatting.duration(1), "1 second")
        self.assertEqual(formatting.duration(62), "1 minute, 2 seconds")
        self.assertEqual(formatting.duration(120), "2 minutes")
        self.assertEqual(formatting.new_messages(1), "1 new message")
        self.assertEqual(formatting.activity_announcement(("typing", "Ama and Kofi")),
                         "Ama and Kofi are typing.")
        self.assertEqual(formatting.activity_announcement(("recording", "~ Esi")),
                         "Esi is recording audio.")
        self.assertEqual(formatting.activity_announcement(("typing", "")), "Someone is typing.")

    def test_voice_and_media(self):
        voice = Message("v", incoming=True, voice_note=True, sender="~ Kofi", duration_seconds=75)
        self.assertEqual(formatting.media_announcement(voice),
                         "Incoming voice message from Kofi. 1 minute, 15 seconds.")
        sticker = Message("s", incoming=True, sender="Ama", media_kind="sticker")
        self.assertEqual(formatting.media_announcement(sticker), "Sticker from Ama.")
        self.assertEqual(formatting.history_entry("Family group", "Hello"), "Family group: Hello")


class TrackerTests(unittest.TestCase):
    def test_jump_to_other_chat_in_same_pane_drops_waiting_speech(self):
        tracker = Tracker()
        tracker.update("pane", [Message("a", "Old", True)], 0)
        tracker.update("pane", [Message("a", "Old", True), Message("b", "Waiting", True)], 1)
        self.assertEqual(tracker.take_recorded(), ["Waiting"])
        tracker.update("pane", [Message("x", "Other chat", True)], 2)
        self.assertFalse(tracker.pending)
        self.assertEqual(tracker.take_recorded(), [])

    def test_text_announcement_hook(self):
        tracker = Tracker()
        tracker.update("pane", [Message("a", "Old", True)], 0)
        tracker.update("pane", [Message("a", "Old", True), Message("b", "Hi 03:25", True)], 1,
                       text_announcement=formatting.text_announcement)
        self.assertEqual(list(tracker.pending), ["Hi"])


class BudgetAndReportTests(unittest.TestCase):
    def test_part_cannot_exceed_parent(self):
        parent = browser.ScanBudget(1, 3)
        part = parent.part(100, 1)
        nodes = [Node() for _ in range(10)]
        chain = Node(children=nodes)
        self.assertEqual(len(list(part.walk(chain))), 3)
        self.assertFalse(parent.available())

    def test_structure_report_hides_message_text(self):
        composer, status, *_ = group_chat("Yaw is typing…")
        report = browser.structure_report(composer)
        self.assertIn("typing", report)
        for secret in ("Kofi", "Good morning", "Family", "Yaw"):
            self.assertNotIn(secret, report)
        self.assertIn("99:99", report)


class VisionTests(unittest.TestCase):
    def test_model_names(self):
        self.assertEqual(vision.valid_model("llava:13b"), "llava:13b")
        self.assertEqual(vision.valid_model("bad model; rm"), vision.DEFAULT_MODEL)
        self.assertTrue(vision.installed("llava", ["llava:latest"]))
        self.assertFalse(vision.installed("gemma3:4b", ["gemma3:12b"]))

    def test_check_reports_reason(self):
        tags = json.dumps({"models": [{"name": "gemma3:12b"}]}).encode()
        with patch.object(vision, "_request", return_value=(200, tags)):
            with self.assertRaises(vision.VisionUnavailable) as caught:
                vision.check("gemma3:4b")
        self.assertEqual(caught.exception.reason, "model_missing")
        with patch.object(vision, "_request", side_effect=ConnectionRefusedError()):
            with self.assertRaises(vision.VisionUnavailable) as caught:
                vision.check("gemma3:4b")
        self.assertEqual(caught.exception.reason, "not_running")

    def test_latest_media_search_is_bounded(self):
        art = Node(Role.GRAPHIC, "A cat")
        art.location = SimpleNamespace(width=100, height=100)
        row = Node(Role.LISTITEM, "Ama Sticker 03:25", {"class": "focusable-list-item"}, children=[art])
        header = Node(attrs={"tag": "header"}, children=[Node(Role.STATICTEXT, "Chat")])
        composer = Node(Role.EDITABLETEXT)
        main = Node(attrs={"id": "main"}, children=[header, row, composer])
        Node(Role.DOCUMENT, children=[main])
        target = media.selection(composer, latest=True)
        self.assertEqual((target.kind, target.description), ("sticker", "A cat"))


if __name__ == "__main__":
    unittest.main()
