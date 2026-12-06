"""WhatsApp Desktop builds that show messages as grid rows (from a user report)."""

import sys
import unittest
import unittest.mock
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

    def test_picture_only_grid_rows_are_read_without_text_or_timestamp(self):
        composer, rows, _ = grid_chat()
        for caption in ("Open picture", "Picture-in-picture preview 09:35"):
            picture = Node(Role.TABLEROW, children=[Node(children=[Node(children=[
                Node(attrs={"class": "false false"}, children=[Node(children=[
                    Node(Role.BUTTON, "Ama A."),
                    Node(Role.BUTTON, caption),
                ])]),
            ])])])
            append(rows, picture)
            status, message = browser.latest_message(composer)
            self.assertEqual((status, message.media_kind), ("ok", "image"))
            self.assertEqual(browser.snapshot(composer)[1][-1].media_kind, "image")

    def test_latest_lookup_skips_a_newer_notice_without_hiding_picture(self):
        composer, rows, _ = grid_chat()
        append(rows, Node(Role.TABLEROW, children=[Node(Role.BUTTON, "Open picture")]))
        append(rows, Node(Role.TABLEROW, children=[Node(Role.STATICTEXT, "Ama added Kofi")]))
        status, message = browser.latest_message(composer)
        self.assertEqual((status, message.media_kind), ("ok", "image"))

    def test_unreadable_pane_falls_back_to_the_focused_chat_preview(self):
        composer, rows, item = grid_chat()
        rows.firstChild = rows.lastChild = None
        self.assertEqual(browser.latest_message(composer)[0], "unreadable")
        item.role = Role.TABLECELL
        row = Node(Role.TABLEROW, "Ama Mensah 03:25 Latest preview", children=[item])
        table = Node(Role.TABLE, "Chat list", children=[row])
        _, document = browser.whatsapp_root(composer)
        layout = document.firstChild
        side = layout.firstChild
        side.firstChild = side.lastChild = table
        table.parent = side
        status, message = browser.latest_message(item)
        self.assertEqual((status, message.text), ("preview", "Ama Mensah 03:25 Latest preview"))

    def test_reads_more_than_eight_rows_for_a_matching_unread_chat(self):
        composer, rows, item = grid_chat()
        for number in range(12):
            append(rows, bubble(f"Unread message {number}", "03:27"))
        row = Node(Role.TABLEROW, "View status 12 unread messages Ama Mensah 03:27 Preview",
                   children=[item])
        Node(Role.TABLE, "Chat list", children=[row])
        unread = browser.chat_list_unread(item)
        self.assertEqual(unread, ("Ama Mensah", 12))
        anchor = browser.desktop_anchor(composer)
        sample = browser.desktop_sample(anchor, unread=unread)
        self.assertEqual(sample.unread_count, 12)
        incoming = [row.text for row in sample[1] if row.incoming][-12:]
        self.assertEqual(incoming, [f"Unread message {n} 03:27" for n in range(12)])
        self.assertEqual(browser.desktop_sample(anchor, unread=("Other group", 12)).unread_count, 0)

    def test_unread_grid_text_accepts_real_message_body_without_timestamp(self):
        composer, rows, _ = grid_chat()
        for n in range(4):
            append(rows, Node(Role.TABLEROW, children=[
                Node(attrs={"class": "copyable-text"}, children=[Node(Role.STATICTEXT, f"Message {n}")])
            ]))
        sample = browser.desktop_sample(browser.desktop_anchor(composer), unread=("Ama Mensah", 4))
        self.assertEqual([row.text for row in sample[1] if row.incoming][-4:],
                         [f"Message {n}" for n in range(4)])

    def test_photo_and_sticker_buttons_can_be_selected_from_grid_rows(self):
        from types import SimpleNamespace
        from test_browser import media

        composer, rows, _ = grid_chat()
        for label, kind in (("Open picture", "image"), ("Sticker", "sticker")):
            button = Node(Role.BUTTON, label)
            button.location = SimpleNamespace(width=180, height=140)
            row = Node(Role.TABLEROW, children=[Node(children=[button])])
            append(rows, row)
            for target in (media.selection(button), media.selection(composer, latest=True)):
                self.assertIsNotNone(target)
                self.assertEqual(target.kind, kind)
                self.assertTrue(browser.same_node(target.obj, button))
            self.assertEqual(browser.latest_message(composer)[1].media_kind, kind)

    def test_mixed_text_stickers_gifs_and_emoji_are_announced_automatically(self):
        composer, rows, _ = grid_chat()
        tracker = Tracker()
        sample = browser.snapshot(composer)
        tracker.update(sample[0], sample[1], 0)
        append(rows, labelled_row("Ama hello 03:27"))
        for role, name in ((Role.BUTTON, "Sticker from Ama"), (Role.BUTTON, "Play a GIF"),
                           (Role.STATICTEXT, "😂")):
            append(rows, Node(Role.TABLEROW, children=[Node(role, name)]))
        sample = browser.snapshot(composer)
        tracker.update(sample[0], sample[1], 1, media_announcement=formatting.media_announcement,
                       text_announcement=formatting.text_announcement)
        self.assertEqual(list(tracker.pending), ["Ama hello", "Sticker from Ama.", "GIF.", "😂"])

    def test_unread_retry_skips_rows_it_has_already_decoded(self):
        composer, rows, _ = grid_chat()
        for n in range(4):
            append(rows, bubble(f"Unread {n}", "03:27"))
        anchor = browser.desktop_anchor(composer)
        unread = ("Ama Mensah", 4)
        first = browser.desktop_sample(anchor, unread=unread)
        newest = first[1][-1]
        retry = browser.desktop_sample(anchor, unread=unread, unread_seen={newest.key})
        self.assertNotIn(newest.key, [row.key for row in retry[1]])
        self.assertEqual(retry.unread_order[-1], newest.key)
        self.assertEqual([row.text for row in retry[1] if row.incoming][-3:],
                         [f"Unread {n} 03:27" for n in range(3)])

    def test_document_focus_can_find_chat_and_latest_sticker(self):
        from types import SimpleNamespace
        from test_browser import media

        composer, rows, _ = grid_chat()
        pane = composer.parent.parent
        pane.IA2Attributes["id"] = "main"
        button = Node(Role.BUTTON, "Sticker from Ama")
        button.location = SimpleNamespace(width=180, height=140)
        row = Node(Role.TABLEROW, children=[Node(children=[button])])
        append(rows, row)
        _, document = browser.whatsapp_root(composer)
        self.assertIsNone(browser.context(document))
        active = browser.document_conversation(document, browser.refresh_budget())
        self.assertTrue(browser.same_node(active[2], pane))
        self.assertEqual(media.selection(document, latest=True).kind, "sticker")
        self.assertEqual(media.selection(button).kind, "sticker")
        row.name = "View once sticker"
        self.assertIsNone(media.selection(button))

    def test_image_row_without_graphic_and_sender_only_row_from_report(self):
        from types import SimpleNamespace
        from test_browser import media

        composer, rows, _ = grid_chat()
        tile = Node(attrs={"tag": "div"})
        tile.location = SimpleNamespace(left=60, top=40, right=260, bottom=180, width=200, height=140)
        image = Node(Role.SECTION, "Ama Image Image 03:25",
                     {"class": "focusable-list-item"}, children=[Node(children=[tile])])
        image.location = SimpleNamespace(left=0, top=20, right=800, bottom=200, width=800, height=180)
        append(rows, image)
        sender_only = Node(Role.SECTION, "Ama 03:25", {"class": "focusable-list-item"}, children=[
            Node(children=[Node(Role.BUTTON, "Open chat details for Ama")]),
        ])
        append(rows, sender_only)
        status, message = browser.latest_message(composer)
        self.assertEqual((status, message.media_kind, message.sender), ("ok", "image", "Ama"))
        target = media.selection(image)
        self.assertTrue(browser.same_node(target.obj, tile))
        tile.location = None
        target = media.selection(image)
        self.assertEqual(target.kind, "image")
        self.assertIsNone(target.obj)

    def test_focused_panel_beside_conversation_exposes_its_own_picture(self):
        from types import SimpleNamespace
        from test_browser import media

        button = Node(Role.BUTTON, "Open photo")
        button.location = SimpleNamespace(width=210, height=150)
        focus = Node(Role.SECTION, "Reply React Forward Menu", children=[Node(children=[button])])
        Node(Role.DOCUMENT, children=[Node(children=[focus])])
        self.assertIsNone(browser.context(focus))
        target = media.selection(focus)
        self.assertTrue(browser.same_node(target.obj, button))
        self.assertIn("focused subtree:", browser.structure_report(focus))

    def test_viewer_selects_unnamed_graphic_when_focus_is_on_toolbar(self):
        from types import SimpleNamespace
        from test_browser import media

        close = Node(Role.BUTTON, "Close")
        image = Node(Role.GRAPHIC)
        image.location = SimpleNamespace(width=460, height=350)
        dialog = Node(attrs={"xml-roles": "dialog"}, children=[
            Node(children=[close, Node(Role.BUTTON, "Zoom in")]),
            Node(children=[image]),
        ])
        Node(Role.DOCUMENT, children=[dialog])
        for latest in (False, True):
            target = media.selection(close, latest=latest)
            self.assertTrue(target.preview)
            self.assertTrue(browser.same_node(target.obj, image))
        image.location = None
        target = media.selection(close, latest=True)
        self.assertTrue(target.preview)
        self.assertIsNone(target.obj)

    def test_failed_media_trace_preserves_viewer_context_and_masks_names(self):
        button = Node(Role.BUTTON, "Close")
        viewer = Node(attrs={"xml-roles": "dialog"}, name="Private Name image preview",
                      children=[button, Node(Role.GRAPHIC, "Private Caption")])
        Node(Role.DOCUMENT, children=[viewer])
        trace = browser.media_attempt_report(button, "no media target")
        self.assertIn("media command subtree:", trace)
        self.assertIn("GRAPHIC", trace)
        self.assertNotIn("Private", trace)
        self.assertNotIn("Caption", trace)

    def test_focused_picture_button_keeps_three_layers_inside_selected_media(self):
        from types import SimpleNamespace
        from test_browser import media

        layers = [Node(Role.GRAPHIC, attrs={"tag": "img"}) for _ in range(3)]
        for layer in layers:
            layer.location = SimpleNamespace(left=75, top=55, width=232, height=150)
        button = Node(Role.BUTTON, "Expand picture", children=[
            Node(children=[Node(children=[layer]) for layer in layers]),
        ])
        button.location = SimpleNamespace(left=70, top=50, width=242, height=160)
        row = Node(Role.LISTITEM, "Ama Image Image 03:25",
                   {"class": "focusable-list-item"}, children=[Node(children=[button])])
        Node(Role.DOCUMENT, children=[Node(children=[row])])
        target = media.selection(button)
        self.assertEqual(target.kind, "image")
        self.assertTrue(browser.same_node(target.obj, layers[0]))
        layers[1].location = SimpleNamespace(left=80, top=60, width=220, height=140)
        self.assertTrue(browser.same_node(media.selection(button).obj, button))

    def test_desktop_section_viewer_selects_only_its_visible_graphic(self):
        from types import SimpleNamespace
        from test_browser import media

        image = Node(Role.GRAPHIC, attrs={"tag": "img"})
        image.location = SimpleNamespace(width=432, height=280)
        pane = Node(Role.SECTION, "Today 03:25 message Reply React Forward Menu", children=[
            Node(children=[Node(children=[Node(children=[image])]),
                           Node(Role.TABLECELL, "Caption")]),
        ])
        Node(Role.DOCUMENT, children=[Node(children=[pane])])
        self.assertIsNone(browser.context(pane))
        target = media.selection(pane)
        self.assertTrue(target.preview)
        self.assertTrue(browser.same_node(target.obj, image))
        pane.name = "Today 03:25 message View once Reply React Forward Menu"
        self.assertIsNone(media.selection(pane))

    def test_capture_accepts_an_owned_whatsapp_preview_but_rejects_unrelated_windows(self):
        from types import SimpleNamespace
        from test_browser import media

        roots = {11: 10, 21: 20, 31: 30}
        owners = {10: 10, 20: 10, 30: 30}
        user32 = SimpleNamespace(
            GetForegroundWindow=lambda: 21,
            GetAncestor=lambda handle, flag: (roots if flag == 2 else owners).get(handle),
        )
        self.assertEqual(media.foreground_capture_root(user32, 21), (21, 20))
        self.assertEqual(media.foreground_capture_root(user32, 11), (21, 20))
        with self.assertRaises(media.CaptureError):
            media.foreground_capture_root(user32, 31)

    def test_image_file_and_copied_pixels_bypass_window_capture(self):
        import base64
        import json
        from tempfile import TemporaryDirectory
        from test_browser import vision

        expected = vision.png_from_bgra(bytes((10, 20, 30, 0)), 1, 1)
        self.assertEqual(vision.png_from_rgb(bytes((30, 20, 10)), 1, 1), expected)
        with TemporaryDirectory() as temp:
            path = Path(temp) / "picture.png"
            path.write_bytes(expected)
            self.assertEqual(vision.read_image_file(path), expected)
            path.write_bytes(b"not an image")
            with self.assertRaises(vision.UnsupportedImage):
                vision.read_image_file(path)

        def local_request(method, path, **kwargs):
            if method == "GET":
                return 200, b'{"models":[{"name":"gemma3:4b"}]}'
            request = json.loads(kwargs["body"])
            image = request["messages"][0]["images"][0]
            self.assertEqual(base64.b64decode(image), expected)
            return 200, b'{"message":{"content":"A test image."}}'

        with unittest.mock.patch.object(vision, "_request", side_effect=local_request):
            self.assertEqual(vision.describe_image(expected), "A test image.")

    def test_automatic_direction_for_text_and_voice_in_direct_and_group_chats(self):
        for header in ("Contact info Ama", "Group info Family"):
            with self.subTest(header=header):
                composer, rows, _ = grid_chat()
                composer.parent.parent.firstChild.next.firstChild.next.name = header
                tracker = Tracker()
                initial = browser.snapshot(composer, include_outgoing=True)
                tracker.update(initial[0], initial[1], 0)
                append(rows, bubble("You: Test reply", "03:26", status="Delivered"))
                append(rows, bubble("Ama New reply", "03:27"))
                append(rows, Node(Role.TABLEROW, children=[
                    Node(Role.STATICTEXT, "You: Voice message 0:09 03:28"),
                    Node(Role.BUTTON, "Play voice message 0:09"),
                    Node(Role.GRAPHIC, "Sent"),
                ]))
                append(rows, Node(Role.TABLEROW, children=[
                    Node(Role.STATICTEXT, "Ama Voice message 0:12 03:29"),
                    Node(Role.BUTTON, "Play voice message 0:12"),
                ]))
                sample = browser.snapshot(composer, include_outgoing=True)
                for now in (1, 2):
                    tracker.update(sample[0], sample[1], now,
                                   media_announcement=formatting.media_announcement,
                                   text_announcement=formatting.text_announcement,
                                   outgoing_announcement=formatting.outgoing_announcement)
                self.assertEqual(list(tracker.pending), [
                    "You sent: Test reply", "Ama New reply",
                    "Your voice message. 9 seconds.", "Incoming voice message from Ama. 12 seconds.",
                ])

    def test_background_web_typing_checks_the_saved_direct_or_group_chat(self):
        from types import SimpleNamespace

        for title, live, expected in (
            ("Ama", "Ama is typing a message…", ("typing", "Ama")),
            ("Family", "\u200eAma and Kofi are typing…", ("typing", "Ama and Kofi")),
        ):
            with self.subTest(title=title):
                chat_title = Node(Role.STATICTEXT, title, app="chrome")
                status = Node(Role.STATICTEXT, "online", app="chrome")
                header = Node(attrs={"tag": "header"}, app="chrome",
                              children=[chat_title, status])
                message = Node(Role.SECTION, "Older message", app="chrome")
                pane = Node(app="chrome", attrs={"id": "main"}, children=[header, message])
                document = Node(Role.DOCUMENT, app="chrome", value="https://web.whatsapp.com/",
                                children=[pane])
                saved = browser.web_typing_anchor(message, title)
                self.assertIsNotNone(saved)
                backend = SimpleNamespace(getNVDAObjectFromEvent=lambda *args: pane)
                with unittest.mock.patch.dict(sys.modules, {"NVDAObjects.IAccessible": backend}):
                    status.name = live
                    self.assertEqual(browser.background_web_typing(saved), expected)
                    chat_title.name = "Different chat"
                    self.assertIsNone(browser.background_web_typing(saved))
                    chat_title.name = title
                    document.value = "https://example.org/"
                    self.assertIsNone(browser.background_web_typing(saved))

    def test_latest_received_skips_a_more_recent_sent_message(self):
        composer, _, _ = grid_chat()
        status, message = browser.latest_message(composer, incoming_only=True)
        self.assertEqual((status, message.text, message.incoming), ("ok", "Hello there 03:24", True))

    def test_sent_message_is_announced_when_text_arrives_after_the_row(self):
        tracker = Tracker()
        old = browser.Message("older", "Earlier 03:25", True)
        sent = browser.Message("sent", "", False)
        tracker.update("chat", [old], 0, continuity="group")
        tracker.update("chat", [old, sent], 1, continuity="group",
                       outgoing_announcement=formatting.outgoing_announcement)
        complete = browser.Message("sent", "You: Sent text 03:26", False)
        for now in (2, 3):
            tracker.update("chat", [old, complete], now, continuity="group",
                           outgoing_announcement=formatting.outgoing_announcement)
        self.assertEqual(list(tracker.pending), ["You sent: Sent text"])

    def test_same_chat_rebuilt_after_send_recovers_from_changed_accessible_ids(self):
        tracker = Tracker()
        tracker.update("pane", [browser.Message("old-id", "Earlier 03:25", True)], 0,
                       continuity="group")
        rows = [browser.Message("replacement-id", "Earlier 03:25", True),
                browser.Message("sent", "New message 03:26", False)]
        tracker.update("pane", rows, 1, continuity="group",
                       outgoing_announcement=formatting.outgoing_announcement)
        self.assertEqual(list(tracker.pending), ["You sent: New message"])
        tracker.update("pane", rows + [browser.Message("extra", "Older history", True)], 2,
                       continuity="other group", outgoing_announcement=formatting.outgoing_announcement)
        self.assertFalse(tracker.pending)

    def test_sends_announce_when_the_accessibility_tree_only_exposes_the_newest_row(self):
        from datetime import datetime

        tracker = Tracker()
        now = datetime(2026, 12, 6, 19, 12)
        tracker.update("pane", [browser.Message("old", "Earlier reply 19:05", True)], 0,
                       continuity="same chat")
        sent = browser.Message("sent", "You: New message 7:12 PM", False)
        announce = dict(continuity="same chat",
                        outgoing_announcement=formatting.outgoing_announcement,
                        recent_outgoing=lambda row: browser.recent_outgoing_text(row, now))
        tracker.update("pane", [sent], 1, **announce)
        tracker.update("pane", [browser.Message("new-id", sent.text, False)], 2, **announce)
        tracker.update("pane", [browser.Message("old-id", "An older message 18:45", False)], 3, **announce)
        self.assertFalse(browser.recent_outgoing_text(browser.Message("in", "Incoming 19:12", True), now))
        self.assertEqual(list(tracker.history), ["You sent: New message"])

    def test_replaced_incoming_tail_announces_once_for_same_chat(self):
        from datetime import datetime

        tracker = Tracker()
        now = datetime(2026, 12, 6, 19, 12)
        options = dict(continuity="group",
                       recent_incoming=lambda row: browser.recent_message_time(row, now))
        tracker.update("pane", [browser.Message("old", "Earlier 19:11", True)], 0, **options)
        tracker.update("pane", [browser.Message("new", "Reply 19:12", True)], 1, **options)
        tracker.update("pane", [browser.Message("same", "Reply 19:12", True)], 2, **options)
        tracker.update("pane", [browser.Message("back", "Earlier 19:11", True)], 3, **options)
        tracker.update("pane", [browser.Message("older", "Old history 18:45", True)], 4, **options)
        self.assertEqual(list(tracker.history), ["Reply 19:12"])
        tracker.update("pane", [browser.Message("other", "Other group 19:12", True)], 5,
                       **dict(options, continuity="other group"))
        self.assertFalse(tracker.history)

    def test_marked_desktop_row_uses_outer_delivery_label_for_direction(self):
        from datetime import datetime

        row = Node(Role.SECTION, "You Are you free 19:12 Sent",
                   {"class": "focusable-list-item"})
        pane = Node(children=[row])
        result = browser.row_message(row, browser.row_kind(row, True), pane, True,
                                     browser.ScanBudget(), True)
        self.assertFalse(result.incoming)
        self.assertEqual(formatting.outgoing_announcement(result), "You sent: Are you free")
        self.assertTrue(browser.recent_outgoing_text(result, datetime(2026, 12, 6, 19, 12)))

    def test_you_inside_quoted_message_does_not_mark_row_as_outgoing(self):
        quote = Node(Role.BUTTON, "Quoted message", children=[Node(Role.STATICTEXT, "You")])
        row = Node(Role.SECTION, "Ama Quoted message: Are you free 19:12",
                   {"class": "focusable-list-item"}, children=[quote])
        pane = Node(children=[row])
        result = browser.row_message(row, browser.row_kind(row, True), pane, True,
                                     browser.ScanBudget(), True)
        self.assertTrue(result.incoming)

    def test_desktop_chat_list_status_only_applies_to_open_chat(self):
        composer, _, _ = grid_chat()
        anchor = browser.desktop_anchor(composer)
        cell = Node(Role.LISTITEM)
        row = Node(Role.TABLEROW, "Ama Mensah 19:30 typing…", children=[cell])
        Node(Role.TABLE, "Chat list", children=[row])
        self.assertEqual(browser.desktop_activity_event(cell, anchor, "ama mensah"),
                         ("typing", ""))
        self.assertIsNone(browser.desktop_activity_event(cell, anchor, "other chat"))
        self.assertEqual(browser.chat_list_activity(
            "2 unread messages Family group 19:30 Kofi is typing…", "family group"),
            ("typing", "Kofi"))
        self.assertIsNone(browser.chat_list_activity(
            "Family group 19:30 Kofi: typing…", "family group"))

    def test_desktop_polls_active_chat_typing_without_an_event(self):
        composer, _, side_item = grid_chat()
        side = side_item.parent
        status = Node(Role.TABLEROW, "Ama Mensah 19:30 typing…")
        table = Node(Role.TABLE, "Chat list", children=[
            Node(Role.TABLEROW, "Other chat 19:31 Kofi is typing…"), status,
        ])
        side_item.next = table
        table.previous, table.parent, side.lastChild = side_item, side, table

        anchor = browser.desktop_anchor(composer)
        sample = browser.desktop_sample(anchor)
        self.assertTrue(sample[1])
        self.assertEqual(sample[2], ("typing", ""))

    def test_typing_preview_formats_and_media_controls(self):
        for label in ("Ama Mensah typing…", "Ama Mensah 19:30 typing", "Ama Mensah 19:30 typing\u200e…"):
            self.assertEqual(browser.chat_list_activity(label, "Ama Mensah"), ("typing", ""))
        self.assertIsNone(browser.chat_list_activity("Ama Mensah 19:30 She enjoys typing", "Ama Mensah"))
        for control, kind in (("Open animated sticker message", "sticker"), ("Play GIF message", "gif")):
            self.assertEqual(browser.exposed_media("", [control], []), (kind, ""))
        for emoji in ("🇬🇭", "1️⃣"):
            row = bubble(emoji)
            message = browser.grid_message(row, "emoji", browser.ScanBudget(), True)
            self.assertEqual(message.text, emoji)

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


def report_layout(open_chat=True):
    """The chat list layout from a user's second report."""
    cell = Node(Role.LISTITEM)
    row = Node(Role.TABLEROW, "Ama Mensah 03:25 Hello", children=[Node(Role.TABLECELL, children=[cell])])
    table = Node(Role.TABLE, "Chat list", children=[Node(Role.TABLEROW, "Kofi 03:20"), row])
    side = Node(attrs={"id": "side"}, children=[Node(attrs={"tag": "header"}),
                Node(attrs={"id": "pane-side"}, children=[Node(children=[Node(children=[table])])])])
    rail = Node(children=[Node(Role.BUTTON, f"Item {i}") for i in range(200)])
    left = Node(children=[side])
    parts = [rail, left]
    if open_chat:
        pane = Node(attrs={"id": "main"}, children=[
            Node(attrs={"tag": "header"}, children=[Node(Role.STATICTEXT, "Ama Mensah")]),
            Node(children=[Node(children=[bubble("Hello there", "03:25")])]),
            Node(attrs={"tag": "footer"}, children=[Node(Role.EDITABLETEXT)])])
        parts.append(Node(children=[pane]))
    two = Node(attrs={"class": "two"}, children=parts)
    Node(Role.DOCUMENT, children=[Node(attrs={"id": "app"}, children=[
        Node(attrs={"class": "app-wrapper-web os-win"}, children=[two])])])
    return cell


class ChatListTests(unittest.TestCase):
    def test_finds_open_chat_beside_a_grid_chat_list_quickly(self):
        cell = report_layout()
        # A top down search would spend this whole limit on the side menu.
        active = browser.find_conversation(cell, browser.ScanBudget(10, 40))
        self.assertIsNotNone(active)
        self.assertEqual(browser.latest_message(cell)[1].text, "Hello there 03:25")

    def test_no_open_chat_beside_list(self):
        status, message = browser.latest_message(report_layout(open_chat=False))
        self.assertEqual((status, message.text), ("preview", "Ama Mensah 03:25 Hello"))
        report = browser.structure_report(report_layout(open_chat=False))
        self.assertIn("beside:", report)
        self.assertNotIn("Ama", report)


def labelled_row(text):
    """Grid row > section > labelled focusable item > empty section (third report)."""
    item = Node(attrs={"class": "focusable-list-item"}, name=text, children=[Node()])
    return Node(Role.TABLEROW, attrs={"xml-roles": "row"}, children=[Node(children=[item])])


def group_grid_chat():
    header = Node(Role.LANDMARK, attrs={"tag": "header", "xml-roles": "banner"}, children=[
        Node(children=[Node(children=[Node()]),
                       Node(Role.BUTTON, "Group info Family group\xa0\xa0Ama, Kofi, You 💃"),
                       Node()]),
    ])
    rows = Node(Role.TABLE, children=[
        labelled_row("Kofi Good morning all 06:40"),
        labelled_row("You: Morning 06:41"),
    ])
    composer = Node(Role.EDITABLETEXT)
    footer = Node(Role.LANDMARK, attrs={"tag": "footer"}, children=[composer])
    pane = Node(attrs={"id": "main"}, children=[
        Node(), header, Node(Role.DIALOG), Node(children=[rows]), footer])
    Node(Role.DOCUMENT, children=[Node(children=[pane])])
    return composer, rows


class LabelledGridTests(unittest.TestCase):
    def test_reads_label_inside_grid_row_and_group_title(self):
        composer, rows = group_grid_chat()
        sample = browser.snapshot(composer)
        self.assertEqual([(r.text, r.incoming) for r in sample[1]],
                         [("Kofi Good morning all 06:40", True), ("", False)])
        self.assertTrue(sample.title.startswith("Family group"))
        status, message = browser.latest_message(composer)
        self.assertEqual((status, message.incoming), ("ok", False))

    def test_new_group_message_is_announced(self):
        composer, rows = group_grid_chat()
        tracker = Tracker()
        sample = browser.snapshot(composer)
        tracker.update(sample[0], sample[1], 0)
        new = labelled_row("Ama Who is cooking today? 06:45")
        last = rows.lastChild
        new.parent, new.previous, last.next, rows.lastChild = rows, last, new, new
        sample = browser.snapshot(composer)
        tracker.update(sample[0], sample[1], 1, text_announcement=formatting.text_announcement)
        self.assertEqual(list(tracker.pending), ["Ama Who is cooking today?"])

    def test_report_reads_rows(self):
        composer, _rows = group_grid_chat()
        report = browser.structure_report(composer)
        self.assertIn("row layouts found: marked=2", report)
        self.assertIn("newest message status: ok", report)
        self.assertNotIn("Kofi", report)
