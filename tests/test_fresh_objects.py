"""NVDA hands back a new object on every navigation. Code must not rely on 'is'."""

import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_browser import Node, Role, browser  # noqa: E402
from test_grid import labelled_row  # noqa: E402


class Fresh:
    """A new wrapper for each read, equal only by accessible identity, like NVDA."""

    def __init__(self, node):
        self._node = node

    def __getattr__(self, name):
        value = getattr(self._node, name)
        if name in {"parent", "next", "previous", "firstChild", "lastChild"}:
            return Fresh(value) if value is not None else None
        return value

    def __eq__(self, other):
        return isinstance(other, Fresh) and other._node is self._node

    __hash__ = object.__hash__


def fourth_report_layout(chats=150, open_chat=True):
    item = Node(Role.LISTITEM)
    focused_row = Node(Role.TABLEROW, "1 unread message Family group 06:40",
                       children=[Node(Role.TABLECELL, children=[item])])
    rows = [Node(Role.TABLEROW, f"Chat {i} 06:{i % 60:02d}",
                 children=[Node(Role.TABLECELL, children=[Node(Role.LISTITEM)])]) for i in range(chats)]
    table = Node(Role.TABLE, "Chat list", children=[*rows, focused_row])
    pane_side = Node(attrs={"id": "pane-side"}, children=[Node(children=[Node(children=[table])])])
    side = Node(attrs={"id": "side"}, children=[
        Node(Role.LANDMARK, attrs={"tag": "header"}), Node(Role.GROUPING if hasattr(Role, "GROUPING") else Role.SECTION),
        pane_side])
    left = Node(children=[Node(Role.LANDMARK, attrs={"tag": "header"}), side])
    pane = Node(children=[
        Node(), Node(Role.LANDMARK, attrs={"tag": "header"}, children=[
            Node(Role.BUTTON, "Group info Family group")]),
        Node(children=[Node(Role.TABLE, children=[labelled_row("Kofi Good morning all 06:40")])]),
        Node(Role.LANDMARK, attrs={"tag": "footer"}, children=[Node(Role.EDITABLETEXT)])])
    parts = [Node(attrs={"id": "app-panel-x"}), left] + ([Node(children=[pane])] if open_chat else [])
    two = Node(attrs={"class": "two"}, children=parts)
    Node(Role.DOCUMENT, children=[Node(attrs={"id": "app"}, children=[
        Node(attrs={"class": "app-wrapper-web os-win"}, children=[two])])])
    return Fresh(item)


class FreshObjectTests(unittest.TestCase):
    def test_finds_open_chat_from_chat_list_with_fresh_objects(self):
        focus = fourth_report_layout()
        # Roughly what a real computer can read inside the time limit.
        active = browser.find_conversation(focus, browser.ScanBudget(10, 300))
        self.assertIsNotNone(active)
        status, message = browser.latest_message(focus)
        self.assertEqual((status, message.text), ("ok", "Kofi Good morning all 06:40"))

    def test_same_node_uses_identity(self):
        focus = fourth_report_layout(chats=2)
        self.assertTrue(browser.same_node(focus.parent.firstChild, focus))
        self.assertFalse(focus.parent.firstChild is focus)

    def test_report_does_not_list_an_item_beside_itself(self):
        focus = fourth_report_layout(chats=2, open_chat=False)
        self.assertEqual(browser.latest_message(focus)[0], "preview")
        report = browser.structure_report(focus)
        lines = report.splitlines()
        cell_line = next(i for i, line in enumerate(lines) if line.startswith("ancestor 1:"))
        self.assertFalse(lines[cell_line + 1].startswith("  beside: TABLECELL"))


class SlowFresh(Fresh):
    """Fresh objects whose attribute reads cost time, like real COM calls."""

    def __getattr__(self, name):
        if name == "IA2Attributes":
            __import__("time").sleep(0.001)
        value = getattr(self._node, name)
        if name in {"parent", "next", "previous", "firstChild", "lastChild"}:
            return SlowFresh(value) if value is not None else None
        return value


def fifth_report_layout():
    item = Node(Role.LISTITEM)
    row = Node(Role.TABLEROW, "Pinned chat", children=[Node(Role.TABLECELL, children=[item])])
    others = [Node(Role.TABLEROW, f"Chat {i}", children=[Node(Role.TABLECELL, children=[
        Node(Role.LISTITEM, children=[Node() for _ in range(5)])])]) for i in range(60)]
    table = Node(Role.TABLE, "Chat list", children=[row, *others])
    pane_side = Node(attrs={"id": "pane-side"}, children=[Node(children=[Node(children=[table])])])
    side = Node(attrs={"id": "side"}, children=[Node(attrs={"tag": "header"}), pane_side,
                                                Node(Role.BUTTON, "Resize chat list panel")])
    left = Node(children=[Node(attrs={"tag": "header"}), side])
    busy = [Node(children=[Node(children=[Node() for _ in range(10)]) for _ in range(3)]) for _ in range(5)]
    pane = Node(attrs={"id": "main"}, children=[
        Node(), Node(attrs={"tag": "header"}, children=[Node(Role.BUTTON, "Group info Family group")]),
        Node(children=[Node(Role.TABLE, children=[labelled_row("Kofi Good morning all 06:40")])]),
        Node(attrs={"tag": "footer"}, children=[Node(Role.EDITABLETEXT)])])
    two = Node(attrs={"class": "two"}, children=[
        Node(attrs={"tag": "header"}), left, *busy, Node(attrs={"id": "app-panel-x"}), Node(children=[pane])])
    Node(Role.DOCUMENT, children=[Node(children=[Node(attrs={"id": "app"}, children=[
        Node(attrs={"class": "app-wrapper-web os-win"}, children=[two])])])])
    return SlowFresh(item)


class SlowComputerTests(unittest.TestCase):
    def test_automatic_search_finds_chat_within_its_limit(self):
        focus = fifth_report_layout()
        self.assertIsNotNone(browser.find_conversation(focus))  # default 0.25 s limit

    def test_newest_message_from_chat_list(self):
        status, message = browser.latest_message(fifth_report_layout())
        self.assertEqual((status, message.text), ("ok", "Kofi Good morning all 06:40"))

    def test_last_chat_is_used_from_chat_list(self):
        focus = fifth_report_layout()
        active = browser.find_conversation(focus)
        pane = active[2]
        anchor = browser.anchor_for(active)
        live = __import__("types").SimpleNamespace(getNVDAObjectFromEvent=lambda *locator: pane)
        with unittest.mock.patch.object(browser, "find_conversation", side_effect=AssertionError), \
                unittest.mock.patch.dict(sys.modules, {"NVDAObjects.IAccessible": live}):
            status, message = browser.latest_message(focus, anchor)
        self.assertEqual(message.text, "Kofi Good morning all 06:40")

    def test_manual_read_remembers_pane_without_an_automatic_sample(self):
        focus = fifth_report_layout()
        saved = []
        status, message = browser.latest_message(focus, remember=saved.append)
        self.assertEqual((status, message.text), ("ok", "Kofi Good morning all 06:40"))
        self.assertEqual(len(saved), 1)
        _, root = browser.whatsapp_root(focus)
        self.assertEqual(saved[0][1], (root.windowHandle, browser.identity(root)))

    def test_nested_pane_without_main_marker_is_found(self):
        pane = Node(children=[
            Node(Role.LANDMARK, attrs={"tag": "header"}),
            Node(Role.LANDMARK, attrs={"tag": "footer"}),
        ])
        root = pane
        for _ in range(5):
            root = Node(children=[root])
        found = browser.search_pane(Fresh(root), browser.ScanBudget(0.09, 40))
        self.assertTrue(browser.same_node(found, Fresh(pane)))
