"""WhatsApp Desktop builds that show messages as grid rows (from a user report)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_browser import Node, Role, Tracker, browser, formatting  # noqa: E402


def bubble(*texts, status=None):
    leaves = [Node(Role.STATICTEXT, text) for text in texts]
    if status:
        leaves.append(Node(Role.GRAPHIC, status))
    # Grid row > div > div > text, with hover buttons that must be ignored.
    return Node(Role.TABLEROW, children=[Node(children=[
        Node(children=leaves), Node(Role.BUTTON, "React")])])


def grid_chat():
    header = Node(attrs={"tag": "header"}, children=[
        Node(children=[Node(children=[Node()])]),
        Node(Role.BUTTON, "Profile info for Ama"),
        Node(children=[Node(Role.STATICTEXT, "Ama Mensah")]),
    ])
    rows = Node(children=[
        Node(children=[Node(Role.STATICTEXT, "Messages are end to end encrypted. 12/3/2025.")]),
        Node(children=[Node(children=[Node(Role.STATICTEXT, "Yesterday")])]),
        Node(children=[bubble("Hello there", "03:24")]),
        Node(children=[bubble("On my way", "03:25", status="Read")]),
    ])
    composer = Node(Role.EDITABLETEXT)
    footer = Node(attrs={"tag": "footer"}, children=[composer])
    pane = Node(children=[Node(), header, Node(children=[rows]), footer])
    side = Node(children=[Node(attrs={"tag": "header"}), Node(Role.LISTITEM, "Ama Mensah, 03:25")])
    Node(Role.DOCUMENT, children=[Node(children=[side, pane])])
    return composer, rows, side.lastChild


def append(rows, row):
    wrapper = Node(children=[row])
    last = rows.lastChild
    wrapper.parent, wrapper.previous, last.next, rows.lastChild = rows, last, wrapper, wrapper


class GridTests(unittest.TestCase):
    def test_reads_grid_rows_with_direction(self):
        composer, _rows, _item = grid_chat()
        _, rows, _ = browser.snapshot(composer)
        self.assertEqual([(r.text, r.incoming) for r in rows],
                         [("Hello there 03:24", True), ("", False)])

    def test_newest_message_from_chat_list(self):
        _composer, _rows, chat_item = grid_chat()
        status, message = browser.latest_message(chat_item)
        self.assertEqual((status, message.text, message.incoming), ("ok", "On my way 03:25", False))

    def test_new_incoming_announced_and_own_messages_quiet(self):
        composer, rows, _item = grid_chat()
        tracker = Tracker()
        sample = browser.snapshot(composer)
        tracker.update(sample[0], sample[1], 0)
        append(rows, bubble("Sent from me", "03:26", status="Delivered"))
        sample = browser.snapshot(composer)
        tracker.update(sample[0], sample[1], 1, text_announcement=formatting.text_announcement)
        self.assertFalse(tracker.pending)
        append(rows, bubble("~ Kofi", "Are we still meeting?", "03:27"))
        append(rows, Node(Role.TABLEROW, children=[Node(Role.STATICTEXT, "Kofi added Esi")]))
        sample = browser.snapshot(composer)
        tracker.update(sample[0], sample[1], 2, text_announcement=formatting.text_announcement)
        self.assertEqual(list(tracker.pending), ["Kofi Are we still meeting?"])

    def test_report_describes_rows_without_content(self):
        composer, _rows, _item = grid_chat()
        report = browser.structure_report(composer)
        self.assertIn("row layouts found: grid=", report)
        self.assertIn("incoming=False", report)
        self.assertIn("newest message status: ok", report)
        for secret in ("Ama", "Hello", "On my way", "Mensah"):
            self.assertNotIn(secret, report)


if __name__ == "__main__":
    unittest.main()
