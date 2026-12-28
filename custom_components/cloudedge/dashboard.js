// A dashboard with all the CloudEdge cameras. Home Assistant offers it in
// Settings → Dashboards → Add dashboard. Plain JavaScript, no build step.

const TEXTS = {
  en: {
    cameras: "Cameras",
    move: "Watch and move",
    snapshot: "Take snapshot",
    refresh: "Refresh data",
    updateAll: "Update all cameras",
    description:
      "All your CloudEdge cameras: live video, battery, motion detection, and arrows to move those with a motor.",
  },
  it: {
    cameras: "Telecamere",
    move: "Guarda e muovi",
    snapshot: "Scatta foto",
    refresh: "Aggiorna dati",
    updateAll: "Aggiorna tutte le telecamere",
    description:
      "Tutte le tue telecamere CloudEdge: diretta, batteria, rilevamento del movimento e frecce per muovere quelle motorizzate.",
  },
  de: {
    cameras: "Kameras",
    move: "Ansehen und bewegen",
    snapshot: "Foto aufnehmen",
    refresh: "Daten abrufen",
    updateAll: "Alle Kameras aktualisieren",
    description:
      "Alle CloudEdge-Kameras: Live-Ansicht, Akku, Bewegungserkennung und Pfeile zum Bewegen der Kameras mit Motor.",
  },
};

const texts = (hass) => TEXTS[hass?.language?.split("-")[0]] ?? TEXTS.en;

function* videosIn(root) {
  for (const element of root.querySelectorAll("*")) {
    if (element.localName === "video") yield element;
    if (element.shadowRoot) yield* videosIn(element.shadowRoot);
  }
}

// An element for a picture-elements card with a live camera: a spinner and
// the state of the Live view sensor, in the user's language, until the video
// really plays. That is seconds after the stream has started.
class CloudEdgeLiveView extends HTMLElement {
  setConfig(config) {
    if (!config.entity) throw new Error("Set entity to a Live view sensor");
    this._entity = config.entity;
    if (this.shadowRoot) return;
    this.attachShadow({ mode: "open" }).innerHTML = `
      <style>
        :host { display: flex; flex-direction: column; align-items: center; gap: 8px; pointer-events: none; }
        [hidden] { display: none !important; }
        div { padding: 11px; border-radius: 50%; background: #212121; }
        div::after {
          content: ""; display: block; width: 26px; height: 26px; border-radius: 50%;
          border: 4px solid rgb(255 255 255 / 25%); border-top-color: white; animation: turn 1s linear infinite;
        }
        span { padding: 8px 12px; border-radius: 18px; background: #212121; color: white; white-space: nowrap; }
        @keyframes turn { to { transform: rotate(360deg); } }
      </style>
      <div></div><span></span>`;
  }

  set hass(hass) {
    this._hass = hass;
    this._update();
  }

  connectedCallback() {
    this._timer = setInterval(() => this._update(), 500);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
  }

  _update() {
    const sensor = this._hass?.states[this._entity];
    if (!sensor || !this.shadowRoot) return;
    if (sensor.state !== this._state) {
      this._state = sensor.state;
      this._since = Date.now();
      this._playing = false;
    }
    const streaming = sensor.state === "streaming";
    if (streaming && !this._playing) {
      const time = Math.max(0, ...[...videosIn(this.getRootNode())].map((video) => video.currentTime));
      // Give up after a while: the browser may not play it by itself.
      this._playing = time > this._time || Date.now() - this._since > 15000;
      this._time = time;
    }
    const [spinner, text] = this.shadowRoot.querySelectorAll("div, span");
    spinner.hidden = this._playing || ["retry_cooldown", "live_limit"].includes(sensor.state);
    text.hidden = streaming || sensor.state === "idle";
    text.textContent = this._hass.formatEntityState(sensor);
  }
}

const ARROWS = { up: ["12%", "50%"], down: ["88%", "50%"], left: ["50%", "8%"], right: ["50%", "92%"] };

// A tap is a small step, a long press a longer move.
const arrows = (camera) =>
  Object.entries(ARROWS).map(([direction, [top, left]]) => {
    const move = (options) => ({
      action: "perform-action",
      perform_action: "cloudedge.ptz",
      data: { ...camera, direction, ...options },
    });
    return {
      type: "icon",
      icon: `mdi:arrow-${direction}-bold`,
      style: { top, left, color: "white", background: "#212121", "border-radius": "50%", padding: "10px", "line-height": 0 },
      tap_action: move(),
      hold_action: move({ duration: 0.6 }),
    };
  });

class CloudEdgeDashboard extends HTMLElement {
  static registryDependencies = ["entities", "devices"];

  static getCreateSuggestions(hass) {
    return { title: texts(hass).cameras, icon: "mdi:cctv" };
  }

  static async generate(_config, hass) {
    // The full registry: a camera has a motor if it has the PTZ buttons,
    // even when they are disabled.
    const registry = await hass.callWS({ type: "config/entity_registry/list" });
    const entries = new Map(
      registry.filter((entry) => entry.platform === "cloudedge").map((entry) => [entry.unique_id, entry])
    );
    const visible = (entry) => entry && !entry.disabled_by && !entry.hidden_by;

    const cameras = [...entries.values()]
      .filter((entry) => entry.entity_id.startsWith("camera.") && visible(entry))
      .map((entry) => {
        const device = hass.devices[entry.device_id];
        const serial = entry.unique_id.slice("cloudedge_".length, -"_camera".length);
        const find = (key, prefix = "cloudedge_") => {
          const other = entries.get(`${prefix}${serial}_${key}`);
          return visible(other) ? other.entity_id : undefined;
        };
        const deviceId = hass.states[entry.entity_id]?.attributes.device_id;
        return {
          entity: entry.entity_id,
          name: device?.name_by_user || device?.name || entry.entity_id,
          path: entry.entity_id.split(".")[1],
          liveView: find("live_view"),
          battery: find("battery_level"),
          connection: find("connection_status"),
          motion: find("motion_detection") ?? find("motion_det_enable_switch"),
          snapshot: find("snapshot", ""),
          refresh: find("refresh_parameters", ""),
          motor: entries.has(`${serial}_ptz_up`),
          target: deviceId ? { device_id: deviceId } : { device_name: device?.name },
        };
      })
      .sort((a, b) => a.name.localeCompare(b.name));

    const tile = (entity, name, columns) =>
      entity
        ? [{ type: "tile", entity, name: hass.localize(`component.${name}.name`), grid_options: { columns } }]
        : [];

    const press = (buttons) => ({
      action: "perform-action",
      perform_action: "button.press",
      target: { entity_id: buttons },
    });

    // A tile that presses a button and tells, below its name, how it went.
    const pressTile = (button, name, icon, state) =>
      button
        ? [
            {
              type: "tile",
              name,
              icon,
              color: "primary",
              tap_action: press(button),
              icon_tap_action: press(button),
              grid_options: { columns: 6 },
              ...state,
            },
          ]
        : [];

    const snapshots = cameras.map((camera) => camera.snapshot).filter(Boolean);

    return {
      views: [
        {
          title: texts(hass).cameras,
          path: "cameras",
          type: "sections",
          badges:
            snapshots.length > 1
              ? [
                  {
                    type: "shortcut",
                    text: texts(hass).updateAll,
                    icon: "mdi:camera-burst",
                    tap_action: press(snapshots),
                  },
                ]
              : [],
          sections: cameras.map((camera) => ({
            type: "grid",
            cards: [
              {
                type: "picture-entity",
                entity: camera.entity,
                name: camera.name,
                show_state: false,
                camera_view: "auto",
                aspect_ratio: "16x9",
                tap_action: { action: "navigate", navigation_path: camera.path },
              },
              ...(camera.motor
                ? [
                    {
                      type: "shortcut",
                      label: texts(hass).move,
                      icon: "mdi:arrow-all",
                      tap_action: { action: "navigate", navigation_path: camera.path },
                      grid_options: { columns: 12 },
                    },
                  ]
                : []),
              // Taking a picture opens the live view for a moment: show its state.
              ...pressTile(camera.snapshot, texts(hass).snapshot, "mdi:camera", {
                entity: camera.liveView ?? camera.snapshot,
              }),
              // A snapshot reads the parameters too, which updates this button.
              ...pressTile(camera.refresh, texts(hass).refresh, "mdi:refresh", {
                entity: camera.refresh,
                state_content: "last_updated",
              }),
              ...tile(camera.battery, "sensor.entity_component.battery", 6),
              ...tile(camera.connection, "binary_sensor.entity_component.connectivity", camera.battery ? 6 : 12),
              ...tile(camera.motion, "camera.entity_component._.state_attributes.motion_detection", 12),
            ],
          })),
        },
        ...cameras.map((camera) => ({
          title: camera.name,
          path: camera.path,
          subview: true,
          type: "panel",
          cards: [
            {
              type: "picture-elements",
              camera_image: camera.entity,
              camera_view: "live",
              elements: [
                ...(camera.liveView
                  ? [{ type: "custom:cloudedge-live-view", entity: camera.liveView, style: { top: "50%", left: "50%" } }]
                  : []),
                ...(camera.motor ? arrows(camera.target) : []),
              ],
            },
          ],
        })),
      ],
    };
  }
}

// Home Assistant replaces the page's element registry while it starts, and
// forgets what was defined before: wait for its own main element.
await customElements.whenDefined("home-assistant");
customElements.define("ll-strategy-dashboard-cloudedge", CloudEdgeDashboard);
customElements.define("cloudedge-live-view", CloudEdgeLiveView);

window.customStrategies = window.customStrategies || [];
window.customStrategies.push({
  type: "cloudedge",
  strategyType: "dashboard",
  name: "CloudEdge",
  // Read when the dialog opens: by then the user's language is known.
  get description() {
    return texts(document.querySelector("home-assistant")?.hass).description;
  },
  documentationURL: "https://github.com/fradaloisio/cloudedge-ha#camera-dashboard",
});
