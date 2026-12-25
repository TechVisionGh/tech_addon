"""Behaviour added in 1.0.9: outgoing announcements, late text, rebuilt rows and the received inbox."""
import importlib.util
from pathlib import Path
import sys
import unittest

path = Path(__file__).resolve().parents[1] / "addon/globalPlugins/chatMediaAccess/tracker.py"
spec = importlib.util.spec_from_file_location("chat_tracker_v109", path)
tracker = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = tracker
spec.loader.exec_module(tracker)
Message, Tracker = tracker.Message, tracker.Tracker
CHAT = "Ama"


class NewBehaviourTests(unittest.TestCase):
    def setUp(self):
        self.t = Tracker()
        self.base = Message("base", "Hello", True)
        self.t.update("chat", [self.base], 0, continuity=CHAT)

    def test_outgoing_is_announced_once(self):
        out = Message("out", "On my way")
        for n in (1, 2):
            self.t.update("chat", [self.base, out], n, continuity=CHAT, outgoing_announcement=lambda m: f"Sent: {m.text}")
        self.assertEqual(list(self.t.pending), ["Sent: On my way"])

    def test_row_whose_text_arrives_late_is_announced_when_it_does(self):
        self.t.update("chat", [self.base, Message("late", "", True)], 1, continuity=CHAT)
        self.assertFalse(self.t.pending)
        self.t.update("chat", [self.base, Message("late", "Now with text", True)], 2, continuity=CHAT)
        self.assertEqual(list(self.t.pending), ["Now with text"])

    def test_rebuilt_rows_anchor_by_text_in_the_same_chat(self):
        self.t.update("chat", [Message("rebuilt-1", "Hello", True), Message("rebuilt-2", "Brand new", True)], 1, continuity=CHAT)
        self.assertEqual(list(self.t.pending), ["Brand new"])

    def test_received_inbox_gets_incoming_messages(self):
        new = Message("new", "Are you there?", True)
        self.t.update("chat", [self.base, new], 1, continuity=CHAT)
        self.assertEqual(self.t.take_received(), [("new", "Are you there?")])
        self.assertEqual(self.t.take_received(), [])

    def test_switching_chats_by_title_resets_quietly(self):
        self.t.update("chat", [Message("other", "Different chat", True)], 1, continuity="Kofi")
        self.assertFalse(self.t.pending)

    def test_single_new_incoming_row_after_full_replacement(self):
        tail = Message("fresh-row", "Just arrived", True)
        self.t.update("chat", [tail], 1, continuity=CHAT, recent_incoming=lambda m: True)
        self.assertEqual(list(self.t.pending), ["Just arrived"])


if __name__ == "__main__":
    unittest.main()
