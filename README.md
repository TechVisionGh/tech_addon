# Tech Vision GH Chat Media Access

An NVDA add-on for chat announcements and on demand media descriptions, in WhatsApp direct chats, WhatsApp groups and ChatGPT. Open the [keyboard user guide](addon/doc/en/readme.html) for installation, settings, and privacy details.

- **NVDA+F6** reads the newest message in the open WhatsApp conversation.
- **NVDA+F8** opens commands for detection, activity announcements, history, voice transcripts, and media descriptions.

## Compatibility

Version 1.0.1 targets NVDA 2026.3.2. Tech Vision GH reported successful Windows testing of the feature build used for this release. WhatsApp features rely on accessibility data provided by the app. A background conversation remains available only while WhatsApp Desktop continues exposing it. Browser support covers recognized WhatsApp Web and ChatGPT conversations in Chrome and Edge. Detection relies on the English labels WhatsApp and ChatGPT use, so other interface languages are not supported yet. Background WhatsApp is off by default.

Voice announcements use the available sender and duration. The transcript command reads accessible transcript text supplied by WhatsApp. Optional local vision runs on request using Ollama and Gemma 3. Animated media descriptions cover the visible frame. The vision model is a separate download.

## Build

Use Python 3.11 or later.

```
python -m unittest discover -s tests -v
python build.py
```

The build writes the add-on and source archives to the parent directory. Tests run on every push and pull request. To publish a release, update the version in `addon/manifest.ini`, then push a matching tag such as `v1.0.1`. The release workflow checks the tag, runs the tests, builds, and attaches the add-on and source archive.

## Privacy

Announcements read locally exposed accessibility information. Up to 50 recent announcements are held in memory for the NVDA session, and can be cleared from the command menu. The optional vision feature sends the selected crop to Ollama on the same computer. The add-on bundles no model, collects no telemetry, and sends no chat content to an external service.

## License and support

Published by **Tech Vision GH** under GPL-2.0-or-later. See [the license](addon/COPYING.txt). For help, use [GitHub Issues](https://github.com/TechVisionGh/tech_addon/issues).

## 1.0.1

- Group chats: messages and typing are now announced in groups. Before, a group's participant list was taken as the chat name, and checks were dropped while someone typed, so messages were missed. Two or more people typing and senders shown as "~ Name" are handled.
- Newer WhatsApp Desktop layout: messages shown as grid rows without labels, as in current WhatsApp Desktop builds, are now read. Direction comes from the in or out marker or the delivery status icon, and date dividers and notices are skipped. All layouts are found in one pass so an unused layout cannot use up the time limit. NVDA+F6 says "You:" before your own messages. The structure report now shows role names and the inside of the last three messages.
- Labelled items in grid rows: when a grid row holds a labelled message item (focusable-list-item) with the whole message, that label is read. The group or contact name is taken from the header's Group info or Contact info button.
- Faster chat search from the chat list: levels inside the chat list are skipped, nearby panels are searched together level by level with a cheap "main" check first (about 33 reads instead of 350 in a test with slow reads), NVDA+F6 uses the chat you were last in first and allows a longer search, and the report runs a deep search that shows where the conversation is or that none is open.
- Object comparison: NVDA returns a fresh object on every read, so items are now compared by accessible identity instead of "is". The chat search no longer goes back into the chat list it came from, the chat list is skipped, and each nearby panel gets its own share of the time limit.
- Chat list focus: the open chat is found by checking the panels beside the chat list first, nearest first, instead of reading the whole window from the top, which ran out of time on real computers. While no chat is open, automatic searches back off up to every 30 seconds.
- NVDA+F6 and announcements: the open chat is now found from anywhere in WhatsApp, including the chat list, instead of only from inside the conversation. NVDA+F6 also works from other apps using the WhatsApp Desktop chat used last, and says why when it cannot read a message. Describing focused media now works on WhatsApp Web.
- Speed: nothing is scanned while detection is off or paused. A focused WhatsApp chat is checked when it changes and at least once a second, and a background chat every 2 seconds. Each check shares one strict time limit.
- Reliability: unexpected errors in events and checks are caught, logged once in full, then kept out of the log.
- History: the last 50 announcements are kept for the session with the chat name, readable from any app, with a new Clear recent announcements command.
- Media descriptions: Ollama and the model are checked first so problems are reported straight away, a beep plays while a description runs, a result is never lost if focus moves (new Show the last media description command), and the vision model can be chosen in settings.
- Settings: turning detection back on restores your previous mode, also after restarting NVDA. The typing pause control is only available in the After typing pauses mode. Background WhatsApp is now off by default for privacy.
- Speech: the delivery time is no longer read at the end of messages, plurals use NVDA translations, and "Chat announcements resumed" replaces the old wording.
- Support: a new command copies a chat structure report with all message text replaced by placeholders.
- Development: tests run on every push and pull request, and releases are published by pushing a version tag.

## 1.0.0

First stable release with Tech Vision GH branding. Includes message and chat-activity announcements, latest-message reading, a keyboard command menu, voice-note metadata, accessible transcript reading, and on-demand media descriptions.
