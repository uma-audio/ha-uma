<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/uma-dark.webp">
  <img src="docs/uma-light.webp" alt="Uma">
</picture>

# Uma for Home Assistant

Control Uma speakers on your local network with
[py-uma](https://github.com/uma-audio/py-uma). Use firmware with
[native speaker control](https://github.com/uma-audio/firmware/blob/main/ESP/esp32-comms-bridge/docs/speaker-control.md).
Keep speakers on a trusted LAN. Control messages, including media URLs,
travel unencrypted.

## Setup

Use Home Assistant 2026.10 or later. Automatic discovery requires
Conductor audio v4 and control v1.

1. Use the badge below to add `uma-audio/ha-uma` as a custom Marketplace
   repository and download Uma. For a manual install, copy
   `custom_components/uma` into `custom_components` in your Home Assistant
   configuration directory.
2. Restart Home Assistant. Under **Settings → Devices & services**, accept
   each discovered speaker. To add one manually, choose **Add integration →
   Uma** and enter its hostname or IPv4 address and UDP control port
   (default `4011`).

[![Open Uma in the Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=uma-audio&repository=ha-uma&category=integration)

## Playback and announcements

Use the media player for playback, volume and mute. Choose audio in the
media browser or use `media_player.play_media`. For example, put `chime.mp3`
in your local media folder and replace the target with your speaker.

```yaml
action: media_player.play_media
target:
  entity_id: media_player.kitchen
data:
  media:
    media_content_id: media-source://media_source/local/chime.mp3
    media_content_type: audio/mpeg
  announce: true
```

With `announce: true`, the target speaker lowers music volume during the
clip. Use `uma.stop_announcement` on the same target to end the clip early.
Omit `announce` for music.

The speaker must be able to reach Home Assistant's local URL. Home Assistant
uses FFmpeg to convert audio for the speaker. To play a direct HTTP(S) URL
of up to 1,200 bytes, add `extra: {bypass_proxy: true}` under `data`. Use
48 kHz, 16-bit stereo FLAC or PCM WAV for music and 48 kHz, 16-bit mono
PCM WAV for announcements.

## Voice control

On a speaker with a microphone panel, say **Hey Jarvis** to start Assist.
Set up speech-to-text and text-to-speech in Home Assistant's preferred
voice assistant. The speaker detects the wake word locally. Home Assistant
receives speech only after accepting the wake, then plays its reply as an
announcement on that speaker. Voice audio travels unencrypted on your LAN.

To start Assist from an automation without saying the wake word, target the
speaker's Assist satellite. The action waits up to two seconds for the
speaker to confirm the wake. A rejection or timeout fails the action.

```yaml
action: uma.request_voice_input
target:
  entity_id: assist_satellite.kitchen
```

Use either of these Home Assistant actions to have Uma speak first.
Uma plays the optional chime and the prompt, then listens for your reply.
Set `preannounce: false` under `data` to skip the chime.

[Start conversation](https://www.home-assistant.io/actions/assist_satellite.start_conversation/)
passes your reply to the conversation agent. This requires an agent that
supports follow-up questions. Home Assistant's built-in agent cannot start conversations.

```yaml
action: assist_satellite.start_conversation
target:
  entity_id: assist_satellite.kitchen
data:
  start_message: "The kitchen lights are still on. Should I turn them off?"
```

[Ask question](https://www.home-assistant.io/actions/assist_satellite.ask_question/)
returns your transcribed reply to the automation in `answer.sentence`.

```yaml
action: assist_satellite.ask_question
data:
  entity_id: assist_satellite.kitchen
  question: "What music would you like to hear?"
response_variable: answer
```

The read-only **Microphone privacy** sensor is on when the physical switch
mutes the microphones. Assist is unavailable while privacy is on or the switch
reading is missing. Changing to private also cancels a running conversation.
Only one voice client can subscribe to each speaker at a time.

## Sensors and controls

Uma discovers sensors and controls from the speaker's hardware catalog.
Home Assistant uses the reported quantity, such as temperature or humidity,
to classify each reading. Readings with unspecified or unknown quantities keep
their reported units and appear as generic sensors.

Supported panels expose temperature, humidity, illuminance, a microphone
bank selector and a humidity sensor heater. Selectors show the setting
confirmed by the speaker.
Diagnostics include board temperatures, power, uptime, firmware revisions,
processor status and network addresses.

<!-- ha-marketplace:exclude-start -->
## Development

With Python 3.14 and FFmpeg on your path, run the tests from the checkout.

```sh
python3.14 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-test.txt
python -m ruff check .
python -m ruff format --check .
python -m pytest
```

To test on Home Assistant OS, enable SSH access in the **Terminal & SSH** app.
With Bash, `ssh` and `tar` installed locally, run either command to replace
`custom_components/uma` with your working copy, including uncommitted changes.

```sh
./scripts/install-haos.sh root@homeassistant.local
./scripts/install-haos.sh --restart -p 2222 root@homeassistant.local
```

SSH aliases work too. Restart Home Assistant manually unless you use
`--restart`, which runs `ha core restart` after installation.

## Release

Set `version` in [manifest.json](custom_components/uma/manifest.json) to
`X.Y.Z`. After the checks pass on `main`, create an annotated tag with
`git tag -a X.Y.Z`, put the release notes in its message and run
`git push origin X.Y.Z`. The workflow verifies the version and publishes
`uma.zip` with the release.

For catalog submission, follow the
[Marketplace catalog guide](https://contributors.home-assistant.io/marketplace/guides/catalog/)
to add `uma-audio/ha-uma` to the `integration` list in `hacs/default`.
<!-- ha-marketplace:exclude-end -->

## License

[Apache License 2.0](LICENSE)
