import importlib.util
from pathlib import Path
import sys
import unittest

path = Path(__file__).resolve().parents[1] / "addon/globalPlugins/chatMediaAccess/tracker.py"
spec = importlib.util.spec_from_file_location("chat_tracker", path)
tracker = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = tracker
spec.loader.exec_module(tracker)
Message, Tracker = tracker.Message, tracker.Tracker


class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.tracker = Tracker()
        self.anchor = Message("existing", "Old message", True)
        self.tracker.update("chat", [self.anchor], 0)

    def test_append_and_duplicate_events(self):
        incoming = [Message("one", "Hello", True), Message("two", "Hello", True)]
        for _ in range(2):
            self.tracker.update("chat", [self.anchor, *incoming], 1)
        self.assertEqual(list(self.tracker.pending), ["Hello", "Hello"])

    def test_edit_outgoing_and_backfill_are_quiet(self):
        edited = Message("existing", "Edited old text", True)
        self.tracker.update("chat", [Message("older", "Earlier", True), edited,
                                     Message("out", "My message")], 1)
        self.assertFalse(self.tracker.pending)

    def test_returning_to_recent_rows_does_not_reannounce_them(self):
        new = Message("new", "New message", True)
        self.tracker.update("chat", [self.anchor, new], 1)
        self.tracker.pending.clear()
        old = Message("old", "Older message", True)
        self.tracker.update("chat", [old], 2)
        self.tracker.update("chat", [old, self.anchor, new], 3)
        self.assertFalse(self.tracker.pending)
        self.tracker.update("chat", [self.anchor, new, Message("next", "Next message", True)], 4)
        self.assertEqual(list(self.tracker.pending), ["Next message"])

    def test_scroll_with_partial_overlap_keeps_the_tail_anchor(self):
        tail = Message("tail", "Tail", True)
        self.tracker.update("chat", [self.anchor, tail], 1)
        self.tracker.pending.clear()
        self.tracker.update("chat", [self.anchor, Message("backfill", "Backfill", True)], 2)
        self.tracker.update("chat", [tail, Message("fresh", "Fresh", True)], 3)
        self.assertEqual(list(self.tracker.pending), ["Fresh"])

    def test_duplicate_accessibility_rows_are_spoken_once_per_key(self):
        row = Message("duplicate", "Just once", True)
        self.tracker.update("chat", [self.anchor, row, row], 1)
        self.assertEqual(list(self.tracker.pending), ["Just once"])

    def test_chat_change_clears_pending_and_history(self):
        self.tracker.update("chat", [self.anchor, Message("new", "Private", True)], 1)
        self.tracker.update("another", [Message("other", "History", True)], 2)
        self.assertFalse(self.tracker.pending)
        self.assertFalse(self.tracker.history)

    def test_reload_baselines_unrelated_keys(self):
        self.tracker.update("chat", [Message("changed", "Old again", True)], 1)
        self.assertFalse(self.tracker.pending)

    def test_chatgpt_completion_once(self):
        for now, value, generating in [
            (1, "Partial", True), (3, "Finished answer.", False),
            (6, "Finished answer.", False), (9, "Finished answer.", False),
        ]:
            self.tracker.update("chat", [self.anchor, Message("reply", value, True)],
                                now, assistant=True, generating=generating)
        self.assertEqual(list(self.tracker.pending), ["Finished answer."])

    def test_streaming_speaks_only_new_suffix(self):
        for now, value, generating in [
            (1, "First. Sec", True), (2, "First. Second.", False),
            (5, "First. Second.", False),
        ]:
            self.tracker.update("chat", [self.anchor, Message("reply", value, True)],
                                now, assistant=True, generating=generating, streaming=True)
        self.assertEqual(list(self.tracker.pending), ["First.", "Second."])

    def test_summary_keeps_history(self):
        rows = [Message(str(i), f"Message {i}", True) for i in range(5)]
        self.tracker.update("chat", [self.anchor, *rows], 1)
        self.assertEqual(self.tracker.speech(summarize=True, summary=str), "5")
        self.assertEqual(len(self.tracker.history), 5)
        self.assertFalse(self.tracker.pending)


if __name__ == "__main__":
    unittest.main()
