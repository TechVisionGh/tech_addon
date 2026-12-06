"""NVDA+F6 and media lookups when focus is not inside the conversation."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_browser import Node, Role, browser, media  # noqa: E402


def window(*, desktop=True, explicit_main=True, open_chat=True):
    app = "whatsapp.root" if desktop else "chrome"
    marker = {"class": "focusable-list-item"} if desktop else None
    chat_item = Node(Role.LISTITEM, "Family group, Kofi: See you soon, 03:20", app=app)
    side = Node(attrs={"id": "side"} if not desktop else {}, app=app, children=[
        Node(attrs={"tag": "header"}, app=app, children=[Node(Role.STATICTEXT, "Chats", app=app)]),
        Node(app=app, children=[chat_item]),
    ])
    children = [side]
    if open_chat:
        header = Node(attrs={"tag": "header"}, app=app,
                      children=[Node(Role.STATICTEXT, "Ama", app=app)])
        if desktop:
            rows = [Node(Role.LISTITEM, "Ama Hello there 03:24", dict(marker), app=app),
                    Node(Role.LISTITEM, "Ama Are you coming? 03:25", dict(marker), app=app)]
        else:
            rows = [Node(attrs={"class": "message-in"}, app=app,
                         children=[Node(Role.STATICTEXT, "Are you coming? 03:25", app=app)])]
        footer = Node(attrs={"tag": "footer"}, app=app,
                      children=[Node(Role.EDITABLETEXT, app=app)])
        main = Node(attrs={"id": "main"} if explicit_main else {}, app=app,
                    children=[header, *rows, footer])
        children.append(main)
    url = "" if desktop else "https://web.whatsapp.com/"
    Node(Role.DOCUMENT, value=url, app=app, children=[Node(app=app, children=children)])
    return chat_item


class LatestMessageTests(unittest.TestCase):
    def test_desktop_chat_list_focus_reads_open_chat(self):
        for explicit_main in (True, False):
            focus = window(explicit_main=explicit_main)
            status, message = browser.latest_message(focus)
            self.assertEqual(status, "ok", explicit_main)
            self.assertEqual(message.text, "Ama Are you coming? 03:25")

    def test_web_chat_list_focus_reads_open_chat(self):
        focus = window(desktop=False)
        status, message = browser.latest_message(focus)
        self.assertEqual((status, message.text), ("ok", "Are you coming? 03:25"))

    def test_no_open_chat_is_reported(self):
        self.assertEqual(browser.latest_message(window(open_chat=False))[0], "no_chat")

    def test_other_app_uses_last_seen_desktop_chat(self):
        focus = window()
        active = browser.find_conversation(focus)
        composer = active[2].lastChild.firstChild
        anchor = browser.desktop_anchor(composer)
        word = Node(Role.EDITABLETEXT, app="winword")
        self.assertEqual(browser.latest_message(word)[0], "no_whatsapp")
        live = SimpleNamespace(getNVDAObjectFromEvent=lambda *locator: anchor[2])
        with patch.dict(sys.modules, {"NVDAObjects.IAccessible": live}):
            status, message = browser.latest_message(word, anchor)
        self.assertEqual((status, message.text), ("ok", "Ama Are you coming? 03:25"))

    def test_other_websites_are_ignored(self):
        page = Node(Role.EDITABLETEXT, app="chrome")
        Node(Role.DOCUMENT, value="https://example.org/", app="chrome",
             children=[Node(attrs={"id": "main"}, app="chrome", children=[page])])
        self.assertEqual(browser.latest_message(page)[0], "no_whatsapp")

    def test_search_anchor_for_automatic_checks(self):
        focus = window()
        self.assertIsNone(browser.desktop_anchor(focus))
        anchor = browser.desktop_anchor(focus, search=True)
        sample = browser.desktop_sample(anchor)
        self.assertEqual(sample[1][-1].text, "Ama Are you coming? 03:25")


class WebMediaTests(unittest.TestCase):
    def test_focused_web_media_works_without_composer_focus(self):
        art = Node(Role.GRAPHIC, "Photo", app="chrome")
        art.location = SimpleNamespace(width=200, height=200)
        row = Node(attrs={"class": "message-in"}, app="chrome", children=[art])
        main = Node(attrs={"id": "main"}, app="chrome", children=[
            Node(attrs={"tag": "header"}, app="chrome"), row])
        Node(Role.DOCUMENT, value="https://web.whatsapp.com/", app="chrome", children=[main])
        target = media.selection(art)
        self.assertEqual(target.kind, "image")
        # The same markup on another site is never captured.
        main.parent.value = "https://example.org/"
        self.assertIsNone(media.selection(art))


if __name__ == "__main__":
    unittest.main()
