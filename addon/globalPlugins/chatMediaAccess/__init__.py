"""NVDA integration for Tech Vision GH Chat Media Access."""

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
from scriptHandler import script
from speech import Spri
import ui
import wx

from . import browser, media, vision
from .tracker import Tracker


addonHandler.initTranslation()
SECTION = "chatMediaAccess"
CATEGORY = _("Tech Vision GH Chat Media Access")
MODES = ("pause", "immediate", "off")
config.conf.spec[SECTION] = {
    "mode": "option('pause', 'immediate', 'off', default='immediate')",
    "pauseMs": "integer(default=650, min=250, max=3000)",
    "summarize": "boolean(default=False)",
    "announceTyping": "boolean(default=True)",
    "announceRecording": "boolean(default=True)",
    "backgroundWhatsApp": "boolean(default=True)",
    "localVision": "boolean(default=False)",
    "streaming": "boolean(default=False)",
}


def format_voice_announcement(message):
    if not message.incoming:
        prefix = _("Your voice message")
    elif message.sender:
        prefix = _("Incoming voice message from {sender}").format(sender=message.sender)
    else:
        prefix = _("Incoming voice message")
    if message.duration_seconds is None:
        return prefix + ". " + _("Duration unavailable.")
    minutes, seconds = divmod(message.duration_seconds, 60)
    duration = []
    if minutes:
        unit = _("{count} minute") if minutes == 1 else _("{count} minutes")
        duration.append(unit.format(count=minutes))
    if seconds or not minutes:
        unit = _("{count} second") if seconds == 1 else _("{count} seconds")
        duration.append(unit.format(count=seconds))
    return prefix + ". " + ", ".join(duration) + "."


def format_media(message):
    if message.voice_note:
        return format_voice_announcement(message)
    labels = {"sticker": _("Sticker"), "image": _("Image"),
              "video": _("Video"), "gif": _("GIF")}
    label = labels[message.media_kind]
    if message.incoming and message.sender:
        return _("{media} from {sender}.").format(media=label, sender=message.sender)
    return label + "."


def format_activity(activity):
    kind, sender = activity
    if kind == "recording":
        return (_("{sender} is recording audio.").format(sender=sender) if sender
                else _("Someone is recording audio."))
    return (_("{sender} is typing.").format(sender=sender) if sender
            else _("Someone is typing."))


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
        self.pause = helper.addLabeledControl(
            _("Typing pause in milliseconds"), wx.SpinCtrl,
            min=250, max=3000, initial=settings["pauseMs"],
        )
        self.summarize = helper.addItem(wx.CheckBox(self, label=_("Summarize bursts")))
        self.summarize.SetValue(settings["summarize"])
        self.typing = helper.addItem(
            wx.CheckBox(self, label=_("Announce when someone is typing in WhatsApp"))
        )
        self.typing.SetValue(settings["announceTyping"])
        self.recording = helper.addItem(wx.CheckBox(
            self, label=_("Announce when someone is recording audio in WhatsApp")
        ))
        self.recording.SetValue(settings["announceRecording"])
        self.background = helper.addItem(wx.CheckBox(
            self, label=_("Read the open WhatsApp Desktop chat while another app is active")
        ))
        self.background.SetValue(settings["backgroundWhatsApp"])
        self.vision = helper.addItem(wx.CheckBox(
            self, label=_("Use local Ollama vision for requested WhatsApp descriptions")
        ))
        self.vision.SetValue(settings["localVision"])
        self.streaming = helper.addItem(
            wx.CheckBox(self, label=_("Read ChatGPT sentences while generating"))
        )
        self.streaming.SetValue(settings["streaming"])

    def onSave(self):
        settings = config.conf[SECTION]
        settings["mode"] = MODES[self.mode.GetSelection()]
        settings["pauseMs"] = self.pause.GetValue()
        settings["summarize"] = self.summarize.GetValue()
        settings["announceTyping"] = self.typing.GetValue()
        settings["announceRecording"] = self.recording.GetValue()
        settings["backgroundWhatsApp"] = self.background.GetValue()
        settings["localVision"] = self.vision.GetValue()
        settings["streaming"] = self.streaming.GetValue()


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
    def __init__(self):
        super().__init__()
        self.tracker = Tracker()
        self.desktop_tracker = Tracker()
        self.current_tracker = self.tracker
        self.desktop_anchor = None
        self.desktop_activity = None
        self.vision_job = None
        self.vision_closed = False
        self.menu_open = False
        self.refresh_queued = False
        self.last_caret = 0.0
        self.paused = False
        self.ready = False
        NVDASettingsDialog.categoryClasses.append(ChatSettings)
        self.timer = wx.CallLater(500, self.poll)

    def terminate(self):
        self.timer.Stop()
        self.vision_closed = True
        self.vision_job = None
        NVDASettingsDialog.categoryClasses.remove(ChatSettings)
        self.tracker.reset()
        self.desktop_tracker.reset()
        self.desktop_anchor = None
        super().terminate()

    def event_gainFocus(self, obj, nextHandler):
        try:
            self.ready = False
            self.schedule_refresh()
        finally:
            nextHandler()

    def event_caret(self, obj, nextHandler):
        try:
            if self.ready and obj == api.getFocusObject():
                self.last_caret = monotonic()
        finally:
            nextHandler()

    def queue_desktop_refresh(self, obj, nextHandler):
        try:
            if self.desktop_anchor and not self.menu_open and browser.is_desktop(obj):
                activity = browser.desktop_activity_event(obj, self.desktop_anchor)
                if activity is not None:
                    self.desktop_activity = (self.desktop_tracker.context, activity, monotonic())
                self.schedule_refresh()
        finally:
            nextHandler()

    def schedule_refresh(self):
        if not self.menu_open and not self.refresh_queued:
            self.refresh_queued = True
            self.timer.Start(70)

    event_nameChange = queue_desktop_refresh
    event_valueChange = queue_desktop_refresh
    event_liveRegionChange = queue_desktop_refresh
    event_show = queue_desktop_refresh

    def poll(self):
        self.refresh_queued = False
        try:
            if not self.menu_open:
                self.refresh()
        finally:
            self.timer.Start(500)

    def refresh(self, *, announce=True):
        focus = api.getFocusObject()
        settings = config.conf[SECTION]
        desktop_focused = browser.is_desktop(focus)
        if desktop_focused:
            self.tracker.reset()
            self.current_tracker = self.desktop_tracker
            anchor = browser.desktop_anchor(focus)
            sample = browser.desktop_sample(anchor) if anchor else None
            self.ready = bool(sample and sample[1])
            if sample is not None:
                self.desktop_anchor = anchor
                self.process(self.desktop_tracker, sample, settings, announce=announce)
            else:
                # Do not follow an old pane in the background once the focused
                # conversation cannot be verified. Keep its tracking baseline
                # so a temporary accessibility failure does not replay it.
                self.desktop_anchor = None
                self.desktop_activity = None
                self.desktop_tracker.pending.clear()
            return

        self.current_tracker = self.tracker
        sample = browser.snapshot(focus)
        self.ready = bool(sample and sample[1])
        if sample is None:
            self.tracker.reset()
        else:
            self.process(self.tracker, sample, settings, announce=announce)

        if not settings["backgroundWhatsApp"]:
            self.desktop_anchor = None
            self.desktop_tracker.reset()
        if self.desktop_anchor and announce:
            desktop = browser.desktop_sample(self.desktop_anchor, background=True)
            if desktop and desktop[0] == self.desktop_tracker.context:
                self.process(self.desktop_tracker, desktop, settings, announce=True, background=True)
            elif desktop:
                # A reused WebView pane can now point to a different chat.
                self.desktop_anchor = None
                self.desktop_tracker.reset()

    def process(self, tracker, sample, settings, *, announce, background=False):
        active, rows, activity = sample
        now = monotonic()
        if active[0] == "whatsapp.desktop" and activity is None and self.desktop_activity:
            event_chat, event_activity, event_time = self.desktop_activity
            if active == event_chat and now - event_time <= 1.25:
                activity = event_activity
        assistant = active[0] == "chatgpt.com"
        tracker.update(
            active, rows, now, assistant=assistant, generating=bool(activity) if assistant else False,
            streaming=settings["streaming"], media_announcement=format_media,
        )
        if self.paused or settings["mode"] == "off":
            tracker.pending.clear()
            return
        if not announce:
            return
        prefix = _("WhatsApp. ") if background else ""
        parts = []
        priority = None
        if not assistant and tracker.new_activity(activity, now):
            option = "announceTyping" if activity[0] == "typing" else "announceRecording"
            if settings[option]:
                parts.append(format_activity(activity))
                priority = Spri.NOW
        pause_pending = (not background and settings["mode"] == "pause"
                         and now - self.last_caret < settings["pauseMs"] / 1000)
        if tracker.pending and not pause_pending:
            parts.append(tracker.speech(
                summarize=settings["summarize"] and not assistant,
                summary=lambda count: _("{count} new messages").format(count=count),
            ))
        if parts:
            ui.message(prefix + "\n".join(parts), speechPriority=priority)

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
            (_("Describe the latest visible media"), self.script_describeLatestMedia),
            (_("Read the focused voice note transcript"), self.script_transcript),
            (_("Read the latest incoming announcement"), self.script_latest),
            (_("Show recent announcements"), self.script_history),
            (_("Resume detection") if self.paused else _("Pause detection"), self.script_pause),
            (_("Check connection and message detection"), self.script_status),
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

    @script(description=_("Check whether the current chat composer and messages are recognized"),
            category=CATEGORY)
    def script_status(self, gesture):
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

    def describe_media(self, *, latest=False):
        focus = api.getFocusObject()
        if self.vision_job is not None:
            ui.message(_("A media description is already running."))
            return
        target = media.selection(focus, latest=latest)
        if target is None:
            ui.message(_("No identifiable media. Focus the sticker or open the photo preview and try again."))
            return
        if target.description:
            ui.browseableMessage(target.description, _("WhatsApp media description"))
            return
        if not config.conf[SECTION]["localVision"]:
            ui.message(_("WhatsApp has no description for this item. Local vision is disabled."))
            return
        try:
            pixels, width, height = media.capture(target, api.getForegroundObject())
        except (AttributeError, COMError, OSError, RuntimeError, ValueError):
            ui.message(_("The image is not fully visible. Open its preview and try again."))
            return

        job = object()
        self.vision_job = job
        ui.message(_("Describing media locally."))

        def worker():
            try:
                result = vision.describe(pixels, width, height)
            except (AttributeError, HTTPException, OSError, RuntimeError, ValueError):
                result = None
            wx.CallAfter(self.finish_description, job, focus, target.kind, result)

        Thread(target=worker, name="ChatMediaAccessVision", daemon=True).start()

    def finish_description(self, job, focus, kind, result):
        if self.vision_closed or self.vision_job is not job:
            return
        self.vision_job = None
        if api.getFocusObject() != focus:
            return
        if result is None:
            ui.message(_("Local vision is unavailable. Check that Ollama is running and Gemma 3 is installed."))
            return
        if kind in {"gif", "sticker", "video"}:
            result = _("Visible frame only. ") + result
        ui.browseableMessage(result, _("WhatsApp media description"))

    @script(description=_("Describe the focused WhatsApp image, sticker, or GIF"),
            category=CATEGORY)
    def script_describeMedia(self, gesture):
        self.describe_media()

    @script(description=_("Describe the latest visible WhatsApp media in the open chat"),
            category=CATEGORY)
    def script_describeLatestMedia(self, gesture):
        self.describe_media(latest=True)

    @script(description=_("Read the WhatsApp transcript for the focused voice message"),
            category=CATEGORY)
    def script_transcript(self, gesture):
        transcript = browser.voice_transcript(api.getFocusObject())
        if transcript:
            ui.browseableMessage(transcript, _("Voice message transcript"))
        else:
            ui.message(_("No transcript is available for the focused voice message."))

    @script(description=_("Read the newest message in the open WhatsApp chat"),
            category=CATEGORY, gesture="kb:NVDA+f6")
    def script_lastChatMessage(self, gesture):
        message = browser.latest_whatsapp_message(api.getFocusObject())
        if message and (message.voice_note or message.media_kind):
            ui.message(format_media(message))
        elif message and message.text:
            ui.message(message.text)
        else:
            ui.message(_("The newest message is unavailable. Focus the open WhatsApp conversation."))

    @script(description=_("Read the latest incoming announcement"), category=CATEGORY)
    def script_latest(self, gesture):
        self.refresh(announce=False)
        if self.ready and self.current_tracker.history:
            ui.message(self.current_tracker.history[-1])
        else:
            ui.message(_("No new announcements for this composer."))

    @script(description=_("Show recent announcements in a readable window"), category=CATEGORY)
    def script_history(self, gesture):
        self.refresh(announce=False)
        if self.ready and self.current_tracker.history:
            ui.browseableMessage("\n\n".join(self.current_tracker.history), CATEGORY)
        else:
            ui.message(_("No new announcements for this composer."))

    @script(description=_("Pause or resume automatic chat announcements for this session"),
            category=CATEGORY)
    def script_pause(self, gesture):
        self.paused = not self.paused
        self.tracker.pending.clear()
        self.desktop_tracker.pending.clear()
        ui.message(_("Chat announcements paused.") if self.paused
                   else _("Chat announcement pause cleared."))

    @script(description=_("Toggle automatic chat announcements on or off"), category=CATEGORY)
    def script_toggle(self, gesture):
        settings = config.conf[SECTION]
        if settings["mode"] == "off" or self.paused:
            if settings["mode"] == "off":
                settings["mode"] = getattr(self, "previous_mode", "immediate")
            self.paused = False
            ui.message(self.detection_status())
        else:
            self.previous_mode = settings["mode"]
            settings["mode"] = "off"
            self.tracker.pending.clear()
            self.desktop_tracker.pending.clear()
            ui.message(self.detection_status())
