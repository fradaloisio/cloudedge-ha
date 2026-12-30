# Changelog

## 1.11.0

- Use a doorbell in automations: every press of its button is an event of the new **Doorbell** entity, for the trigger **Doorbell rang**. If your doorbell has no such entity, press the button once. This comes from the official app and nobody has tried it on a real doorbell yet, so reports are welcome.
- Change **Night vision**, **Speaker volume** and **Motion sensitivity** on the page of each camera. Every camera offers the choices that it has in the official app. The texts are in English, Italian and German.
- Control the **RGB light** of cameras that have one: color, brightness and two effects ([pycloudedge #13](https://github.com/fradaloisio/pycloudedge/issues/13)). Not tried on a real camera yet.
- See firmware and hardware on the device page and, for the cameras that report it, the model.
- **Connection Status** tells sooner that a camera sleeps again. After a movement it stayed `online` for 10 to 15 minutes, although a battery camera is awake for about 20 seconds. Now the integration asks the cloud 30 seconds after a movement or a live view, or later if it is still downloading the recording. This is one more request each time.
- A notice in **Settings → Repairs** tells you when your account logs in elsewhere, for example in the phone app, and how to use both. CloudEdge allows only one login per account, so Home Assistant and the app log each other out.
- Live view starts more reliably on a network that loses packets. A single lost packet could end the attempt; now the request is sent again after half a second.
- The ONVIF password no longer becomes a sensor. It had the wrong name "ONVIF port". The same goes for two more parameters that can hold a password, 243 and 255. If you had enabled one of these sensors, delete it: its history holds the password.
- `cloudedge_event` has the number of the message in `message_id`.

Requires Home Assistant 2026.9.4 or newer. Home Assistant installs pycloudedge 0.7.0 automatically. Restart Home Assistant after updating.

## 1.10.1

- Live view of a sleeping camera starts about 4 seconds sooner: in our tests its first picture arrived after 4 seconds instead of 8. The integration no longer waits, for up to 20 seconds, until the cloud lists the camera as online.
- Experimental live video for more older cameras, the ones with the attribute `stream_transport: ppcs`. Some of them speak a newer version of the protocol, which 1.10.0 did not know: the camera accepted the connection, but the picture stayed black ([#27](https://github.com/fradaloisio/cloudedge-ha/issues/27)). Thanks to @torrecam for testing 1.10.0. This is not confirmed on a real camera yet.

Requires Home Assistant 2026.9.4 or newer. Home Assistant installs pycloudedge 0.6.1 automatically. Restart Home Assistant after updating.

## 1.10.0

- Move pan/tilt cameras with the new `cloudedge.ptz` action or with four **PTZ** buttons on each camera that reports a motor. Their texts are in English, Italian and German. Thanks to @ilguala for [#38](https://github.com/fradaloisio/cloudedge-ha/pull/38).
- Choose **ieGeek** (experimental) when adding an account registered in the ieGeek Cam app. Thanks to @ilguala for [#39](https://github.com/fradaloisio/cloudedge-ha/pull/39).
- Add a ready-made dashboard with all your cameras: choose **CloudEdge** in **Settings → Dashboards → Add dashboard**. It has the live video, the PTZ arrows, battery, connection, motion detection and buttons to take a snapshot, refresh the data or update all the cameras at once, in English, Italian and German. If it is not listed after the update, reload the page twice.
- Update a camera's preview and parameters with its new **Take snapshot** button. A battery camera wakes only for the picture, taken at its smallest resolution.
- Cameras have a `device_id` attribute, for the actions that need it when names repeat.
- Follow a live view while it opens with the new **Live view** sensor of each camera, also translated. The README has an example card with the live video, its progress and the PTZ arrows.
- `stream_state` now reads `no_video` instead of `worker_exit` after a live view that ended without any video.
- Experimental live video for older cameras, such as some battery doorbells of 2020 and 2021, whose picture stayed black ([#27](https://github.com/fradaloisio/cloudedge-ha/issues/27)). They have the attribute `stream_transport: ppcs`, count as battery cameras and cannot download SD card recordings. The connection is adapted from [Ha-CloudEdge-Meari](https://github.com/ajeanney/Ha-CloudEdge-Meari) by Anthony Jeanney. All other cameras keep theirs.

Requires Home Assistant 2026.9.4 or newer. Home Assistant installs pycloudedge 0.6.0 automatically. Restart Home Assistant after updating.

## 1.9.0

Thanks to @bedmndsn for contributing direct device actions to both [pycloudedge #24](https://github.com/fradaloisio/pycloudedge/pull/24) and [cloudedge-ha #37](https://github.com/fradaloisio/cloudedge-ha/pull/37).

- Set `direct: true` in `cloudedge.set_parameter` to send a supported 800-series action through the cloud. Direct actions are off by default. Existing settings and PTZ controls keep their current behavior.
- Trigger a compatible treat dispenser with `PET_FEED` and the integer `1`. Experimental `PET_FEED_2` accepts a positive integer portion count and is unverified on hardware.
- Direct actions require one exact loaded device. Use its CloudEdge `device_id` when names repeat. Check the device before repeating a command if delivery is uncertain.

Requires Home Assistant 2026.9.4 or newer. Home Assistant installs pycloudedge 0.5.0 automatically. Restart Home Assistant after updating.

## 1.8.1

- Add German translations for setup, options, errors and repair notices. Thanks to @jojeji for [#36](https://github.com/fradaloisio/cloudedge-ha/pull/36).
- Automatically check that all translations match the English keys and placeholders.

Requires Home Assistant 2026.9.4 or newer. Restart Home Assistant after updating.

## 1.8.0

A special thank you to @jojeji for his contributions to both pycloudedge and cloudedge-ha, making SD card recording downloads and video password support possible.

### What's new

- Save SD card recordings as MP4 files with JPG previews when Home Assistant receives a motion or person alert. Use the `cloudedge_recording_saved` event in automations.
- Choose how long to keep clips, limit disk usage and set a minimum amount of free space. You can also fetch older clips on a schedule or run `cloudedge.sync_recordings` manually.
- Set a video password for each camera under **Configure**. Home Assistant shows a repair notice if a camera needs a password.
- Update to [pycloudedge 0.4.0](https://github.com/fradaloisio/pycloudedge/releases/tag/v0.4.0).

### Before enabling recordings

SD card downloads are experimental and **off by default**. Automatic backfill is also off by default. Support varies by camera firmware.

- Use a separate folder for each account. Cleanup applies to all matching clips in the selected folder.
- Listing recordings sends the device key and any video password in an unencrypted HTTP Basic header through the P2P tunnel. Only enable downloads if you trust the network path and any TURN relay.
- Fetching older clips can wake battery cameras and run longer than five minutes. Playback can briefly pause live view.

Requires Home Assistant 2026.9.4 or newer. Restart Home Assistant after updating.

## 1.7.0

- Add a Last alarm image entity and a `cloudedge_alarm_image_ready` event
  for notifications. During a burst the latest valid image wins. The idle
  camera preview returns to the product icon after one hour. Last alarm
  keeps its image until reload or restart.
- Recognize JPEG and PNG icons even when the CDN omits the image content type.
- Correct ambient temperature scaling for parameter 1008, including whole
  readings already in °C. See the README for the near-zero ambiguity.
- Show `stream_state` on Connection Status and refresh camera audio diagnostics
  during playback, including silence and missing frames.
- Choose CloudEdge or Cococam (experimental) when adding an account.
  Existing CloudEdge accounts keep their settings. Login errors now suggest
  checking the selected application and region.
- Update to [pycloudedge 0.3.0](https://github.com/fradaloisio/pycloudedge/releases/tag/v0.3.0)
  for doorbell wake and recovery after a signaling status timeout (0xC7).
  Device support varies by model.

Requires Home Assistant 2026.9.4 or newer. Restart Home Assistant after updating.

## 1.6.1

- Accept YAML mappings in `cloudedge.set_parameter` so structured IoT parameters such as `SMART_DET` can be set from actions and automations. See [issue #30](https://github.com/fradaloisio/cloudedge-ha/issues/30).

Requires Home Assistant 2026.9.4 or newer. Restart Home Assistant after updating.

## 1.6.0

- Fix live video startup with FFmpeg 9.1 for streams with or without camera audio.
- Refresh Parameters now succeeds when a battery device returns an empty IoT parameter list and preserves its last known settings.
- Doorbells that send several signed snapshot URLs in one alarm can now display the first image.
- Close transports when Home Assistant cancels entry setup during authentication.
- Update to pycloudedge 0.2.0 for P2P startup and login error handling.

Requires Home Assistant 2026.9.4 or newer. Restart Home Assistant after updating.

## 1.5.0

Adds configurable battery-camera live view limits, a repair for stream preloading and integration options, using pycloudedge 0.1.13.

Changes:
- Add options (Configure): refresh interval, a maximum live view time for battery cameras, session keepalives for battery cameras, and camera audio. Saving a change reloads the integration; saving without changes does not.
- Limit a battery camera's live view to 10 minutes by default, then let the camera rest: a dashboard left open no longer keeps it awake for good.
- Raise a repair issue when "Preload camera stream" is on for a battery camera, with a fix that turns it off and lets the unwatched stream end. Ignoring the issue lasts across reloads.
- Fix the Motion Sensitivity and Speaker Volume sensors, which failed as soon as they were enabled.
- Shorten the frozen picture after a camera stops answering from 90 to 60 seconds.
- Setup: spaces around the email are removed, and an address that is not an email is reported on its field instead of as a connection failure.
- "Enable debug logging" on the integration page now includes the pycloudedge library.
- A live session that ignored its stop request (possible with pycloudedge 0.1.12 when the stop came before the session started) is asked again as soon as it delivers anything, instead of keeping the camera streaming unwatched.
- The live stream no longer changes the coordinator's device data from its worker thread, and sensors are no longer rebuilt on every update that brings no new parameter.
- README: actions, the `cloudedge_event` event, debug logging from the UI and troubleshooting.
- Update pycloudedge to 0.1.13 for fragmented-video recovery, MQTT callback handling and authentication recovery after temporary credential-renewal failures.

Requirements: Home Assistant 2026.9.4 or newer. Restart Home Assistant after updating. Existing battery cameras use the new 10-minute live view limit by default; set it to `0` in Configure to remove the limit.

## 1.4.4

Fixes live streaming, account setup and camera diagnostics, using pycloudedge 0.1.12. Cameras that previously negotiated a relay connection without displaying video can now stream in Home Assistant.

Changes:
- Improve stream reconnects, profile selection, buffering, slow-viewer handling, decoder restarts and session cleanup.
- Include camera audio as AAC in the live stream and use the current live frame for snapshots without waking idle cameras.
- Correct dormant-camera status and expose battery, Wi-Fi and motion-detection attributes.
- Retry setup after temporary cloud failures and support accounts with owned/default and shared homes.
- Remove P2P secrets from entity attributes, service events and logs. Opening live view no longer changes the floodlight setting.

Requirements: Home Assistant 2026.9.4 or newer. Restart Home Assistant after updating.

Security note: upgrading does not erase secrets stored by earlier versions in recorder history, backups or shared logs. Follow the cleanup guidance in the README if affected.

Validation: 266 integration tests and 331 library tests; live checks on three cameras. The previously failing camera delivered H.264 at 2304×1296, with 1,292 frames and no reconnects during the Home Assistant check; the session stopped automatically afterwards.
