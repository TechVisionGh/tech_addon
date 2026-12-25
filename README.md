# Tech Vision GH Chat Media Access

An NVDA add-on for chat announcements and on-demand media descriptions. Open the [keyboard user guide](addon/doc/en/readme.html) for installation, settings, and privacy details.

- **NVDA+F6** reads the newest message in the open WhatsApp conversation.
- **NVDA+F8** opens commands for detection, activity announcements, history, voice transcripts, and media descriptions.

## Compatibility

The first stable release targets NVDA 2026.3.2. Tech Vision GH reported successful Windows testing of the feature build used for this release. WhatsApp features rely on accessibility data provided by the app. A background conversation remains available only while WhatsApp Desktop continues exposing it. Browser support covers recognized WhatsApp Web and ChatGPT conversations in Chrome and Edge.

Voice announcements use the available sender and duration. The transcript command reads accessible transcript text supplied by WhatsApp. Optional local vision runs on request using Ollama and Gemma 3. Animated media descriptions cover the visible frame. The vision model is a separate download.

## Build

Use Python 3.11 or later.

```
python -m unittest discover -s tests -v
python build.py
```

The build writes the add-on and source archives to the parent directory.

## Privacy

Announcements read locally exposed accessibility information. Recent announcements are held in memory. The optional vision feature sends the selected crop to Ollama on the same computer. The add-on bundles no model, collects no telemetry, and sends no chat content to an external service.

## License and support

Published by **Tech Vision GH** under GPL-2.0-or-later. See [the license](addon/COPYING.txt). For help, use [GitHub Issues](https://github.com/TechVisionGh/tech_addon/issues). Install it from the NVDA Add-on Store, or see commands and downloads on the [Chat Media Access page at techvisiongh.com](https://techvisiongh.com/downloads/chat-media-access). More from the publisher: [techvisiongh.com](https://techvisiongh.com).

## 1.0.10

Fixes repeated and missed announcements introduced in 1.0.9: a message that appears twice in WhatsApp's accessibility tree is spoken once, scrolling back up no longer repeats messages you have already heard, and new messages that arrive after a scroll are announced.

## 1.0.9

Adds a keyboard-accessible session inbox for incoming messages in the current WhatsApp chat, announcements for messages you send, and better tracking when WhatsApp rebuilds the conversation view.

## 1.0.1

Prevents recent WhatsApp messages from being reannounced when you scroll, filters duplicate accessibility rows, and preserves announcements waiting for a typing pause when focus moves within the same browser chat. Stops background monitoring of an old Desktop chat when the currently focused conversation cannot be verified.

## 1.0.0

First stable release with Tech Vision GH branding. Includes message and chat-activity announcements, latest-message reading, a keyboard command menu, voice-note metadata, accessible transcript reading, and on-demand media descriptions.
