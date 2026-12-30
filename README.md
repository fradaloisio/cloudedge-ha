# CloudEdge Home Assistant Integration

A Home Assistant integration for cameras that work with the **CloudEdge**, **ieGeek Cam** or **Cococam** app, sold by brands such as ieGeek, ZOSI, ANRAN, COOAU and ZUMIMALL (see [Supported apps and cameras](#supported-apps-and-cameras)). This integration provides control and monitoring of your devices through Home Assistant.
The primary purpose of this integration is to enable **automation control** for your CloudEdge cameras. By integrating with Home Assistant, you can create powerful automations to manage your cameras based on your automations and routines such as automatically enable **motion detection** when the "Away from Home" mode is activated or nobody is detected at home.

> **Disclaimer**: This integration is currently in **beta**. While it provides an interface for interacting with CloudEdge cameras, there are some known and unknown issues (see the Beta Notice section) that will be addressed in future versions.

## Support the Project

If you find this library useful, consider supporting its development! Your contributions help maintain and improve the project.

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/I3I71LBUUU)

## Features

- 🎥 **Camera Integration**: Full camera entity support with device information
- 📡 **Live Streaming**: Experimental P2P live stream support for supported cameras
- 📊 **Sensor Monitoring**: Battery levels, WiFi strength, motion sensitivity, and more
- 🔧 **Device Control**: Switch entities for lights, motion detection, LED status, and notifications, plus night vision, speaker volume and motion sensitivity
- 🔔 **Doorbell**: Every press of the button is an event for your automations
- 🔍 **Complete Parameter Access**: All device parameters exposed as entities (disabled by default)
- 🔄 **Auto-refresh**: Configurable refresh intervals to keep device status current
- 🖥️ **Camera Dashboard**: Ready-made, with snapshots, live video and arrows for pan/tilt cameras
- 🏠 **Multi-home Support**: Supports devices across multiple homes/locations

## Supported apps and cameras

The integration signs in with the account of the app your camera is paired with:

| App | Support |
| --- | --- |
| **CloudEdge** | Yes |
| **ieGeek Cam** | Experimental |
| **Cococam** | Experimental |

The app matters, not the brand. Many brands sell cameras for the CloudEdge app.
These are some whose manual or support page names it:

| Brand | Models |
| --- | --- |
| **ANRAN** | Q01, Q03 Max, Q3 |
| **BOIFUN** | Bell J1 |
| **COOAU** | DC201, DD201, ZS-GQ1, ZS-GX5S |
| **Ctronics** | CT-WDB02 |
| **DEKCO** | DC2L |
| **Hiseeu** | C10, C10-TZ |
| **ieGeek** | Bell J1, Bell J5, DD201, Flight T4, S02, ZS-GQ1, ZS-GQ4, ZS-GX1S, ZS-GX2S, ZS-GX5, ZS-GX5S, ZY-E1 |
| **Jennov** | P31 |
| **SEHMUA** | L1 |
| **Victure** | VD300 |
| **XTU** | 2K Video Doorbell |
| **ZOSI** | A3, C1, C306 |
| **ZUMIMALL** | GX1S |

The list comes from manuals and support pages, not from tests with this
integration. The same brand can sell other cameras for a different app: check
which one your camera's manual names. Live video of some older battery cameras
and doorbells, such as the Victure VD300 and a Ctronics 2K doorbell, is
[experimental](#older-cameras).

This project is not affiliated with these brands.

## Important note about CloudEdge sessions

CloudEdge allows only **one active session per account**. If you log in to this integration using your main account, the CloudEdge app on your phone will be logged out. 

### Recommendation:
To avoid disruptions, it is recommended to:
1. Create a **second CloudEdge account**.
2. Share access to your homes/devices with this second account.
3. Use the second account credentials for this integration.

This ensures that your main account remains logged in on your phone while the integration operates independently.

If the integration's account logs in somewhere else, a notice in **Settings → Repairs** tells you.

## Installation

Home Assistant 2026.9.4 or newer is required: it is the release CI tests, and
live streaming relies on the PyAV version it ships.

If Home Assistant runs with an `http_proxy` environment variable, add
`127.0.0.1` to the lowercase `no_proxy` variable. Without it, the HLS live
view, live still images and recordings fail, and the proxy receives the
camera's local stream URL, secret included; the WebRTC live view is not
affected. Home Assistant opens that URL with FFmpeg, which reads only the
lowercase variables and compares `no_proxy` entries with the host name, so
`localhost` or `127.0.0.0/8` does not cover `127.0.0.1`. The integration logs
a warning when it detects this setup.

### Method 1: HACS (Recommended)

1. Open HACS in Home Assistant
2. Go to "Integrations"
3. Click the three dots in the top right corner and select "Custom repositories"
4. Add `https://github.com/fradaloisio/cloudedge-ha` as a custom repository
5. Select "Integration" as the category
6. Click "Add"
7. Search for "CloudEdge" and install
8. Restart Home Assistant

### Method 2: Manual Installation

1. Download the latest release from GitHub
2. Extract the files to your Home Assistant `custom_components` directory:
   ```
   custom_components/cloudedge/
   ```
3. Restart Home Assistant

## Configuration

After the restart, go to **Settings → Devices & services → Add integration**,
search for **CloudEdge** and enter the account's email, password and country.
Then add the [camera dashboard](#camera-dashboard), which shows all your cameras.

### Which app should I select?

In **Application**, choose the app you used to register the account.
The camera brand and country do not determine the app.

- **CloudEdge** is the default. Existing accounts keep their settings.
- **Cococam** is experimental. It uses the account and live streaming settings
  from [pycloudedge PR #6](https://github.com/fradaloisio/pycloudedge/pull/6).
  No technical IDs are required.
- **ieGeek** is experimental. Select it only for accounts registered in the
  ieGeek Cam app: ieGeek cameras also work with a CloudEdge account.

The selected app is saved per account and reused for reauthentication.
Existing manual profiles remain usable. Login errors 1017 and 1018 alone
cannot identify the app, so the integration never tries another app automatically.
Home Assistant installs [pycloudedge 0.7.0](https://pypi.org/project/pycloudedge/0.7.0/)
automatically. Restart Home Assistant after updating the integration.

To change the options later, open the CloudEdge integration there and select
**Configure**, then **Polling and live view**, **Save SD card recordings** (see
[Saving SD card recordings](#saving-sd-card-recordings)) or **Video password of
a camera** (see [Video password](#video-password)). Saving a change reloads the
integration.

| Option | Default | Effect |
| --- | --- | --- |
| Refresh interval | 5 minutes | How often device status and settings are read from the cloud. |
| Battery cameras: maximum live view time | 10 minutes | A battery camera's live view stops after this time and the camera rests (see [Battery cameras](#battery-cameras)). `0` removes the limit. |
| Battery cameras: keep streaming while someone is watching | On | Off lets the camera end each live window on its own after about 2 minutes; the picture then freezes for up to a minute while the next window opens. |
| Camera audio in live streams | On | Off gives a video-only stream, for example if playback stalls. |

## Camera dashboard

The integration comes with a dashboard for all your cameras, in English,
Italian and German:

![The dashboard with three cameras](images/dashboard.png)

To add it:

1. Open **Settings → Dashboards** and select **Add dashboard**.
2. Search for **CloudEdge**, or find it at the bottom under **Community
   dashboards**, and select it. Then select **Create**.

If CloudEdge is not listed, reload that page twice: after an update the
browser first shows the copy of the page it had saved.

To make it the first page of Home Assistant for all users, select **Set as
default** in its menu in **Settings → Dashboards**.

Opening the page does not wake any camera. From there:

| Select | What happens |
| --- | --- |
| A picture, or **Watch and move** | The live video opens. With a motor, it has four arrows: a tap is a small step, a long press a longer move. |
| **Take snapshot** | The camera wakes for a few seconds. Its picture is replaced and its data, such as the battery level, is read again. |
| **Refresh data** | The data is read again from the cloud, without waking the camera. |
| **Update all cameras** | Every camera takes a snapshot, as with **Take snapshot**. Shown with more than one camera. |

![The live video of a camera with a motor, with four arrows](images/live-view.png)

An open video keeps a battery camera awake (see
[Battery cameras](#battery-cameras)).

Cameras you add later appear by themselves. To change the cards, edit the
dashboard and select **Take control**: it becomes a normal dashboard, which no
longer follows your cameras.

### In a dashboard of your own

To have the live video with the arrows in another dashboard, add a **Manual**
card and replace the two entities and the device name with yours. While the
video is opening, `custom:cloudedge-live-view` says over the picture what is
happening:

```yaml
type: picture-elements
camera_image: camera.front_door_front_door
camera_view: live
elements:
  - type: custom:cloudedge-live-view
    entity: sensor.front_door_live_view
    style: {top: 50%, left: 50%}
  - type: icon
    icon: mdi:arrow-up-bold
    style: {top: 12%, left: 50%, color: white, background: black, border-radius: 50%, padding: 10px, line-height: 0}
    tap_action:
      action: perform-action
      perform_action: cloudedge.ptz
      data: {device_name: Front Door, direction: up}
  - type: icon
    icon: mdi:arrow-down-bold
    style: {top: 88%, left: 50%, color: white, background: black, border-radius: 50%, padding: 10px, line-height: 0}
    tap_action:
      action: perform-action
      perform_action: cloudedge.ptz
      data: {device_name: Front Door, direction: down}
  - type: icon
    icon: mdi:arrow-left-bold
    style: {top: 50%, left: 8%, color: white, background: black, border-radius: 50%, padding: 10px, line-height: 0}
    tap_action:
      action: perform-action
      perform_action: cloudedge.ptz
      data: {device_name: Front Door, direction: left}
  - type: icon
    icon: mdi:arrow-right-bold
    style: {top: 50%, left: 92%, color: white, background: black, border-radius: 50%, padding: 10px, line-height: 0}
    tap_action:
      action: perform-action
      perform_action: cloudedge.ptz
      data: {device_name: Front Door, direction: right}
```

## Actions and events

| Action | What it does |
| --- | --- |
| `cloudedge.set_parameter` | Sets an IoT parameter of a device, named like `MOTION_DET_ENABLE`. Set `direct: true` for 800-series action codes such as `PET_FEED` so the action reaches the device instead of only being stored server-side. |
| `cloudedge.get_device_info` | Fires a `cloudedge_device_info` event with the device's details, secrets redacted; `include_config` adds its parameters. |
| `cloudedge.refresh_device` | Reads one device again from the cloud, or every device when none is given. |
| `cloudedge.refresh_parameters` | Reads only a device's parameters again. |
| `cloudedge.get_coordinator_info` | Logs each account's refresh interval, last update and active live streams at INFO level. |
| `cloudedge.sync_recordings` | Downloads the SD card recordings of the last `days` days (1 to 7, default 1, never past the retention) that are missing in the recordings folder. Wakes battery cameras. Needs **Save SD card recordings**. |
| `cloudedge.ptz` | Turns a pan/tilt camera `up`, `down`, `left` or `right` for `duration` seconds (0.05 to 5, default 0.15), then stops it. Wakes battery cameras. |
| `cloudedge.clear_cache` | Deletes the saved CloudEdge session file. The current session goes on; the next login (after a restart, a reload or a rejected session) starts a new one, which logs the account out of the phone app. |

Devices are chosen by `device_name` or `device_id`; **Settings → Tools →
Actions** lists the fields of each action.

**Direct device actions are off by default.** On a compatible pet camera,
the following action dispenses a treat through the cloud. Replace the sample
name with an exact, unique device name. If names repeat, use the CloudEdge
`device_id` instead. It takes precedence over the name. Direct actions only
use devices already loaded in Home Assistant.

```yaml
action: cloudedge.set_parameter
data:
  device_name: "Pet Camera"
  parameter_name: PET_FEED
  value: 1
  direct: true
```

`PET_FEED` requires the integer `1`. For portion feeders, `PET_FEED_2` accepts
a positive integer and is experimental. The portion format has not been
verified on hardware. Direct commands are sent once. If a request times out,
check the device before repeating it.

Cameras that report a motor also have four **PTZ** buttons, one for each
direction. Each press is a small step; use `cloudedge.ptz` for longer moves:

```yaml
action: cloudedge.ptz
data:
  device_name: "Front Door"
  direction: left
  duration: 0.5
```

To move a camera while you watch it, use the arrows of the
[camera dashboard](#camera-dashboard).

Every push event from a camera (motion, person, visitor, package and the other
alarm types) also fires a `cloudedge_event` event with `device_id`, `serial_number`,
`device_name`, `event_type`, `event_code`, `message_id`, `is_motion` and
`alarm_image_url`. For example, to trigger an automation on any motion event:

```yaml
triggers:
  - trigger: event
    event_type: cloudedge_event
    event_data:
      is_motion: true
```

When the account logs in elsewhere, the event fires with the `event_type`
`Login elsewhere` and no camera.

For photo notifications, use [the alarm image example](#notify-with-the-alarm-photo).
The immediate event can precede the download. Its signed URL may expire and
should be kept private.

### Doorbell

A doorbell has a **Doorbell** entity, which records each press of its button.
In an automation, choose the trigger **Doorbell rang** and this entity, or write:

```yaml
triggers:
  - trigger: doorbell.rang
    target:
      entity_id: event.front_door_doorbell
```

If your doorbell has no **Doorbell** entity, press the button once and it
appears.

Nobody has tried this on a real doorbell yet. If a press does nothing, please
[open an issue](https://github.com/fradaloisio/cloudedge-ha/issues) with a
[debug log](#enable-debug-logging) of that moment.

### Night vision, volume, sensitivity and RGB light

The page of each camera in Home Assistant has the settings that the camera
reports. A change wakes a battery camera.

| Entity | What it does |
| --- | --- |
| **Night vision** | Color or black and white at night, with or without the light. The choices are those that the app has for that camera. |
| **Speaker volume** | From 0 to 100 %. |
| **Motion sensitivity** | A scale, or low, medium and high, as in the app. |
| **RGB light** | On and off, color, brightness and two effects. Not tried on a real camera yet. |

## Enable Debug Logging

Open the CloudEdge integration in **Settings → Devices & services** and select
**Enable debug logging**; disabling it downloads the log. This covers the
integration and the `pycloudedge` library. To keep debug logging across
restarts, add this to `configuration.yaml` instead:

```yaml
logger:
  default: warning
  logs:
    custom_components.cloudedge: debug
    cloudedge: debug
    pycloudedge: debug
```

## Troubleshooting

- **The phone app logs out, or the integration asks to sign in again**: the
  account has only one active session, see
  [Important note about CloudEdge sessions](#important-note-about-cloudedge-sessions).
- **A battery camera's live view stops and does not restart for a while**:
  the maximum live view time was reached and the camera rests, see
  [Battery cameras](#battery-cameras).
- **The HLS live view or still images fail while WebRTC works**: check the
  `no_proxy` note under [Installation](#installation).
- **A repair says "Preload camera stream" keeps a camera awake**: open it and
  submit to turn the preload off for that camera.

## Live Streaming

Supported cameras expose a Home Assistant `camera.*` entity with experimental
live streaming. A battery-powered camera is woken for the live view, which
takes a few seconds. While Home Assistant waits, the camera snapshot shows a
language-neutral animated loading indicator.
Incoming G.711 camera audio is included in the live stream as browser-compatible
AAC mono audio, unless it is turned off in the options.

If playback is silent, unmute the player and check `stream_audio_state` in
the camera attributes while streaming. It reports `disabled` when the option
is off, `unavailable` when the audio pipe could not be created and `idle`
outside a live view. During playback the integration checks for changes
once a second and refreshes changing counters every five seconds.
Over the last five seconds, `no_frames` means the camera
delivered no audio, `silence` means all samples were digital zero and
`receiving` means at least one sample was nonzero. An AAC track alone can
contain silence inserted by the integration to keep playback in sync.

### Battery cameras

A battery camera stays awake, and streams, for as long as a viewer is
connected. A dashboard card left open on a tablet counts as a viewer, and so
does Home Assistant's **Preload camera stream** setting, which keeps the
stream open with nobody watching. Either can drain the battery in hours.

To limit the damage:

- A battery camera's live view stops after 10 minutes (the *maximum live view
  time* option). The camera then rests for 1 minute. If the limit is reached
  again in a view that started less than 10 minutes after the rest ended (a
  viewer that stayed connected reconnects at once), the rest doubles each
  time, up to 1 hour. While the camera rests, `stream_state` reads `live_limit` and
  `stream_live_limit_rest` shows the seconds left; Home Assistant's stream
  errors in the log during a rest are expected.
- A view that ends because the viewers left, or a change of the Stream
  profile, starts again from the 1 minute rest. Changing the Stream profile
  also ends a rest in progress.
- Do not turn on **Preload camera stream** for a battery camera. If it is on,
  the integration raises a repair issue in **Settings → Repairs** that can
  turn it off for you.

A camera counts as battery-powered when it reports a battery level. All
[older cameras](#older-cameras) count too: they report nothing.

Each camera also exposes a **Stream profile** select entity:

- `Auto`: starts with the camera's own default stream, the one the CloudEdge
  app opens (adaptive stream `105` when supported). If the live stream is
  degraded it falls back to the `SD` stream, but only when that stream is
  lighter: a camera whose default already is its smallest profile stays on it.
- `HD`: uses the adaptive stream when supported, otherwise the camera's
  largest advertised resolution.
- `SD`: uses the camera's smallest advertised resolution, never larger than
  `HD`.

Some battery cameras advertise their smallest profile first. Earlier versions
treated that first profile as the main stream, so on those cameras `HD` and
`SD` were swapped and a degraded `Auto` stream moved to the largest one.

Depending on the model these choices map to legacy IDs `0/1` or to modern
profile IDs `100`–`105`; a camera with a single available stream uses it for
every choice. The active and available IDs are shown in the camera
diagnostic attributes.

Use `HD` when you want the best quality and the connection is stable. Use `SD`
when the stream is choppy, stalls, or the camera is on a slower connection.

Stream diagnostics report `streaming` only after a usable video keyframe arrives.
If a connection is established but produces no video, the integration retries
with a bounded recovery window. After four attempts in a row without video,
automatic retries pause for 60 seconds, doubling with each further failed
attempt up to 10 minutes; `stream_state` then reads `retry_cooldown` and
`stream_retry_cooldown` shows the seconds left. Changing the Stream profile
ends the pause; once video arrives again, a later pause starts again from 60
seconds. Changing profiles reopens
the decoder when the video format changes. Battery-camera wake time and
live-view limits still depend on the device.

After a short network pause the live video catches up with about one second
of fast-forward instead of staying behind; during a longer pause, such as a
battery camera reconnecting, the last keyframe stays on screen, and video
resumes from the camera's next keyframe.

Opening the live view no longer changes any camera setting. Earlier versions
turned IoT parameter `167` on for each live view and off afterwards; on
floodlight cameras that parameter is the front light switch, so viewing could
switch the light and overwrite its setting. The `stream_live_switch` diagnostic
attribute has been removed.

Earlier versions exposed the camera's P2P secrets: `host_key` in the attributes
of the `Status` sensor (`sensor.<device>_status`), and the P2P credentials in
the log and in the `cloudedge_device_info` event of the
`cloudedge.get_device_info` service. The attribute has been removed, the
service output is redacted, and the secret IoT parameters `3`, `21` and `217`
(device key, safe password, video password) no longer become sensors. Updating
does not remove what the recorder already stored, nor what backups made before
the update contain: purge the history of those
`Status` sensors, and of any `Device key`, `Safe password` or `Video password`
sensor you had enabled, with `recorder.purge_entities`, then delete the
leftover secret sensors. Old `cloudedge_device_info` events expire with the
recorder history (10 days by default); to remove them now, exclude that event
type (`exclude: event_types`) in the `recorder` configuration and run
`recorder.purge` with `apply_filter: true`. Treat logs you have already shared
as compromised (earlier versions also logged the service output at INFO level),
and pair the camera again if you published them.

### Older cameras

Some cameras, many of them battery cameras and doorbells of 2020 and 2021, use
an older kind of video connection. Their `camera.*` entity has the attribute
`stream_transport: ppcs`. Live video from them is new and **experimental**: it
was developed without such a camera at hand.

- Home Assistant must reach the camera directly, as on the same network. In
  Docker, use `network_mode: host` if the camera is not found.
- They have live video and snapshots, but the recordings on their SD card
  cannot be downloaded.

If the picture stays black, turn on [debug logging](#enable-debug-logging), open
the live view for two minutes and add the log lines that contain `PPCS` to
[issue 27](https://github.com/fradaloisio/cloudedge-ha/issues/27). They hold no
password or key; take out the camera's serial number where it shows up.

## Saving SD card recordings

Experimental, off by default. Support may vary by camera firmware.

Use a separate recordings folder for each account. Retention and size limits
apply to all matching clips in that folder, including those from other accounts.

When a camera reports motion or a person, Home Assistant opens the camera's
P2P session right away, while the camera is awake and recording. Every few
seconds it asks the camera for its recordings of the day. The camera lists a
recording once it has finished it. As soon as one that starts with the event
is listed, Home Assistant plays it back in the same session, saves it as MP4
with a JPG thumbnail and fires `cloudedge_recording_saved`. Pushes for the
same recording (motion and person) are one event. The camera's clock may be
off by a few seconds, so a recording that started up to 20 seconds before a
push counts as its recording: if the camera recorded without a push of its
own just before, that recording is saved instead of the push's own one,
which the backfill or `cloudedge.sync_recordings` then fetches. If no recording is listed
within a minute of the last push, it gives up. Further pushes during that
time are handled in the same session. Between polling cycles the job checks a
five-minute limit. When it reaches the limit, the camera rests for a minute
and ignores pushes. Fetching older recordings can exceed this limit.
A camera that fails three times in a row (for example a missing video password)
is left alone for a minute, doubling up to 30 minutes, before the next push tries again.

The MP4 keeps the camera's own frame timestamps, so it plays at the speed it
was recorded. The video is copied as the camera sent it (H.264 or HEVC), the
audio converted to AAC. The integration checks for missing frames and
retries incomplete playback while following an event. A long clip can still be
truncated at the video buffer limit. If a clip is missing after a write error, use
`cloudedge.sync_recordings` to retry.

The camera's clock runs in local time; its time zone is taken to be Home
Assistant's.

Live view has priority, and Home Assistant does not open a second session to
a camera. During a live view the download uses the live session, and the
picture pauses while a clip is played back (about as long as the clip, plus
a few seconds).
Only the event's own recordings of up to 45 seconds are fetched that way. A
longer one is fetched if the live view ends while the event is still being
followed (a minute after the last push); otherwise only the backfill or
`cloudedge.sync_recordings` fetches it. A live view that starts during a
download ends the download's own session first, waiting up to 5 seconds for
it to close, and the download continues in the live one.

Files: `<folder>/<camera>_<serial end>/<YYYY-MM-DD>/<YYYY-MM-DD_HH-MM-SS>.mp4`
and `.jpg`, in the camera's local time, for example
`/media/cloudedge/garden_a1b2c3/2026-12-18/2026-12-18_07-20-05.mp4`. Below
`/media` they show up in the media browser. Renaming a camera changes its
folder: the backfill then fetches its kept recordings again.

| Option | Default | Effect |
| --- | --- | --- |
| Save SD card recordings | Off | Turns the feature on. |
| Folder | `/media/cloudedge` | Must be a folder Home Assistant may write to. |
| Keep recordings | 7 days | `0` keeps them without an age limit. |
| Maximum folder size | 0 GB | The oldest recordings are deleted first, and none older is fetched while the folder is full. `0` removes the limit. |
| Minimum free disk space | 1024 MB | Below this, no recording is saved and a repair issue appears. |
| Save audio | On | |
| Also fetch older recordings | Off | Off: only the recordings of events Home Assistant received. If Home Assistant was offline, those recordings stay on the SD card. On: the other recordings of the event's day too, and on a schedule the missing ones of the kept days (at most 7). Backfill skips an active live view. A live view started during a download may briefly pause. Wakes battery cameras. |
| Fetch older recordings every | 24 hours | `0` turns the schedule off. |

Clean-up runs after every saved clip and once a day. The
`cloudedge_recording_saved` event carries `serial_number`, `device_name`,
`path`, `media_content_id` (`null` outside the media folders),
`thumbnail_path` (`null` without a thumbnail), `start`, `end` and `duration`
(seconds).

> **Security warning:** listing the recordings sends the camera's full device
> key and, if set, its video password in an HTTP Basic header. The P2P tunnel
> carries this header without encryption: anyone who can read the UDP
> payload, including a TURN relay, can recover them. Only turn this on if you
> trust the network path and any relay involved. See the
> [pycloudedge README](https://github.com/fradaloisio/pycloudedge#sd-card-recordings-experimental).

### Video password

A video password set for a camera in the CloudEdge app protects its video
stream. Without it, the camera ignores Home Assistant: no live view and no
recordings. The cloud only reports that a password is set, not the password,
so Home Assistant raises a repair issue for such a camera. Enter the password
under **Configure → Video password of a camera**; an empty field removes it.
The password is stored in the config entry, like the account password.

## Status, snapshots and startup

- Ambient temperature (parameter `1008`) can arrive in degrees or
  millidegrees without an explicit unit. Each sensor treats readings as °C
  until it sees a value outside −100 to +100. It then uses millidegrees until
  reload, including when crossing zero. A millidegree device starting within
  ±0.1 °C of freezing is ambiguous until it leaves that range. Check
  `raw_value` when diagnosing these devices. Device temperature (`1012`),
  humidity and history are unchanged.
- The **Last alarm** image entity holds the most recent valid JPEG in memory
  until reload or restart. The camera preview waits up to three seconds for
  a pending alarm photo and uses it for up to an hour when idle. Then it shows
  the last snapshot again or, without one, the product icon.
- The **Take snapshot** button of each camera replaces the camera preview with
  a new picture, until a later alarm, reload or restart. During a live view
  the picture comes from that stream. Otherwise the camera wakes only for the
  picture, taken at its `SD` resolution to save battery. The button then reads
  the camera's parameters again. To save a file in an automation, press the
  button and then use the `camera.snapshot` action.
- The `Connection Status` sensor follows the CloudEdge cloud status: a
  sleeping battery camera reads `dormancy`. A movement or a live view sets it
  to `online`. The integration asks the cloud again 30 seconds after that, or
  later if it is still downloading the recording. Earlier versions showed `offline`
  for sleeping cameras from the second refresh on, so automations triggered by
  `offline` could fire while a camera was only asleep. The integration no
  longer pings cameras on the local network. The sensor's `stream_state`
  attribute reports live view startup separately from the cloud status.
- The **Live view** sensor of each camera says how far its live view has got,
  in English, Italian or German. Automations use the untranslated states:
  `idle`, `starting`, `waking`, `connecting`, `reconnecting`, `streaming`,
  `no_video` (the last live view ended without any), `retry_cooldown` and
  `live_limit` (see [Live Streaming](#live-streaming) for both pauses).
- While a live view is streaming, the camera's still image (dashboard cards,
  notifications through `/api/camera_proxy`) is the current live frame.
  While connecting, the camera shows an animated loading indicator. If it
  cannot render the indicator, it falls back to the last snapshot, alarm
  photo or product picture. Requesting a still never starts a stream or wakes
  a sleeping camera.
- Camera attributes such as `battery_percent`, `wifi_strength` and
  `motion_det_enable` are now published; earlier versions never showed them.
- The `cloudedge_device_info` event of `cloudedge.get_device_info` now
  includes the device configuration, and an alarm snapshot no longer makes the
  recorder drop the event.
- If CloudEdge cannot be reached when Home Assistant starts, Home Assistant
  retries the integration's setup after 5, 10, 20 seconds and so on, up to
  every 10 minutes. Earlier versions loaded without entities and waited for
  the next refresh interval.

## Development and streaming tests

Use Python 3.14 and install `requirements-dev.txt`. Media regression tests also
need an `ffmpeg` executable with H.264, HEVC and AAC support. The tests generate
their own video and do not require camera credentials:

```sh
python -m pip install -r requirements-dev.txt
python -m pytest tests/ -p no:cacheprovider
```

CI runs the suite on the Home Assistant release pinned in
`requirements-dev.txt`, which is also the minimum declared in `hacs.json`.
Raise both together.

When testing changes in both repositories, install the corresponding local
`pycloudedge` checkout in this development environment, or place it on
`PYTHONPATH`. During release preparation, install the local library wheel before
`requirements-dev.txt` when its pinned version is not yet on PyPI. Publish the
library before publishing the integration that requires it. Both `manifest.json`
and `requirements-dev.txt` must pin the same library version.

See [Release preparation](RELEASE.md) for the 1.11.0 / 0.7.0 release,
local artifact validation and publication order.

### Test with Docker

Keep the `pycloudedge` checkout next to this repository. The development Compose
uses Home Assistant 2026.9.4, mounts this integration directly, and installs the
adjacent library's current source at each container start. Its local package
version matches the integration manifest so HA retains the development build.
Account settings and recordings stay in the ignored `ha-config/` directory.

```sh
cd cloudedge-ha
docker compose up -d --force-recreate
docker compose logs -f homeassistant
```

Open `http://localhost:8123`. After editing either checkout, use
`docker compose restart homeassistant` to reload both. The Compose file preserves
host networking for the P2P transport; on macOS it uses the Docker VM's network.
With Colima, port forwarding must expose the VM's port 8123 to the host. Stop the
test environment with `docker compose down` (the configuration directory remains).

To test this integration without an adjacent library checkout, use Docker
Compose 2.24.4 or newer. Home Assistant installs the published version of
`pycloudedge` pinned in `manifest.json` when it loads the integration.

```sh
docker compose -f docker-compose.yml -f docker-compose.review.yml up -d --force-recreate
```

## Automation Examples

One of the main goals of this integration is making CloudEdge cameras useful inside Home Assistant automations.
In a typical setup you will use:

- `binary_sensor.*_motion` entities as triggers
- `event.*_doorbell` entities as triggers when someone presses the button
- `image.*` entities to attach the last alarm photo to a notification
- `switch.*_motion_detection` entities to enable or disable motion detection
- `button.*_take_snapshot` entities to wake a camera and update its picture and data

Replace the example entity IDs and notification service below with your own names from **Settings → Tools**.

### Notify with the alarm photo

Use the serial number shown on the camera entity and the actual **Last alarm**
entity ID from your installation. The Companion App retrieves the JPEG through
Home Assistant. No camera wake or new live stream is needed.

```yaml
alias: CloudEdge alarm photo
triggers:
  - trigger: event
    event_type: cloudedge_alarm_image_ready
    event_data:
      serial_number: "YOUR_CAMERA_SERIAL"
actions:
  - action: notify.mobile_app_XXX
    data:
      title: "{{ trigger.event.data.device_name }}"
      message: "{{ trigger.event.data.event_type }}"
      data:
        image: "/api/image_proxy/image.balcony_last_alarm"
mode: queued
```

Only fully decoded JPEGs trigger this event. A failed download cannot
discard a valid photo still in flight. A late photo from an older event
cannot overwrite a newer valid image. The event carries the same
device and event metadata as `cloudedge_event`, without the signed URL.
The entity always serves the latest photo, so a newer alarm can replace the
image before a phone downloads it. If you also need alerts for events
without a photo, keep a separate `cloudedge_event` automation.

### Away From Home example

If you use an `input_boolean`, presence automation, or alarm mode helper, you can arm all cameras at once by enabling motion detection when nobody is home.

The exact `switch.*_motion_detection` entity IDs may differ depending on your device names, so confirm them in **Settings → Tools → States** before copying this example.

```yaml
input_boolean:
  away_from_home:
    name: Away From Home
    icon: mdi:home-export-outline

automation:
  - alias: CloudEdge - Enable motion detection on all cameras when away
    trigger:
      - platform: state
        entity_id: input_boolean.away_from_home
        to: "on"
    action:
      - service: switch.turn_on
        target:
          entity_id:
            - switch.balcony_motion_detection
            - switch.garage_motion_detection
            - switch.backyard_motion_detection
    mode: single

  - alias: CloudEdge - Disable motion detection on all cameras when back home
    trigger:
      - platform: state
        entity_id: input_boolean.away_from_home
        to: "off"
    action:
      - service: switch.turn_off
        target:
          entity_id:
            - switch.balcony_motion_detection
            - switch.garage_motion_detection
            - switch.backyard_motion_detection
    mode: single
```

## Beta Notice

This integration is currently in **beta**. While it provides an interface for interacting with CloudEdge cameras, there are some known and unknown issues that will be addressed in future versions:

- **Data of sleeping cameras**: The cloud keeps what a sleeping camera last sent, so its battery level and other readings can be old. **Take snapshot** wakes the camera and reads them again. This does not impact device control.
- **Streaming support**: Live streaming is experimental. It depends on CloudEdge P2P behavior and may be less smooth than the official mobile app on some accounts or regions.

We appreciate your understanding and welcome feedback to improve the integration.
