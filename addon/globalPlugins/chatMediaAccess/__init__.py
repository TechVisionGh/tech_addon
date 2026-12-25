"""NVDA integration for Tech Vision GH Chat Media Access."""

from collections import deque
from datetime import datetime
from http.client import HTTPException
from threading import Thread
from time import monotonic

import addonHandler
import api
import config
from comtypes import COMError
import globalPluginHandler
import gui
from gui.guiHelper import BoxSizerHelper
from gui.settingsDialogs import NVDASettingsDialog, SettingsPanel
from logHandler import log
from scriptHandler import script
from speech import Spri
import tones
import ui
import wx

from . import browser, formatting, media, vision
from .tracker import Tracker


addonHandler.initTranslation()
SECTION = "chatMediaAccess"
CATEGORY = _("Tech Vision GH Chat Media Access")
MODES = ("pause", "immediate", "off")
config.conf.spec[SECTION] = {
    "mode": "option('pause', 'immediate', 'off', default='immediate')",
    "previousMode": "option('pause', 'immediate', default='immediate')",
    "pauseMs": "integer(default=650, min=250, max=3000)",
    "summarize": "boolean(default=False)",
    "announceOutgoing": "boolean(default=True)",
    "announceTyping": "boolean(default=True)",
    "announceRecording": "boolean(default=True)",
    # Off by default: reading private chats aloud while another app is in
    # front can surprise people during screen sharing or in a classroom.
    "backgroundWhatsApp": "boolean(default=False)",
    "localVision": "boolean(default=False)",
    "visionModel": f"string(default='{vision.DEFAULT_MODEL}')",
    "visionBeeps": "boolean(default=True)",
    "streaming": "boolean(default=False)",
}

# How often to look again, in milliseconds. Changes in a focused WhatsApp
# chat also trigger an early check through accessibility events.
CHATGPT_MS = 400
WHATSAPP_MS = 1000
IDLE_MS = 1000
BACKGROUND_MS = 2000
BACKGROUND_SECONDS = BACKGROUND_MS / 1000
MIN_GAP_SECONDS = 0.3
# Searching the whole WhatsApp window is slower, so it is rationed.
SEARCH_SECONDS = 5
HISTORY_SIZE = 50


class ChatSettings(SettingsPanel):
    title = CATEGORY

    def makeSettings(self, sizer):
        helper = BoxSizerHelper(self, sizer=sizer)
        settings = config.conf[SECTION]
        self.mode = helper.addLabeledControl(
            _("Automatic announcements"), wx.Choice,
            choices=[_("After typing pauses"), _("As messages arrive"), _("Off")],
        )
        self.mode.SetSelection(MODES.index(settings["mode"]))
        self.mode.Bind(wx.EVT_CHOICE, self.on_mode)
        self.pause = helper.addLabeledControl(
            _("Typing pause in milliseconds"), wx.SpinCtrl,
            min=250, max=3000, initial=settings["pauseMs"],
        )
        self.summarize = helper.addItem(wx.CheckBox(self, label=_("Summarize bursts")))
        self.summarize.SetValue(settings["summarize"])
        self.outgoing = helper.addItem(wx.CheckBox(self, label=_("Announce messages you send in WhatsApp")))
        self.outgoing.SetValue(settings["announceOutgoing"])
        self.typing = helper.addItem(
            wx.CheckBox(self, label=_("Announce when someone is typing in WhatsApp"))
        )
        self.typing.SetValue(settings["announceTyping"])
        self.recording = helper.addItem(wx.CheckBox(
            self, label=_("Announce when someone is recording audio in WhatsApp")
        ))
        self.recording.SetValue(settings["announceRecording"])
        self.background = helper.addItem(wx.CheckBox(
            self, label=_("Announce WhatsApp activity when another tab or app is active")
        ))
        self.background.SetValue(settings["backgroundWhatsApp"])
        self.vision = helper.addItem(wx.CheckBox(
            self, label=_("Use local Ollama vision for requested WhatsApp descriptions")
        ))
        self.vision.SetValue(settings["localVision"])
        self.vision.Bind(wx.EVT_CHECKBOX, self.on_vision)
        self.model = helper.addLabeledControl(_("Ollama vision model"), wx.TextCtrl)
        self.model.SetValue(settings["visionModel"])
        self.beeps = helper.addItem(
            wx.CheckBox(self, label=_("Beep while a media description is running"))
        )
        self.beeps.SetValue(settings["visionBeeps"])
        self.streaming = helper.addItem(
            wx.CheckBox(self, label=_("Read ChatGPT sentences while generating"))
        )
        self.streaming.SetValue(settings["streaming"])
        self.on_mode()
        self.on_vision()

    def on_mode(self, event=None):
        # The pause length only matters in the "After typing pauses" mode.
        self.pause.Enable(MODES[self.mode.GetSelection()] == "pause")

    def on_vision(self, event=None):
        enabled = self.vision.GetValue()
        self.model.Enable(enabled)
        self.beeps.Enable(enabled)

    def onSave(self):
        settings = config.conf[SECTION]
        mode = MODES[self.mode.GetSelection()]
        if mode != "off":
            settings["previousMode"] = mode
        settings["mode"] = mode
        settings["pauseMs"] = self.pause.GetValue()
        settings["summarize"] = self.summarize.GetValue()
        settings["announceOutgoing"] = self.outgoing.GetValue()
        settings["announceTyping"] = self.typing.GetValue()
        settings["announceRecording"] = self.recording.GetValue()
        settings["backgroundWhatsApp"] = self.background.GetValue()
        settings["localVision"] = self.vision.GetValue()
        settings["visionModel"] = vision.valid_model(self.model.GetValue())
        settings["visionBeeps"] = self.beeps.GetValue()
        settings["streaming"] = self.streaming.GetValue()


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
    def __init__(self):
        super().__init__()
        self.tracker = Tracker()
        self.desktop_tracker = Tracker()
        self.current_tracker = self.tracker
        self.history = deque(maxlen=HISTORY_SIZE)
        self.inbox = deque(maxlen=HISTORY_SIZE)
        self.desktop_anchor = None
        self.last_desktop_anchor = None
        self.desktop_activity = None
        self.web_typing_anchor = None
        self.web_activity = Tracker()
        self.last_web_typing_at = 0.0
        self.selected_unread = None
        self.unread_started = 0.0
        self.unread_rows = {}
        self.unread_context = None
        self.focus_kind = "other"
        self.vision_job = None
        self.beep_timer = None
        self.last_description = None
        self.last_media_attempt = None
        self.closed = False
        self.menu_open = False
        self.refresh_queued = False
        self.last_refresh_at = 0.0
        self.last_background_at = 0.0
        self.last_search_at = 0.0
        self.search_wait = SEARCH_SECONDS
        self.background_due = False
        self.last_caret = 0.0
        self.paused = False
        self.ready = False
        self.failure_logged = False
        self.monitor_checks = 0
        self.desktop_samples = 0
        self.desktop_rows = 0
        self.desktop_status_samples = 0
        self.desktop_speech = 0
        self.monitor_error = ""
        NVDASettingsDialog.categoryClasses.append(ChatSettings)
        self.timer = wx.CallLater(500, self.poll)

    def terminate(self):
        self.closed = True
        self.timer.Stop()
        self.stop_beeps()
        self.vision_job = None
        try:
            NVDASettingsDialog.categoryClasses.remove(ChatSettings)
        except ValueError:
            pass
        self.tracker.reset()
        self.desktop_tracker.reset()
        self.web_activity.reset()
        self.web_typing_anchor = None
        self.history.clear()
        self.inbox.clear()
        self.last_description = None
        self.desktop_anchor = None
        self.last_desktop_anchor = None
        super().terminate()

    # Errors and state

    def log_failure(self, where):
        # Controls vanish between accessibility calls all the time. Log the
        # first unexpected failure fully, then keep the log quiet.
        from sys import exc_info

        error = exc_info()[0]
        self.monitor_error = f"{where}: {error.__name__}" if error else where
        if not self.failure_logged:
            self.failure_logged = True
            log.exception(f"Chat Media Access: unexpected error in {where}")
        else:
            log.debugWarning(f"Chat Media Access: error in {where}", exc_info=True)

    def detecting(self):
        return config.conf[SECTION]["mode"] != "off" and not self.paused

    def rebaseline(self):
        """Treat what is on screen now as already read, without speaking it."""
        for tracker in (self.tracker, self.desktop_tracker):
            activity, seen_at = tracker.activity, tracker.last_activity_at
            tracker.reset(tracker.context)
            # Someone already typing is not announced a second time.
            tracker.activity, tracker.last_activity_at = activity, seen_at

    # Events

    def event_gainFocus(self, obj, nextHandler):
        try:
            self.ready = False
            if browser.is_desktop(obj):
                if self.detecting():
                    unread = browser.chat_list_unread(obj)
                    if unread:
                        self.selected_unread = (unread, monotonic())
                        self.unread_started = 0.0
                        self.unread_rows.clear()
                        self.unread_context = None
                    self.schedule_refresh()
            else:
                self.selected_unread = None
                self.tracker.pending.clear()
                self.tracker.streams.clear()
        except Exception:
            self.log_failure("focus event")
        finally:
            nextHandler()
        try:
            kind = media.picker_focus_label(obj)
            if kind:
                label = {"sticker": _("Unlabeled sticker"), "gif": _("Unlabeled GIF"),
                         "emoji": _("Unlabeled emoji")}[kind]
                ui.message(label)
        except (AttributeError, COMError, OSError, RuntimeError, ValueError):
            self.log_failure("picker focus event")

    def event_caret(self, obj, nextHandler):
        try:
            if self.ready and obj == api.getFocusObject():
                self.last_caret = monotonic()
        except Exception:
            self.log_failure("caret event")
        finally:
            nextHandler()

    def queue_refresh(self, obj, nextHandler):
        try:
            if not self.menu_open and self.detecting():
                desktop = self.desktop_anchor is not None and browser.is_desktop(obj)
                if desktop:
                    activity = browser.desktop_activity_event(
                        obj, self.desktop_anchor, self.desktop_tracker.continuity,
                    )
                    if activity is not None:
                        self.desktop_activity = (self.desktop_tracker.context, activity, monotonic())
                    if self.focus_kind != "desktop":
                        self.background_due = True
                    self.schedule_refresh()
                elif (self.focus_kind == "web.whatsapp.com"
                      and browser.app_name(obj) in browser.BROWSERS):
                    self.schedule_refresh()
        except Exception:
            self.log_failure("change event")
        finally:
            nextHandler()

    event_nameChange = queue_refresh
    event_valueChange = queue_refresh
    event_liveRegionChange = queue_refresh
    event_show = queue_refresh

    # Scheduling

    def schedule_refresh(self):
        if self.refresh_queued or self.closed:
            return
        self.refresh_queued = True
        wait = max(0.07, MIN_GAP_SECONDS - (monotonic() - self.last_refresh_at))
        self.timer.Start(int(wait * 1000))

    def next_interval(self):
        if self.focus_kind == "chatgpt.com":
            return CHATGPT_MS
        if self.focus_kind in {"desktop", "web.whatsapp.com"}:
            return WHATSAPP_MS
        if self.desktop_anchor is not None and config.conf[SECTION]["backgroundWhatsApp"]:
            return BACKGROUND_MS
        return IDLE_MS

    def poll(self):
        self.refresh_queued = False
        interval = IDLE_MS
        try:
            # Nothing is scanned while detection is off or paused.
            if not self.menu_open and self.detecting():
                self.monitor_checks += 1
                self.refresh()
                interval = self.next_interval()
        except Exception:
            self.log_failure("automatic check")
        finally:
            if not self.closed and not self.refresh_queued:
                self.timer.Start(interval)

    def refresh(self, *, announce=True):
        self.last_refresh_at = monotonic()
        focus = api.getFocusObject()
        settings = config.conf[SECTION]
        if browser.is_desktop(focus):
            self.focus_kind = "desktop"
            self.tracker.reset()
            self.current_tracker = self.desktop_tracker
            anchor = browser.desktop_anchor(focus)
            document_focus = focus.role == browser.Role.DOCUMENT
            if anchor is None and document_focus and monotonic() - self.last_search_at >= self.search_wait:
                self.last_search_at = monotonic()
                pane = browser.document_conversation(focus, browser.refresh_budget())
                if pane is not None:
                    anchor = browser.anchor_for(pane)
                    self.last_desktop_anchor = anchor
                    self.search_wait = SEARCH_SECONDS
            inside_conversation = anchor is not None
            stored = False
            if anchor is None:
                # Focus is outside the conversation, such as on the chat list.
                if self.desktop_anchor is not None:
                    anchor, stored = self.desktop_anchor, True
                elif monotonic() - self.last_search_at >= self.search_wait:
                    self.last_search_at = monotonic()
                    anchor = browser.desktop_anchor(focus, search=True)
                    # Back off while no chat is open, so the list stays fast.
                    self.search_wait = SEARCH_SECONDS if anchor else min(self.search_wait * 2, 30)
            unread = None
            if self.selected_unread and announce and (inside_conversation or (document_focus and anchor)):
                selection, selected_at = self.selected_unread
                if monotonic() - selected_at <= 15:
                    unread = selection
                else:
                    self.selected_unread = None
            if unread and self.unread_context is not None:
                if self.unread_context[:-1] != (anchor[0], *anchor[1]) or self.unread_context[-1] != browser.identity(anchor[2]):
                    self.unread_rows.clear()
                    self.unread_context = None
                    self.unread_started = 0.0
            sample = browser.desktop_sample(
                anchor, background=stored, unread=unread, unread_seen=self.unread_rows,
                include_outgoing=settings["announceOutgoing"],
            ) if anchor else None
            if stored and sample is not None and sample[0] != self.desktop_tracker.context:
                sample = None
                self.desktop_anchor = None
            self.ready = bool(sample and sample[1])
            if sample is not None:
                self.desktop_anchor = anchor
                self.last_desktop_anchor = anchor
                self.process(self.desktop_tracker, sample, settings, announce=announce)
            self.poll_web_typing(settings, announce=announce)
            return

        self.current_tracker = self.tracker
        sample = browser.snapshot(focus, include_outgoing=settings["announceOutgoing"])
        self.ready = bool(sample and sample[1])
        if sample is None:
            self.focus_kind = "other"
            self.tracker.reset()
        else:
            self.focus_kind = sample[0][0]
            if self.focus_kind == "web.whatsapp.com":
                if settings["backgroundWhatsApp"]:
                    self.web_typing_anchor = browser.web_typing_anchor(focus, sample.title)
                self.prepare_web_activity(sample)
            self.process(self.tracker, sample, settings, announce=announce)
        self.poll_web_typing(settings, announce=announce)

        if not settings["backgroundWhatsApp"]:
            self.desktop_anchor = None
            self.desktop_tracker.reset()
            return
        now = monotonic()
        due = self.background_due or now - self.last_background_at >= BACKGROUND_SECONDS
        if self.desktop_anchor and announce and due:
            self.background_due = False
            self.last_background_at = now
            desktop = browser.desktop_sample(
                self.desktop_anchor, background=True, include_outgoing=settings["announceOutgoing"],
            )
            if desktop and desktop[0] == self.desktop_tracker.context:
                self.process(self.desktop_tracker, desktop, settings, announce=True, background=True)
            elif desktop:
                self.desktop_anchor = None
                self.desktop_tracker.reset()

    def prepare_web_activity(self, sample):
        context = (sample[0], sample.title.casefold())
        if self.web_activity.context != context:
            self.web_activity.reset(context)

    def poll_web_typing(self, settings, *, announce):
        if not settings["backgroundWhatsApp"]:
            self.web_typing_anchor = None
            return
        if not announce or self.focus_kind == "web.whatsapp.com" or not self.web_typing_anchor:
            return
        now = monotonic()
        if now - self.last_web_typing_at < 0.8:
            return
        self.last_web_typing_at = now
        activity = browser.background_web_activity(self.web_typing_anchor)
        if self.web_activity.new_activity(activity, now) and activity:
            setting = "announceTyping" if activity[0] == "typing" else "announceRecording"
            if settings[setting]:
                ui.message(_("WhatsApp. ") + formatting.activity_announcement(activity), speechPriority=Spri.NOW)

    def process(self, tracker, sample, settings, *, announce, background=False):
        active, rows, activity = sample
        if active[0] == "whatsapp.desktop":
            self.desktop_samples += 1
            self.desktop_rows = len(rows)
        title = getattr(sample, "title", "")
        now = monotonic()
        if active[0] == "whatsapp.desktop" and activity is None and self.desktop_activity:
            event_chat, event_activity, event_time = self.desktop_activity
            if active == event_chat and now - event_time <= 1.25:
                activity = event_activity
        if active[0] == "whatsapp.desktop" and activity:
            self.desktop_status_samples += 1
        assistant = active[0] == "chatgpt.com"
        unread_count = getattr(sample, "unread_count", 0)
        if unread_count:
            if not self.unread_started:
                self.unread_started = now
            self.unread_context = active
            self.unread_rows.update((row.key, row) for row in rows)
            rows = [self.unread_rows[key] for key in dict.fromkeys(sample.unread_order)
                    if key in self.unread_rows]
            messages = [row for row in rows if row.incoming][-min(unread_count, 29):]
            spoken = [
                (row, formatting.media_announcement(row) if row.voice_note or row.media_kind
                 else formatting.text_announcement(row.text))
                for row in messages
            ]
            spoken = [(row, text) for row, text in spoken if text]
            available = len(spoken)
            if available < min(unread_count, 29) and now - self.unread_started < 6.0:
                return  # Let WhatsApp finish loading the unread rows before speaking.
            self.selected_unread = None
            self.unread_started = 0.0
            self.unread_rows.clear()
            self.unread_context = None
            tracker.reset(active)
            tracker.known = tuple(row.key for row in rows)
            if available < unread_count:
                tracker.record(_("Reading {available} of {total} unread messages available to NVDA.").format(
                    available=available, total=unread_count,
                ))
            for row, text in spoken:
                tracker.record(text, incoming=row)
        else:
            tracker.update(
                active, rows, now, assistant=assistant, generating=bool(activity) if assistant else False,
                streaming=settings["streaming"], media_announcement=formatting.media_announcement,
                text_announcement=formatting.text_announcement,
                outgoing_announcement=formatting.outgoing_announcement if settings["announceOutgoing"] else None,
                continuity=title.casefold() if not assistant else "",
                recent_incoming=browser.recent_message_time if active[0] == "whatsapp.desktop" else None,
                recent_outgoing=browser.recent_outgoing_text
                if not background and api.getFocusObject().role == browser.Role.EDITABLETEXT else None,
            )
        received = tracker.take_received()
        if received and title and self.detecting():
            chat = (active, title.casefold())
            seen = {(entry_chat, key) for entry_chat, key, _text, _time in self.inbox}
            observed_at = datetime.now().strftime("%H:%M")
            for key, text in received:
                if (chat, key) not in seen:
                    self.inbox.append((chat, key, text, observed_at))
                    seen.add((chat, key))
        for text in tracker.take_recorded():
            self.history.append(formatting.history_entry(title, text))
        if not self.detecting():
            tracker.pending.clear()
            return
        if not announce:
            return
        prefix = _("WhatsApp. ") if background else ""
        parts = []
        priority = None
        activity_tracker = self.web_activity if active[0] == "web.whatsapp.com" else tracker
        if not assistant and activity_tracker.new_activity(activity, now):
            option = "announceTyping" if activity[0] == "typing" else "announceRecording"
            if settings[option]:
                parts.append(formatting.activity_announcement(activity))
                priority = Spri.NOW
        pause_pending = (not background and settings["mode"] == "pause"
                         and now - self.last_caret < settings["pauseMs"] / 1000)
        if tracker.pending and not pause_pending:
            parts.append(tracker.speech(
                summarize=settings["summarize"] and not assistant and not unread_count,
                summary=formatting.new_messages,
            ))
        if parts:
            message = prefix + "\n".join(parts)
            if priority is None:
                ui.message(message)
            else:
                ui.message(message, speechPriority=priority)
            if active[0] == "whatsapp.desktop":
                self.desktop_speech += 1

    # Menu

    def detection_status(self):
        settings = config.conf[SECTION]
        if settings["mode"] == "off":
            return _("Detection: Off")
        if self.paused:
            return _("Detection: Paused")
        return _("Detection: On")

    @staticmethod
    def option_label(label, enabled):
        return _("{option}: {state}").format(
            option=label, state=_("On") if enabled else _("Off"),
        )

    def toggle_option(self, key, label):
        settings = config.conf[SECTION]
        settings[key] = not settings[key]
        ui.message(self.option_label(label, settings[key]))

    def open_settings(self, gesture):
        gui.mainFrame.popupSettingsDialog(NVDASettingsDialog, ChatSettings)

    @script(description=_("Open the Chat Media Access commands menu"),
            category=CATEGORY, gesture="kb:NVDA+f8")
    def script_commands(self, gesture):
        wx.CallAfter(self.show_commands)

    def show_commands(self):
        if self.menu_open:
            return
        settings = config.conf[SECTION]
        options = [
            ("announceTyping", _("Typing announcements")),
            ("announceRecording", _("Recording announcements")),
            ("backgroundWhatsApp", _("Background WhatsApp")),
        ]
        commands = [
            (self.detection_status(), self.script_toggle),
            *[(self.option_label(label, settings[key]),
               lambda gesture, key=key, label=label: self.toggle_option(key, label))
              for key, label in options],
            (_("Open Chat Media Access settings"), self.open_settings),
            (_("Describe the focused media"), self.script_describeMedia),
            (_("Describe a copied image"), self.script_describeClipboardImage),
            (_("Choose an image file to describe"), self.script_describeImageFile),
            (_("Describe the latest visible media"), self.script_describeLatestMedia),
            (_("Show the last media description"), self.script_lastDescription),
            (_("Read the focused voice note transcript"), self.script_transcript),
            (_("Read the newest received WhatsApp message"), self.script_lastChatMessage),
            (_("Read the latest announcement"), self.script_latest),
            (_("Open the current WhatsApp chat inbox"), self.script_inbox),
            (_("Show recent announcements"), self.script_history),
            (_("Clear recent announcements"), self.script_clearHistory),
            (_("Resume detection") if self.paused else _("Pause detection"), self.script_pause),
            (_("Check connection and message detection"), self.script_status),
            (_("Copy a chat structure report for support"), self.script_structureReport),
        ]
        selected = wx.NOT_FOUND
        self.menu_open = True
        gui.mainFrame.prePopup()
        try:
            dialog = wx.SingleChoiceDialog(
                gui.mainFrame, _("Choose a command"), CATEGORY,
                [label for label, command in commands],
            )
            try:
                if dialog.ShowModal() == wx.ID_OK:
                    selected = dialog.GetSelection()
            finally:
                dialog.Destroy()
        finally:
            gui.mainFrame.postPopup()
            self.menu_open = False
        if 0 <= selected < len(commands):
            wx.CallLater(120, commands[selected][1], None)

    # Commands

    @script(description=_("Check whether the current chat composer and messages are recognized"),
            category=CATEGORY)
    def script_status(self, gesture):
        if not self.detecting():
            # Do not count messages that arrived while detection was off.
            self.rebaseline()
        self.refresh(announce=False)
        desktop = browser.is_desktop(api.getFocusObject())
        if not desktop and self.desktop_anchor:
            sample = browser.desktop_sample(self.desktop_anchor, background=True)
            if sample and sample[0] == self.desktop_tracker.context:
                ui.message(_("The open WhatsApp Desktop conversation is available in the background."))
            else:
                ui.message(_("WhatsApp Desktop is open, but its background conversation is unavailable."))
        elif self.ready:
            ui.message(_("WhatsApp Desktop conversation and message list recognized.") if desktop
                       else _("Chat composer and message list recognized."))
        elif self.current_tracker.context:
            ui.message(_("Conversation recognized. Message rows were not detected. This key only checks status."))
        elif desktop:
            ui.message(_("WhatsApp Desktop detected. The composer or conversation header could not be identified."))
        else:
            ui.message(_("Chat composer not recognized. Focus the message editor in WhatsApp Desktop, Chrome, or Edge."))
        if not self.detecting():
            ui.message(self.detection_status())

    @script(description=_("Copy a report of the chat's accessibility structure, with all message text hidden"),
            category=CATEGORY)
    def script_structureReport(self, gesture):
        focus = api.getFocusObject()
        report = browser.structure_report(focus)
        settings = config.conf[SECTION]
        report += (
            f"\n\nAutomatic monitoring: {self.detection_status()}"
            f"\nTyping enabled: {settings['announceTyping']}"
            f"\nBackground WhatsApp enabled: {settings['backgroundWhatsApp']}"
            f"\nChecks: {self.monitor_checks}; Desktop samples: {self.desktop_samples}"
            f"\nRows in last sample: {self.desktop_rows}; activity samples: {self.desktop_status_samples}"
            f"\nDesktop speech calls completed: {self.desktop_speech}"
            f"\nLast monitoring error type: {self.monitor_error or 'none'}"
        )
        target = media.selection(focus)
        if target:
            report += "\nfocused media: " + target.kind
            if target.obj is not None:
                try:
                    bounds = target.obj.location
                except (AttributeError, COMError, RuntimeError, ValueError):
                    bounds = None
                report += f" ({bounds.width} by {bounds.height})" if bounds else " (no bounds)"
            else:
                report += " (preview required)"
        else:
            report += "\nfocused media: none identified"
        if self.last_media_attempt:
            report += "\n\nlast failed media command, captured before the menu opened:\n"
            report += self.last_media_attempt
        if api.copyToClip(report):
            ui.message(_("Chat structure report copied. Message text is replaced with placeholders."))
        else:
            ui.message(_("The report could not be copied."))

    def start_beeps(self):
        if not config.conf[SECTION]["visionBeeps"]:
            return

        def beep():
            if self.vision_job is None or self.closed:
                self.beep_timer = None
                return
            tones.beep(660, 40)
            self.beep_timer = wx.CallLater(1500, beep)

        self.beep_timer = wx.CallLater(1500, beep)

    def stop_beeps(self):
        if self.beep_timer is not None:
            self.beep_timer.Stop()
            self.beep_timer = None

    def describe_media(self, *, latest=False, fallback_latest=False):
        focus = api.getFocusObject()
        if self.vision_job is not None:
            ui.message(_("A media description is already running."))
            return
        self.last_media_attempt = None
        target = media.selection(focus, latest=latest)
        if target is None and fallback_latest:
            target = media.selection(focus, latest=True)
        if target is None:
            self.last_media_attempt = browser.media_attempt_report(focus, "no media target")
            ui.message(_("No identifiable media. Focus the sticker or open the photo preview and try again."))
            return
        if target.obj is None:
            reason = "viewer image unavailable" if target.preview else "thumbnail bounds unavailable"
            self.last_media_attempt = browser.media_attempt_report(focus, reason)
            if target.preview:
                ui.message(_("The media viewer is open, but WhatsApp is not exposing a readable image."))
                return
            if target.kind in {"sticker", "gif", "emoji"}:
                ui.message(_("WhatsApp identified the media type but exposed no readable artwork or label here."))
                return
            recognized = formatting.media_announcement(browser.Message("", media_kind=target.kind))
            ui.message(recognized + " " + _("Open the media preview and press NVDA+F11 again."))
            return
        if target.description:
            self.last_description = target.description
            ui.browseableMessage(target.description, _("WhatsApp media description"))
            return
        settings = config.conf[SECTION]
        if not settings["localVision"]:
            ui.message(_("WhatsApp has no description for this item. Local vision is disabled."))
            return
        try:
            pixels, width, height = media.capture(target)
        except (AttributeError, COMError, OSError, RuntimeError, ValueError) as error:
            reason = str(error) if isinstance(error, media.CaptureError) else type(error).__name__
            self.last_media_attempt = browser.media_attempt_report(focus, f"capture unavailable ({reason})")
            ui.message(_("The image is not fully visible. Open its preview and try again."))
            return

        self.start_description(
            lambda model: vision.describe(pixels, width, height, model), focus, target.kind,
        )

    def start_description(self, describe, focus, kind="image"):
        job = object()
        model = vision.valid_model(config.conf[SECTION]["visionModel"])
        self.vision_job = job
        ui.message(_("Describing media locally."))
        self.start_beeps()

        def worker():
            try:
                result = ("ok", describe(model))
            except vision.VisionUnavailable as error:
                result = (error.reason, None)
            except vision.UnsupportedImage:
                result = ("unsupported_image", None)
            except (AttributeError, HTTPException, OSError, RuntimeError, ValueError):
                result = ("error", None)
            wx.CallAfter(self.finish_description, job, focus, kind, model, result)

        Thread(target=worker, name="ChatMediaAccessVision", daemon=True).start()

    def direct_vision_ready(self):
        if self.vision_job is not None:
            ui.message(_("A media description is already running."))
            return False
        if not config.conf[SECTION]["localVision"]:
            ui.message(_("Enable local vision in Tech Vision GH Chat Media Access settings first."))
            return False
        return True

    @script(description=_("Describe a copied image from the clipboard"), category=CATEGORY)
    def script_describeClipboardImage(self, gesture):
        if not self.direct_vision_ready():
            return
        focus = api.getFocusObject()
        clipboard = wx.TheClipboard
        if not clipboard.Open():
            ui.message(_("The clipboard is busy. Try again."))
            return
        bitmap = wx.BitmapDataObject()
        try:
            copied = clipboard.GetData(bitmap)
        finally:
            clipboard.Close()
        if not copied or not bitmap.GetBitmap().IsOk():
            ui.message(_("No image on the clipboard. Copy a picture or choose an image file."))
            return
        image = bitmap.GetBitmap().ConvertToImage()
        width, height = image.GetWidth(), image.GetHeight()
        if min(width, height) < 1:
            ui.message(_("The copied image could not be read."))
            return
        scale = min(1.0, 768 / max(width, height))
        if scale < 1.0:
            width, height = max(1, int(width * scale)), max(1, int(height * scale))
            image = image.Scale(width, height)
        pixels = bytes(image.GetData())
        self.start_description(
            lambda model: vision.describe_image(vision.png_from_rgb(pixels, width, height), model),
            focus,
        )

    @script(description=_("Choose an image file to describe"), category=CATEGORY)
    def script_describeImageFile(self, gesture):
        if not self.direct_vision_ready():
            return
        focus = api.getFocusObject()
        gui.mainFrame.prePopup()
        try:
            dialog = wx.FileDialog(
                gui.mainFrame, _("Choose an image file"),
                wildcard=_("PNG or JPEG images (*.png;*.jpg;*.jpeg)|*.png;*.jpg;*.jpeg"),
                style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
            )
            try:
                path = dialog.GetPath() if dialog.ShowModal() == wx.ID_OK else None
            finally:
                dialog.Destroy()
        finally:
            gui.mainFrame.postPopup()
        if path:
            self.start_description(lambda model: vision.describe_image(vision.read_image_file(path), model), focus)

    def finish_description(self, job, focus, kind, model, result):
        if self.closed or self.vision_job is not job:
            return
        self.vision_job = None
        self.stop_beeps()
        status, text = result
        if status == "not_running":
            ui.message(_("Ollama is not running. Start Ollama and try again."))
            return
        if status == "model_missing":
            ui.message(_("The vision model {model} is not installed in Ollama.").format(model=model))
            return
        if status == "unsupported_image":
            ui.message(_("Choose a PNG or JPEG image no larger than 12 megabytes."))
            return
        if status != "ok":
            ui.message(_("The local description failed. Try again, or check Ollama."))
            return
        if kind in {"gif", "sticker", "video"}:
            text = _("Visible frame only. ") + text
        self.last_description = text
        if api.getFocusObject() == focus:
            ui.browseableMessage(text, _("WhatsApp media description"))
        else:
            # Never lose a result the user waited for.
            ui.message(_("Media description ready. Choose Show the last media description "
                         "from the Chat Media Access menu."))

    @script(description=_("Describe the focused or latest visible WhatsApp image"),
            category=CATEGORY, gesture="kb:NVDA+f11")
    def script_describeMedia(self, gesture):
        self.describe_media(fallback_latest=True)

    @script(description=_("Describe the latest visible WhatsApp media in the open chat"),
            category=CATEGORY)
    def script_describeLatestMedia(self, gesture):
        self.describe_media(latest=True)

    @script(description=_("Show the last media description again"), category=CATEGORY)
    def script_lastDescription(self, gesture):
        if self.last_description:
            ui.browseableMessage(self.last_description, _("WhatsApp media description"))
        elif self.vision_job is not None:
            ui.message(_("A media description is still running."))
        else:
            ui.message(_("No media has been described yet."))

    @script(description=_("Read the WhatsApp transcript for the focused voice message"),
            category=CATEGORY)
    def script_transcript(self, gesture):
        transcript = browser.voice_transcript(api.getFocusObject())
        if transcript:
            ui.browseableMessage(transcript, _("Voice message transcript"))
        else:
            ui.message(_("No transcript is available for the focused voice message."))

    def remember_desktop_anchor(self, anchor):
        self.last_desktop_anchor = anchor

    @script(description=_("Read the newest received message in the open WhatsApp chat"),
            category=CATEGORY)
    def script_lastChatMessage(self, gesture):
        status, message = browser.latest_message(
            api.getFocusObject(), self.last_desktop_anchor, remember=self.remember_desktop_anchor, incoming_only=True,
        )
        if status == "preview" and message:
            ui.message(_("Focused chat preview. {text}").format(text=message.text))
        elif message and (message.voice_note or message.media_kind):
            ui.message(formatting.media_announcement(message))
        elif message and message.text:
            text = formatting.text_announcement(message.text)
            ui.message(text if message.incoming else _("You: {text}").format(text=text))
        elif status == "no_whatsapp":
            ui.message(_("WhatsApp is not in focus. Open a chat in WhatsApp Desktop, "
                         "or WhatsApp Web in Chrome or Edge, and try again."))
        elif status == "no_chat":
            ui.message(_("No open chat was found in WhatsApp. Open a chat and try again."))
        else:
            ui.message(_("The open chat was found, but no received message could be read. "
                         "Choose Copy a chat structure report from the NVDA+F8 menu "
                         "and send it to Tech Vision GH."))

    @script(description=_("Read the latest announcement"), category=CATEGORY)
    def script_latest(self, gesture):
        if self.detecting():
            self.refresh(announce=False)
        if self.history:
            ui.message(self.history[-1])
        else:
            ui.message(_("No announcements yet."))

    @script(description=_("Open the current WhatsApp chat inbox"), category=CATEGORY)
    def script_inbox(self, gesture):
        focus = api.getFocusObject()
        try:
            active = browser.context(focus) or browser.find_conversation(focus)
            if active is None or not active[0].startswith(("whatsapp.desktop", "web.whatsapp.com")):
                ui.message(_("Open a WhatsApp conversation first."))
                return
            host, context_key, pane = active
            budget = browser.ScanBudget(0.12, 270)
            header = browser.conversation_header(pane, budget, desktop=host == "whatsapp.desktop")
            title = browser.whatsapp_header(header, budget)[0] if header else ""
            if not title:
                ui.message(_("Could not identify the open WhatsApp conversation."))
                return
            pane_id = browser.identity(pane)
            if not pane_id:
                ui.message(_("Could not identify the open WhatsApp conversation."))
                return
            chat = ((host, *context_key, pane_id), title.casefold())
        except (AttributeError, COMError, OSError, RuntimeError, ValueError):
            ui.message(_("Could not identify the open WhatsApp conversation."))
            return
        items = [_("{time}. {message}").format(time=stamp, message=text)
                 for entry_chat, _key, text, stamp in reversed(self.inbox) if entry_chat == chat]
        if not items:
            ui.message(_("No incoming messages captured for this chat yet."))
            return
        ui.browseableMessage("\n\n".join(items), _("WhatsApp inbox for {chat}").format(chat=title))

    @script(description=_("Show recent announcements in a readable window"), category=CATEGORY)
    def script_history(self, gesture):
        if self.detecting():
            self.refresh(announce=False)
        if self.history:
            ui.browseableMessage("\n\n".join(self.history), CATEGORY)
        else:
            ui.message(_("No announcements yet."))

    @script(description=_("Clear the list of recent announcements"), category=CATEGORY)
    def script_clearHistory(self, gesture):
        self.history.clear()
        self.inbox.clear()
        self.tracker.history.clear()
        self.desktop_tracker.history.clear()
        ui.message(_("Recent announcements cleared."))

    @script(description=_("Pause or resume automatic chat announcements for this session"),
            category=CATEGORY)
    def script_pause(self, gesture):
        self.paused = not self.paused
        self.tracker.pending.clear()
        self.desktop_tracker.pending.clear()
        if not self.paused:
            # Messages that arrived while paused are not read out in a burst.
            self.rebaseline()
        ui.message(_("Chat announcements paused.") if self.paused
                   else _("Chat announcements resumed."))

    @script(description=_("Toggle automatic chat announcements on or off"),
            category=CATEGORY, gesture="kb:NVDA+f6")
    def script_toggle(self, gesture):
        settings = config.conf[SECTION]
        if settings["mode"] == "off" or self.paused:
            if settings["mode"] == "off":
                settings["mode"] = settings["previousMode"]
            self.paused = False
            self.rebaseline()
            self.schedule_refresh()
        else:
            settings["previousMode"] = settings["mode"]
            settings["mode"] = "off"
            self.tracker.pending.clear()
            self.desktop_tracker.pending.clear()
        ui.message(self.detection_status())
