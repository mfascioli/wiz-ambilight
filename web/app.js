"use strict";

/* Wiz Ambilight panel. One dependency-free script: it renders the
   Ableton-style shell, talks to the loopback panel API and draws the EQ,
   dynamics and activity canvases. The server snapshot is the source of truth;
   a short local guard keeps a drag from being overwritten by the next poll. */
(() => {
  const $ = (id) => document.getElementById(id);
  const TOKEN = document.querySelector('meta[name="wiz-token"]')?.content || "";
  const MINUS = "\u2212";

  const GROUP_COLORS = ["#fcbe11", "#2dd4bf", "#38bdf8", "#c084fc", "#f87171", "#facc15", "#4ade80", "#fb923c"];
  const PALETTE = ["#ff5a3c", "#fcbe11", "#7ad66b", "#38bdf8", "#a78bfa", "#f472b6", "#2dd4bf", "#fb923c"];
  const EQ_TYPES = ["bell", "bandpass", "highpass", "lowpass", "notch", "flat"];
  const EQ_GAIN_TYPES = new Set(["bell", "bandpass", "highpass", "lowpass", "notch", "flat"]);
  const EQ_CUT_TYPES = new Set(["highpass", "lowpass"]);
  const EQ_SLOPE_TYPES = new Set(["highpass", "lowpass", "bandpass"]);
  const TYPE_LABEL = {
    highpass: "Low cut",
    bandpass: "Band pass",
    bell: "Bell",
    notch: "Notch",
    lowpass: "High cut",
    flat: "Flat",
  };
  const TYPE_SHORT = {
    highpass: "LO CUT",
    bandpass: "BAND",
    bell: "BELL",
    notch: "NOTCH",
    lowpass: "HI CUT",
    flat: "FLAT",
  };
  const EQ_ICONS = {
    highpass: '<path d="M2 13 L6 9 Q10 2 22 2"/>',
    lowpass: '<path d="M2 2 Q14 2 18 9 L22 13"/>',
    bell: '<path d="M2 11 Q8 3 12 3 Q16 3 22 11"/>',
    notch: '<path d="M2 4 L8 4 Q11 4 12 12 Q13 4 16 4 L22 4"/>',
    bandpass: '<path d="M2 11 Q7 3 9 3 L15 3 Q17 3 22 11"/>',
    flat: '<path d="M2 8 L22 8"/>',
  };
  const SAMPLING_OPTIONS = [
    ["auto", "Auto — follows the video"],
    ["lean", "Lean — 48 grid · 10 fps"],
    ["balanced", "Balanced — 80 grid · 15 fps"],
    ["quality", "Quality — 120 grid · 30 fps"],
    ["manual", "Manual — explicit flags"],
  ];
  const COMP_DEFAULTS = { threshold: -18, punch: 3, attack: 1, release: 55 };
  const GROUP_UI_KEY = "wiz.groups.ui.v1";
  const EQ_MEMORY_KEY = "wiz.eq.memory.v1";

  const esc = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    })[ch]);
  function setText(node, value) {
    if (!node) return;
    const text = String(value);
    if (node.textContent !== text) node.textContent = text;
  }

  function setVar(node, prop, value) {
    if (!node) return;
    if (node.style.getPropertyValue(prop) !== value) node.style.setProperty(prop, value);
  }

  function setAttr(node, name, value) {
    if (!node) return;
    const text = String(value);
    if (node.getAttribute(name) !== text) node.setAttribute(name, text);
  }

  function paintColors(root = document) {
    root.querySelectorAll("[data-c]").forEach((node) => {
      if (node.dataset.c && node.style.getPropertyValue("--c") !== node.dataset.c) {
        node.style.setProperty("--c", node.dataset.c);
      }
    });
  }
  const hex = (value, fallback) => (/^#[0-9a-fA-F]{6}$/.test(String(value || "")) ? value : fallback);
  const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
  const round1 = (value) => Math.round(Number(value) * 10) / 10;
  const loadJson = (key, fallback) => {
    try {
      const value = JSON.parse(localStorage.getItem(key) || "null");
      return value && typeof value === "object" ? value : fallback;
    } catch (_) {
      return fallback;
    }
  };
  const saveJson = (key, value) => {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch (_) {
      /* private mode */
    }
  };

  const state = {
    snapshot: null,
    selectedIp: null,
    selectedGroup: null,
    lightFilter: "all",
    popoverIp: null,
    shaperMode: "follow",
    online: true,
    groupUi: loadJson(GROUP_UI_KEY, {}),
    eq: {
      bands: [],
      selected: 0,
      scale: 100,
      adaptive: true,
      pending: false,
      pendingSave: null,
      groupEdits: {},
      scheduled: 0,
      dragging: null,
      rowDrag: null,
      signature: "",
      memories: loadJson(EQ_MEMORY_KEY, {}),
      memory: "",
    },
    comp: { ...COMP_DEFAULTS },
    compScope: "global",
    eqScope: "global",
    control: { temp: 3000, speed: 100, target: "" },
    meter: { at: 0, active: false, db: null, rms: null, peak: null, bands: [] },
    perf: [],
    perfAt: 0,
    dialogs: { group: null, scene: null },
    rangeDrag: false,
    closed: false,
  };

  // ------------------------------------------------------------------ api

  function toast(message, isError) {
    const node = $("toast");
    node.textContent = message;
    node.classList.toggle("error", Boolean(isError));
    node.classList.remove("hidden");
    window.clearTimeout(toast.timer);
    toast.timer = window.setTimeout(() => node.classList.add("hidden"), 4600);
  }

  async function api(path, body) {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Wiz-Token": TOKEN },
      body: JSON.stringify(body || {}),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 403) {
        throw new Error("The panel was restarted or the token changed — reload the page.");
      }
      throw new Error(data.error || `Request failed (${response.status})`);
    }
    return data;
  }

  let actionQueue = Promise.resolve();

  // Actions are serialized, never dropped: a second click during a request
  // waits for the first response instead of disappearing. The `after` step
  // runs inside the same slot so a refresh cannot land out of order.
  function action(path, body, message, button, after) {
    const task = async () => {
      const original = button ? button.textContent : null;
      if (button) {
        button.disabled = true;
        button.textContent = "…";
      }
      try {
        const data = await api(path, body);
        if (data && data.config) applySnapshot(data);
        if (after) await after(data);
        if (message) toast(message);
        if (data && data.warning) toast(data.warning, true);
        return data;
      } catch (error) {
        toast(error.message, true);
        return null;
      } finally {
        if (button) {
          button.disabled = false;
          if (original !== null) button.textContent = original;
        }
      }
    };
    const run = actionQueue.then(task, task);
    actionQueue = run.catch(() => {});
    return run;
  }

  // Snapshot-diff (R6c): top-level payload paths excluded from the
  // structural hash because they change without invalidating any render —
  // `resources` (cpu/ram/udp/fps figures, refreshed by the directed perf
  // path in the skip branch below) and `lux` (its `age` ticks every poll;
  // the readout is refreshed by updateLuxReadout on the same path).
  // `crazy.remaining` (countdown) is dropped to active/target, and
  // lights[].power is quantized to display precision (0.1 W), matching the
  // hardware-list signature. Everything else — config, lights (dimming/
  // hex included: they drive popover/mapper colours), tracks, mix, bands,
  // scenes, session/log, static catalogues — stays in the hash, so any
  // visible change still re-renders with the same timing as before.
  const VOLATILE_SNAPSHOT_PATHS = ["resources", "lux", "director"];

  function stableStringify(value) {
    if (value === null || typeof value !== "object") return JSON.stringify(value) ?? "null";
    if (Array.isArray(value)) return `[${value.map(stableStringify).join(",")}]`;
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${stableStringify(value[key])}`).join(",")}}`;
  }

  function snapshotHash(data) {
    const copy = {};
    for (const key of Object.keys(data || {})) {
      if (VOLATILE_SNAPSHOT_PATHS.includes(key)) continue;
      if (key === "lights" && Array.isArray(data[key])) {
        copy[key] = data[key].map((light) => {
          if (!light || typeof light !== "object") return light;
          const watts = Number(light.power);
          return light.power != null && Number.isFinite(watts)
            ? { ...light, power: Math.round(watts * 10) / 10 }
            : light;
        });
      } else if (key === "crazy" && data[key] && typeof data[key] === "object") {
        copy[key] = { active: Boolean(data[key].active), target: data[key].target ?? null };
      } else {
        copy[key] = data[key];
      }
    }
    return stableStringify(copy);
  }

  let lastSnapshotHash = null;

  function applySnapshot(data) {
    if (!data || !data.config) return;
    state.snapshot = data;
    if (data.warning) toast(data.warning, true);
    if (!state.selectedIp || !data.lights.some((light) => light.ip === state.selectedIp)) {
      state.selectedIp = data.lights[0]?.ip || null;
    }
    if (state.popoverIp && !data.lights.some((light) => light.ip === state.popoverIp)) {
      state.popoverIp = null;
    }
    if (state.selectedGroup && !data.config.groups?.[state.selectedGroup]) {
      const vanished = state.selectedGroup;
      // External disappearance: cancel only that group's pending EQ
      // save (GLOBAL and other groups survive) and discard its edit
      // record. An already in-flight write reconciles when it
      // settles — persistEq re-checks the group before sending, and
      // the server's unknown-group rejection is the backstop. The
      // setter returns GROUP scope to GLOBAL; a later renderGroupBus
      // fallback selection never re-enters GROUP.
      cancelEqPending(vanished);
      discardGroupEqEdits(vanished);
      setSelectedGroup(null);
    }
    syncEqFromSnapshot();
    syncCompFromSnapshot();
    const hash = snapshotHash(data);
    if (hash === lastSnapshotHash) {
      // Identical structure: skip the render pass and run only the
      // directed volatile updates (perf figures + lux readout).
      if (typeof updateTransportPerf === "function") updateTransportPerf();
      if (typeof updateLuxReadout === "function") updateLuxReadout();
      if (typeof updateDirectorReadout === "function") updateDirectorReadout();
      return;
    }
    lastSnapshotHash = hash;
    renderAll();
  }

  // --------------------------------------------------------------- helpers

  function config() {
    return state.snapshot?.config || {};
  }

  function lights() {
    return state.snapshot?.lights || [];
  }

  function lightByIp(ip) {
    return lights().find((light) => light.ip === ip) || null;
  }

  function rangeOrderedLights() {
    return lights()
      .map((light, index) => ({ light, index }))
      .sort((a, b) => {
        const order = Number(a.light.range_order) - Number(b.light.range_order);
        return Number.isFinite(order) && order !== 0 ? order : a.index - b.index;
      })
      .map(({ light }) => light);
  }

  function rangeRank(ip) {
    return rangeOrderedLights().findIndex((light) => light.ip === ip);
  }

  async function moveRangeLight(ip, direction) {
    const order = rangeOrderedLights().map((light) => light.ip);
    const index = order.indexOf(ip);
    const target = index + direction;
    if (index < 0 || target < 0 || target >= order.length) return;
    [order[index], order[target]] = [order[target], order[index]];
    await action(
      "/api/range-order",
      { order },
      `Range order ${target < index ? "moved up" : "moved down"}`,
    );
  }

  function selectedLight() {
    return lightByIp(state.selectedIp) || lights()[0] || null;
  }

  function mix() {
    return state.snapshot?.mix || { clip: null, groups: {} };
  }

  function tracks() {
    return state.snapshot?.tracks || [];
  }

  function trackByIp(ip) {
    return tracks().find((track) => track.ip === ip) || null;
  }

  function groupBus(name) {
    return (mix().groups || {})[name] || {};
  }

  function held(ip) {
    return Boolean(trackByIp(ip)?.hold);
  }

  function hexToRgb(value) {
    const text = String(value || "").replace("#", "");
    if (!/^[0-9a-fA-F]{6}$/.test(text)) return [255, 255, 255];
    return [0, 2, 4].map((offset) => parseInt(text.slice(offset, offset + 2), 16));
  }

  function groups() {
    const cfg = config();
    const colors = cfg.group_colors || {};
    const dims = cfg.group_dims || {};
    return Object.entries(cfg.groups || {}).map(([name, ips], index) => {
      const bus = groupBus(name);
      // A missing bus entry keeps the previous config trim, so an install
      // without mix.json behaves exactly as before Stage 0.
      const trim = Number.isFinite(Number(bus.gain))
        ? clamp(Number(bus.gain) * 100, 0, 200)
        : clamp(Number(dims[name] ?? 100), 0, 100);
      return {
        name,
        ips: Array.isArray(ips) ? ips : [],
        color: hex(colors[name], GROUP_COLORS[index % GROUP_COLORS.length]),
        dim: Math.round(clamp(trim, 0, 100)),
        gain: Number.isFinite(Number(bus.gain)) ? clamp(Number(bus.gain), 0, 2) : clamp(Number(dims[name] ?? 100) / 100, 0, 2),
        mute: Boolean(bus.mute),
        solo: Boolean(bus.solo),
        hue: Number(bus.hue) || 0,
        sat: Number.isFinite(Number(bus.sat)) ? Number(bus.sat) : 1,
      };
    });
  }

  function groupByName(name) {
    return groups().find((group) => group.name === name) || null;
  }

  function groupOfIp(ip) {
    return groups().find((group) => group.ips.includes(ip)) || null;
  }

  function ungrouped() {
    const member = new Set(groups().flatMap((group) => group.ips));
    return lights().filter((light) => !member.has(light.ip));
  }

  function controlTarget() {
    const value = state.control.target || state.selectedIp || "all";
    if (value === "all") return "all";
    if (value.startsWith("group:")) return groupByName(value.slice(6)) ? value : "all";
    return lightByIp(value) ? value : "all";
  }

  function controlTargetName() {
    const target = controlTarget();
    if (target === "all") return "all bulbs";
    if (target.startsWith("group:")) return target.slice(6);
    const light = lightByIp(target);
    return light ? light.name || light.ip : "all bulbs";
  }

  function controlTargetLights() {
    const target = controlTarget();
    if (target === "all") return lights();
    if (target.startsWith("group:")) {
      const group = groupByName(target.slice(6));
      const member = new Set(group ? group.ips : []);
      return lights().filter((light) => member.has(light.ip));
    }
    return lights().filter((light) => light.ip === target);
  }

  function groupUi(name) {
    if (!state.groupUi[name]) {
      state.groupUi[name] = { collapsed: false, on: true, solo: false, mute: false };
    }
    return state.groupUi[name];
  }

  function uiGroups() {
    return groups().map((group) => ({ ...group, ui: groupUi(group.name) }));
  }

  function anySolo() {
    return groups().some((group) => group.solo);
  }

  function groupAudible(name) {
    const flags = groupUi(name);
    if (!flags.on) return false;
    if (groupBus(name).mute) return false;
    if (anySolo()) return Boolean(groupBus(name).solo);
    return true;
  }

  function baseDim(light) {
    if (!light) return 62;
    const group = groupOfIp(light.ip);
    const trim = group ? clamp(group.dim, 0, 100) / 100 : 1;
    const current = Number(light.dimming);
    if (!Number.isFinite(current) || current <= 0) return 62;
    if (trim <= 0.1) return clamp(Math.round(current), 10, 100);
    return clamp(Math.round(current / Math.max(0.1, trim)), 10, 100);
  }

  function effectiveDim(light, base = baseDim(light)) {
    const group = groupOfIp(light.ip);
    const trim = group ? clamp(group.dim, 0, 100) / 100 : 1;
    return clamp(Math.round(base * trim), 10, 100);
  }

  function groupAllows(ip) {
    const group = groupOfIp(ip);
    return group ? groupAudible(group.name) : true;
  }

  function colorOf(light) {
    return hex(light?.hex, "#6b6b70");
  }

  function fmtFreq(freq) {
    const value = Number(freq) || 20;
    if (value >= 1000) return `${round1(value / 1000)}k`;
    return value >= 100 ? String(Math.round(value)) : round1(value);
  }

  function minus(value) {
    return String(value).replace(/-/g, MINUS);
  }

  function bandAllowsGain(band) {
    return EQ_GAIN_TYPES.has(band.type || "bell");
  }

  function effectiveQ(band) {
    const q = clamp(Number(band.q) || 1.4, 0.1, 18);
    if (!state.eq.adaptive) return q;
    const gain = bandAllowsGain(band) ? Math.abs(Number(band.gain) || 0) : 0;
    return q * (1 + gain / 14);
  }

  // --------------------------------------------------------------- render

  // A render pass used to rebuild every list on each poll, which recreated the
  // faders and made them blink. Containers now remember the data they were
  // built from and only re-mount when it really changes; volatile values are
  // painted in place.
  const RENDER_KEYS = new WeakMap();
  // The session board always shows at least this many scene rows, so an empty
  // board reads as a grid of clip slots instead of a blank field.
  const BOARD_MIN_ROWS = 10;

  function sameRender(root, key) {
    return RENDER_KEYS.get(root) === key;
  }

  function captureFocus(root) {
    const active = document.activeElement;
    if (!active || active === document.body || !root.contains(active)) return null;
    const attrs = {};
    for (const attr of active.attributes) {
      if (attr.name === "id" || attr.name.startsWith("data-") || attr.name === "aria-label" || attr.name === "name") {
        attrs[attr.name] = attr.value;
      }
    }
    const path = [];
    let node = active;
    while (node && node !== root) {
      const parent = node.parentElement;
      if (!parent) break;
      path.unshift([...parent.children].indexOf(node));
      node = parent;
    }
    return { tag: active.tagName.toLowerCase(), attrs, path };
  }

  function restoreFocus(root, saved) {
    if (!saved) return;
    const value = (text) => String(text).replace(/["\\]/g, "\\$&");
    let target = null;
    if (saved.attrs.id) target = root.querySelector(`[id="${value(saved.attrs.id)}"]`);
    if (!target) {
      const selector = Object.entries(saved.attrs)
        .filter(([name]) => name.startsWith("data-"))
        .map(([name, text]) => `[${name}="${value(text)}"]`)
        .join("");
      if (selector) target = root.querySelector(saved.tag + selector);
    }
    if (!target && saved.attrs["aria-label"]) {
      target = root.querySelector(`${saved.tag}[aria-label="${value(saved.attrs["aria-label"])}"]`);
    }
    if (!target && saved.path.length) {
      let node = root;
      for (const index of saved.path) {
        node = node.children[index];
        if (!node) break;
      }
      if (node && node !== root) target = node;
    }
    if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
  }

  function mountHTML(root, html, key) {
    if (sameRender(root, key)) return false;
    const top = root.scrollTop;
    const left = root.scrollLeft;
    const focus = captureFocus(root);
    root.innerHTML = html;
    RENDER_KEYS.set(root, key);
    if (top) root.scrollTop = top;
    if (left) root.scrollLeft = left;
    restoreFocus(root, focus);
    return true;
  }

  function mountNodes(root, nodes, key) {
    if (sameRender(root, key)) return false;
    const top = root.scrollTop;
    const left = root.scrollLeft;
    const focus = captureFocus(root);
    root.replaceChildren(...nodes);
    RENDER_KEYS.set(root, key);
    if (top) root.scrollTop = top;
    if (left) root.scrollLeft = left;
    restoreFocus(root, focus);
    return true;
  }

  function setColor(node, color) {
    if (!node || node.dataset.c === color) return;
    node.dataset.c = color;
    node.style.setProperty("--c", color);
  }

  // View gating (R6c): view-owned sub-renders run only for their view;
  // openShellTab force-renders the destination view on entry so nothing
  // is ever stale on return. Global rows stay always: transport/status,
  // the track popover (overlay over any view), the spec/transport bands
  // mount (the transport strip lives in the top bar), the log drawer,
  // perf figures and colour painting.
  function renderAll() {
    if (!state.snapshot) return;
    renderTransport();
    if (shellTab === "now") renderNow();
    if (shellTab === "rooms") {
      renderBrowserLights();
      renderGroupList();
      renderDevicesTab();
    }
    renderControl();
    if (shellTab === "scenes") {
      renderSessionBoard();
      renderSceneCards();
    }
    if (shellTab === "devices") {
      renderSource();
      renderGroupBus();
      renderShaper();
      renderEqBands();
      renderEqControls();
      renderMapper();
    }
    renderTrackPopover();
    if (shellTab === "rooms") renderStageSummary();
    if (shellTab === "mixer") renderChannels();
    renderSpec();
    renderLog();
    updateTransportPerf();
    paintColors();
    if (shellTab === "devices") {
      syncChainArrows();
      if (!document.hidden) {
        drawEq();
        drawScope();
      }
    }
  }

  function renderTransport() {
    const snapshot = state.snapshot;
    const running = Boolean(snapshot.session?.running);
    const cfg = config();
    const reaction = (snapshot.reactions || []).find((item) => item.id === cfg.react);
    const group = reaction?.group || (reaction?.audio ? "audio" : "video");
    const isVideo = group === "video";
    const app = document.querySelector(".app");
    if (app) app.classList.toggle("video-mode", isVideo);
    setText($("subtitle"), `local control panel · v${snapshot.version || "—"}`);
    setText($("versionBadge"), `v${snapshot.version || "—"}`);
    setText($("statusVersion"), `v${snapshot.version || "—"}`);
    $("demoBadge").classList.toggle("hidden", !snapshot.demo);
    $("syncState").classList.toggle("live", running);
    setText($("syncLabel"), running ? "SYNC LIVE" : "STOPPED");
    const enabled = lights().filter((light) => light.enabled).length;
    setText($("syncMeta"), `${cfg.mode || "attach"} · ${enabled} ${enabled === 1 ? "bulb" : "bulbs"}`);
    // T1: the orb is the only transport toggle in the app. Its word,
    // glyph and pressed state all derive from the same running flag;
    // the perimeter (.app.live) follows it statically.
    app.classList.toggle("live", running);
    const orb = $("playBtn");
    if (orb) {
      orb.classList.toggle("run", running);
      setAttr(orb, "aria-pressed", String(running));
      setAttr(orb, "aria-label", running ? "Stop sync" : "Play sync");
      setText($("orbLabel"), running ? "Stop sync" : "Play sync");
      const ic = orb.querySelector(".orb-ic");
      if (ic) {
        const glyph = running ? "❚❚" : "▶";
        if (ic.textContent !== glyph) ic.textContent = glyph;
      }
    }
    $("statusDot").classList.toggle("crazy", Boolean(snapshot.crazy?.active));
    setText($("modeChip"), isVideo ? "VIDEO" : "AUDIO");
    const online = lights().filter((light) => light.online).length;
    setText($("onlineChip"), `${online} / ${lights().length} online`);
    // T1 spine previews: real snapshot figures through the same guarded
    // directed writes as the rest of the transport — nothing new per poll.
    const heldCount = tracks().filter((t) => t.hold).length;
    const clipNow = clipName();
    setText($("spinePreviewNow"), running ? (clipNow ? `${clipNow} playing` : "Sync running") : "Stopped");
    setText($("spinePreviewRooms"), `${online} / ${lights().length} online`);
    const dotsHost = $("spineRoomDots");
    if (dotsHost) {
      const sig = lights().map((l) => `${l.ip}:${l.state ? 1 : 0}:${colorOf(l)}`).join("|");
      if (dotsHost.dataset.sig !== sig) {
        dotsHost.dataset.sig = sig;
        dotsHost.innerHTML = lights().map((l) => `<i data-c="${colorOf(l)}" class="${l.state ? "" : "off"}"></i>`).join("");
        paintColors(dotsHost);
      }
    }
    setText($("spinePreviewScenes"), heldCount ? `${heldCount} holding` : "None playing");
    setText($("spinePreviewStudio"), state.eqScope === "group" ? `Group · ${state.selectedGroup || "—"}` : "GLOBAL");
    setText($("spinePreviewMixer"), `Master ${$("masterFader")?.dataset.value ?? 100}%`);
    fillSelect(
      $("reactionSelect"),
      (snapshot.reactions || []).map((item) => [item.id, item.label]),
      cfg.react,
    );
    setAttr($("reactionSelect"), "title", $("reactionSelect")?.selectedOptions?.[0]?.textContent || "");
    if (document.activeElement !== $("modeSelect")) $("modeSelect").value = cfg.mode === "launch" ? "launch" : "attach";
    const mode = String(cfg.mode || "attach").toUpperCase();
    const media = String(cfg.media || "").split("/").filter(Boolean).pop() || "";
    const clip = mix().clip;
    let name;
    if (mode === "LAUNCH") {
      name = media || "Choose a video file";
    } else {
      name = media ? `attach · ${media}` : "attach · mpv is the source";
    }
    if (clip?.name) name += ` · clip: ${clip.name}`;
    setText($("mediaName"), name);
    setText($("networkText"), (snapshot.network || []).join(" · ") || "no network");
  }

  function updateTransportPerf() {
    const res = state.snapshot?.resources || {};
    const cfg = config();
    const running = Boolean(state.snapshot?.session?.running);
    setText($("cpuVal"), Number.isFinite(res.cpu) ? `${round1(res.cpu)}%` : "—");
    setText($("ramVal"), Number.isFinite(res.ram_mb) ? `${Math.round(res.ram_mb)} MB` : "—");
    setText($("udpVal"), Number.isFinite(res.udp_kbps) ? `${round1(res.udp_kbps)} KB/s` : "—");
    setText($("statusRun"), running ? "RUNNING" : "STOPPED");
    const run = $("statusBar")?.querySelector(".st-run");
    if (run) run.classList.toggle("live", running);
    const out = clamp(Math.round(Number(cfg.sampling_fps) || 15), 1, 30);
    const fps = Number.isFinite(res.capture_fps) ? `${round1(res.capture_fps)} fps in` : "— fps in";
    setText($("statusRate"), `${out} Hz out · ${fps}`);
    const reachable = lights().filter((light) => light.online).length;
    setText($("statusReach"), `${reachable} / ${lights().length} reachable`);
  }

  // --------------------------------------------------------------- browser

  function renderBrowserLights() {
    const root = $("lightList");
    const rows = [];
    const cfg = config();
    for (const group of uiGroups()) {
      const ui = group.ui;
      // S2: the browser fold is gone as a surface — members always list.
      // ui.collapsed stays in state (persisted via GROUP_UI_KEY) and the
      // Mixer strips still honor it; nothing here reads it any more.
      rows.push(
        `<div class="group-row${state.selectedGroup === group.name ? " selected" : ""}" data-group="${esc(group.name)}" data-c="${group.color}">
          <button type="button" class="group-pick" data-group-select="${esc(group.name)}"${state.selectedGroup === group.name ? ' aria-current="true"' : ""} title="${esc(group.name)} group — click to select">
            <span class="dot"></span>
            <span class="gname">${esc(group.name)}</span>
            <span class="gcount">${group.ips.length}</span>
            <span class="gval">${group.dim}</span>
          </button>
        </div>`,
      );
      for (const ip of group.ips) {
        const light = lightByIp(ip);
        if (!light) continue;
        rows.push(lightRow(light, true));
      }
    }
    for (const light of ungrouped()) rows.push(lightRow(light, false));
    const key = JSON.stringify({
      groups: uiGroups().map((group) => [group.name, group.color, group.ui.collapsed, group.ips, group.dim, group.ips.map((ip) => lightByIp(ip)?.range_order)]),
      rest: ungrouped().map((light) => [light.ip, light.name || light.ip, light.zone || "auto", light.enabled, light.state, light.online, light.range_order]),
      rangeMode: cfg.react_color_mode === "range",
      selected: state.selectedIp,
      selectedGroup: state.selectedGroup,
    });
    const mounted = mountHTML(root, rows.join("") || '<div class="empty">No bulbs yet. <b>Scan network</b> to find them.</div>', key);
    if (!mounted) {
      root.querySelectorAll(".light-row[data-ip]").forEach((row) => {
        const light = lightByIp(row.dataset.ip);
        if (light) setColor(row.querySelector(".dot"), colorOf(light));
      });
    }
    const online = lights().filter((light) => light.online).length;
    setText($("browserCount"), `${online} / ${lights().length} online`);
    setText($("enabledCount"), String(lights().filter((light) => light.enabled).length));
    setText($("filterAll"), String(lights().length));
    setText($("filterOnline"), String(online));
    setText($("filterUngrouped"), String(ungrouped().length));
    filterLights();
    paintColors(root);
  }

  function lightRow(light, nested) {
    const group = groupOfIp(light.ip);
    const suffix = group ? ` · ${group.name}` : "";
    const stateText = light.online ? (light.state ? "on" : "standby") : "offline";
    const current = light.ip === state.selectedIp ? ' aria-current="true"' : "";
    const rangeMode = config().react_color_mode === "range";
    const rank = rangeRank(light.ip);
    const rangeControls = rangeMode
      ? `<span class="range-order" title="Range position ${rank + 1}">
          <b>${rank + 1}</b>
          <button type="button" data-range-move="${esc(light.ip)}" data-range-direction="-1" aria-label="Move ${esc(light.name || light.ip)} up" ${rank <= 0 ? "disabled" : ""}>↑</button>
          <button type="button" data-range-move="${esc(light.ip)}" data-range-direction="1" aria-label="Move ${esc(light.name || light.ip)} down" ${rank >= lights().length - 1 ? "disabled" : ""}>↓</button>
        </span>`
      : "";
    return `<div class="light-row${nested ? " nested" : ""}${light.ip === state.selectedIp ? " selected" : ""}" data-ip="${esc(light.ip)}">
      <button type="button" class="pick" data-select-ip="${esc(light.ip)}" aria-label="Select ${esc(light.name || light.ip)}"${current}>
        <span class="dot" data-c="${colorOf(light)}"></span>
        <span class="text"><span class="name">${esc(light.name || light.ip)}</span><span class="meta">${esc(light.ip)} · ${esc(light.zone || "auto")}${esc(suffix)} · ${stateText}</span></span>
      </button>
      <span class="mini-meter"><i data-meter-ip="${esc(light.ip)}"></i></span>
      ${rangeControls}
      <button class="track-menu" data-track-menu="${esc(light.ip)}" title="Track details, zone and hardware" aria-label="Track details for ${esc(light.name || light.ip)}">⋯</button>
      <button class="power ${light.state ? "on" : ""}" data-power-ip="${esc(light.ip)}" aria-label="Power ${esc(light.name || light.ip)}" aria-pressed="${Boolean(light.state)}"><i></i></button>
    </div>`;
  }

  function filterLights() {
    const query = ($("search").value || "").trim().toLowerCase();
    const filter = state.lightFilter || "all";
    const matches = (light, group) => {
      if (!light) return false;
      const hay = `${light.name} ${light.ip} ${light.zone} ${group ? group.name : ""}`.toLowerCase();
      if (query && !hay.includes(query)) return false;
      if (filter === "online" && !light.online) return false;
      if (filter === "ungrouped" && group) return false;
      return true;
    };
    document.querySelectorAll(".light-row").forEach((row) => {
      const light = lightByIp(row.dataset.ip);
      row.classList.toggle("hidden", !matches(light, groupOfIp(light?.ip)));
    });
    document.querySelectorAll(".group-row").forEach((row) => {
      const group = groupByName(row.dataset.group);
      if (!group) return;
      const show = filter !== "ungrouped" && group.ips.some((ip) => matches(lightByIp(ip), group));
      row.classList.toggle("hidden", !show);
    });
    const filters = $("lightFilters");
    if (filters) {
      filters.querySelectorAll("[data-light-filter]").forEach((button) => {
        const active = button.dataset.lightFilter === filter;
        button.classList.toggle("on", active);
        setAttr(button, "aria-pressed", String(active));
      });
    }
  }

  function renderGroupList() {
    if (state.rangeDrag) return;
    const root = $("groupList");
    const list = uiGroups();
    setText($("groupCount"), String(list.length));
    if (!list.length) {
      mountHTML(root, '<div class="empty">No groups yet. <b>+ New group</b> to build one, then drag its fader in the mixer.</div>', "empty");
    } else {
      const html = list.map((group) => {
        const ui = group.ui;
        const members = group.ips.map((ip) => lightByIp(ip)).filter(Boolean);
        return `<div class="group-card${state.selectedGroup === group.name ? " selected" : ""}" data-group="${esc(group.name)}" data-group-select="${esc(group.name)}" data-c="${group.color}">
          <div class="gc-head">
            <span class="dot"></span>
            <button class="gc-name" data-group-edit="${esc(group.name)}" title="Rename, recolour or edit members">${esc(group.name)}</button>
            <span class="sub">${members.length} ${members.length === 1 ? "bulb" : "bulbs"}</span>
            <span class="gc-val" data-group-val="${esc(group.name)}">${group.dim}</span>
            <button class="power ${ui.on ? "on" : ""}" data-group-power="${esc(group.name)}" aria-label="Power ${esc(group.name)}" aria-pressed="${ui.on}"><i></i></button>
          </div>
          <input class="slider gc-slider" type="range" min="0" max="100" value="${group.dim}" data-group-dim="${esc(group.name)}" aria-label="${esc(group.name)} group brightness" aria-valuetext="${group.dim}%">
          <div class="gc-members">
            ${members.map((light) => `<button data-select-ip="${esc(light.ip)}"><i data-c="${colorOf(light)}"></i>${esc(light.name || light.ip)}</button>`).join("") || '<span class="sub">empty group</span>'}
          </div>
          <div class="gc-btns">
            <button data-group-solo="${esc(group.name)}" class="${group.solo ? "on" : ""}" aria-pressed="${group.solo}">Solo</button>
            <button data-group-mute="${esc(group.name)}" class="${group.mute ? "on" : ""}" aria-pressed="${group.mute}">Mute</button>
            <button data-group-edit="${esc(group.name)}">Edit</button>
          </div>
        </div>`;
      }).join("");
      const key = JSON.stringify({
        selected: state.selectedGroup,
        groups: list.map((group) => [group.name, group.color, group.ui.collapsed, group.ips, group.dim, group.ui.on, group.solo, group.mute]),
        members: list.map((group) => group.ips.map((ip) => {
          const light = lightByIp(ip);
          return light ? [light.ip, light.name || light.ip] : null;
        })),
      });
      if (!mountHTML(root, html, key)) {
        root.querySelectorAll("[data-select-ip]").forEach((button) => {
          const light = lightByIp(button.dataset.selectIp);
          if (light) setColor(button.querySelector("i"), colorOf(light));
        });
      }
    }
    paintColors();
  }

  function reactionInfo() {
    const cfg = config();
    return (state.snapshot?.reactions || []).find((item) => item.id === cfg.react) || null;
  }

  function isVideoMode() {
    const reaction = reactionInfo();
    return (reaction?.group || (reaction?.audio ? "audio" : "video")) === "video";
  }

  function renderDevicesTab() {
    const isVideo = isVideoMode();
    const selGroup = groupByName(state.selectedGroup) || groups()[0] || null;
    const selTrack = selectedLight();
    const rows = [
      ["sourceDevice", "00", "SOURCE", "GLOBAL"],
      ["eqDevice", "01", "EQ", isVideo ? "AUDIO ONLY" : "SHARED"],
      ["compDevice", "02", "DYNAMICS", isVideo ? "AUDIO ONLY" : "SHARED"],
      ["mapperDevice", "03", "MAPPER", "SHARED"],
      ["groupDevice", "04", "GROUP BUS", selGroup ? selGroup.name : "NO GROUP"],
      ["shaperDevice", "05", "COLOR SHAPER", selTrack ? selTrack.name || selTrack.ip : "NO TRACK"],
    ];
    const root = $("deviceList");
    if (root) {
      const html = rows.map(([id, index, name, scope]) =>
        `<button class="device-row" data-device-jump="${id}" title="Show ${esc(name)} in the chain">
          <span class="idx">${index}</span><span>${esc(name)}</span>
          <span class="scope-tag">${esc(scope)}</span>
        </button>`).join("");
      mountHTML(root, html, JSON.stringify(rows));
    }
    const hardware = $("hardwareList");
    setText($("hardwareCount"), String(lights().length));
    if (!hardware) return;
    const list = lights();
    if (!list.length) {
      mountHTML(hardware, '<div class="empty">No bulbs yet. <b>Scan network</b> to find them.</div>', "empty");
      return;
    }
    const html = list.map((light) => {
      const watts = Number(light.power);
      const meta = [
        light.online ? "online" : "offline",
        light.model ? light.model.split("_")[0] : "",
        light.firmware ? `fw ${light.firmware}` : "",
        Number.isFinite(watts) ? `${round1(watts)} W` : "",
      ].filter(Boolean).join(" · ");
      return `<button class="hw-row${light.online ? "" : " off"}" data-track-menu="${esc(light.ip)}" title="Open ${esc(light.name || light.ip)}">
        <span class="dot" data-c="${colorOf(light)}"></span>
        <span class="hw-name">${esc(light.name || light.ip)}</span>
        <span class="hw-meta">${esc(meta)}</span>
      </button>`;
    }).join("");
    mountHTML(hardware, html, JSON.stringify(list.map((light) => [light.ip, light.name, light.online, light.model, light.firmware, light.power != null && Number.isFinite(Number(light.power)) ? round1(Number(light.power)) : null])));
    paintColors(hardware);
  }

  function sceneEntries() {
    return state.snapshot?.scenes || [];
  }

  // `single` uses A and `level` blends A (soft) into B (loud). `range` has its
  // own eight-stop editor below; the generated modes ignore both colours, so
  // their palette row is hidden instead of showing swatches that never reach
  // the bulbs.
  const PALETTE_SLOTS = {
    single: { a: "single color", b: null },
    level: { a: "soft color", b: "loud color" },
  };

  // Order and labels of the `range` gradient. The colours live in
  // `react_color_range`; compact frequency ranges identify each stop while
  // the tooltip and aria label retain the full musical description.
  const RANGE_STOPS = [
    ["20–60", "Sub-bass", "20–60 Hz"],
    ["60–250", "Bass", "60–250 Hz"],
    ["250–500", "Low-mid", "250–500 Hz"],
    ["500–2k", "Mid", "500 Hz–2 kHz"],
    ["2–4k", "High-mid", "2–4 kHz"],
    ["4–6k", "Presence", "4–6 kHz"],
    ["6–12k", "Brilliance", "6–12 kHz"],
    ["12–20k", "Air", "12–20 kHz"],
  ];
  // Only a fallback for a malformed snapshot; the panel always sends eight
  // normalised stops. Kept in step with DEFAULT_AUDIO_COLOR_RANGE by a test.
  const RANGE_FALLBACK = [
    "#e53935", "#fb8c00", "#fdd835", "#7cb342",
    "#00acc1", "#1e88e5", "#5e35b1", "#8e24aa",
  ];

  function rangeColors() {
    const raw = config().react_color_range;
    const list = Array.isArray(raw) ? raw : [];
    return RANGE_STOPS.map((_stop, index) => {
      const value = String(list[index] || "").toLowerCase();
      return /^#[0-9a-f]{6}$/.test(value) ? value : RANGE_FALLBACK[index];
    });
  }

  function renderRangeEditor() {
    const colors = rangeColors();
    const html = `<div class="range-strip">${RANGE_STOPS.map(([short, name, hz], index) => {
      const color = colors[index];
      return `<label class="range-stop" title="${index + 1} · ${name} · ${hz} · ${color}">
        <input type="color" data-range-stop="${index}" value="${color}" aria-label="Range stop ${index + 1}, ${name}, ${hz}">
        <b aria-hidden="true">${index + 1}</b>
        <span>${short.replace("–", "–<wbr>")}</span>
      </label>`;
    }).join("")}</div>`;
    return { html, key: `range|${colors.join(",")}` };
  }

  function renderPalette() {
    const cfg = config();
    const mode = String(cfg.react_color_mode || "bands");
    const row = $("palette")?.parentElement;
    if (mode === "range") {
      if (row) row.classList.remove("hidden");
      const { html, key } = renderRangeEditor();
      if (mountHTML($("palette"), html, key)) paintColors($("palette"));
      return;
    }
    const slots = PALETTE_SLOTS[mode];
    if (row) row.classList.toggle("hidden", !slots);
    if (!slots) {
      mountHTML($("palette"), "", `hidden|${mode}`);
      return;
    }
    const colorA = String(cfg.react_color_a || "").toLowerCase();
    const colorB = slots.b ? String(cfg.react_color_b || "").toLowerCase() : "";
    const hint = slots.b
      ? `click sets the ${slots.a} (A) · Alt-click sets the ${slots.b} (B)`
      : `click sets the ${slots.a} (A)`;
    const html = PALETTE.map((color) => {
      const active = color === colorA || (slots.b ? color === colorB : false);
      const label = slots.b
        ? `Set soft colour ${color} (Alt+Enter for loud)`
        : `Set single colour ${color} (Alt+Enter for colour B)`;
      return `<button type="button" data-palette="${color}" class="${active ? "active" : ""}" data-c="${color}" title="${color} — ${hint}" aria-label="${label}"></button>`;
    }).join("");
    const key = `${mode}|${PALETTE.join(",")}|${colorA}|${colorB}`;
    if (mountHTML($("palette"), html, key)) paintColors($("palette"));
  }

  function savedColors() {
    return (config().colors || []).map((item) => (typeof item === "string" ? { hex: item, brightness: 100 } : item));
  }

  function renderTrackColors() {
    const colors = savedColors();
    const root = $("manualColors");
    if (root) {
      const quick = colors.slice(0, 8).map((item) => `<button type="button" class="manual-swatch" data-manual-color="${esc(item.hex)}" data-c="${hex(item.hex, "#888")}" aria-label="Send ${esc(item.hex)} to the selected target" title="${esc(item.hex)}"></button>`).join("");
      if (mountHTML(root, quick, JSON.stringify(colors.map((item) => item.hex)))) paintColors(root);
    }
    const row = $("manualSwatchRow");
    if (row) row.classList.toggle("hidden", colors.length === 0);
  }

  function renderControl() {
    const target = controlTarget();
    state.control.target = target;
    const popoverLight = lightByIp(state.popoverIp) || selectedLight();
    const targetOptions = [
      ["all", "All bulbs"],
      ...groups().map((group) => [`group:${group.name}`, `${group.name} · ${group.ips.length}`]),
      ...lights().map((light) => [light.ip, light.name ? `${light.name} · ${light.ip}` : light.ip]),
    ];
    fillSelect($("controlTargetSelect"), targetOptions, target);
    const light = controlTargetLights()[0] || null;
    const reported = light && light.temp != null && Number.isFinite(Number(light.temp)) ? Number(light.temp) : null;
    if (document.activeElement !== $("whiteTemp")) {
      const temp = clamp(reported ?? state.control.temp, 2200, 6500);
      state.control.temp = temp;
      $("whiteTemp").value = String(temp);
    }
    setText($("whiteTempOut"), `${Math.round(Number($("whiteTemp").value))} K`);
    const scenes = state.snapshot?.wiz_scenes || [];
    fillSelect($("wizScene"), scenes.map((scene) => [scene.id, `${scene.name} (${scene.id})`]), $("wizScene").value || String(scenes[0]?.id ?? ""));
    const chosen = scenes.find((scene) => String(scene.id) === $("wizScene").value);
    if (document.activeElement !== $("wizSpeed")) $("wizSpeed").value = String(state.control.speed);
    setText($("wizSpeedOut"), $("wizSpeed").value);
    $("applyWizBtn").disabled = !chosen;
    renderTrackColors();
    // The popover mirrors the chosen target: its first lit bulb supplies the
    // swatch and the picker, while the power lamp follows the whole target.
    const targetLights = controlTargetLights();
    const anyOn = targetLights.some((item) => item.state);
    const lead = targetLights.find((item) => item.state) || targetLights[0] || null;
    if (lead) {
      const shown = hex(lead.hex, "#ff9227");
      if ($("manualColor") && document.activeElement !== $("manualColor")) $("manualColor").value = shown;
      setText($("manualHex"), shown);
    }
    if ($("manualPower")) {
      $("manualPower").classList.toggle("on", anyOn);
      setAttr($("manualPower"), "aria-pressed", String(anyOn));
    }
    const selected = popoverLight;
    setText($("trackPopoverTitle"), selected ? (selected.name || selected.ip) : "No bulb");
    renderTrackDetails(selected);
  }

  function renderTrackDetails(light) {
    const root = $("trackPopover");
    if (!root) return;
    if (!light) {
      setText($("bulbRssi"), "RSSI —");
      setText($("bulbFw"), "FW —");
      setText($("bulbWatts"), "—");
      setText($("bulbModel"), "—");
      if ($("bulbGroupSelect")) {
        const groupSelect = $("bulbGroupSelect");
        if (groupSelect.dataset.sig !== "") {
          groupSelect.innerHTML = '<option value="">No group</option>';
          groupSelect.dataset.sig = "";
        }
        if (!groupSelect.disabled) groupSelect.disabled = true;
      }
      if ($("bulbEnabled") && $("bulbEnabled").checked) $("bulbEnabled").checked = false;
      if ($("bulbZone") && $("bulbZone").dataset.zone !== "") {
        $("bulbZone").innerHTML = '<option>auto</option>';
        $("bulbZone").dataset.zone = "";
      }
      if ($("bulbForget") && !$("bulbForget").disabled) $("bulbForget").disabled = true;
      return;
    }
    if ($("bulbForget")) $("bulbForget").disabled = false;
    const group = groupOfIp(light.ip);
    const groupSelect = $("bulbGroupSelect");
    if (groupSelect) {
      const groupSig = `${group ? group.name : ""}|${groups().map((item) => item.name).join("|")}`;
      if (groupSelect.dataset.sig !== groupSig) {
        groupSelect.innerHTML = [
          '<option value="">No group</option>',
          ...groups().map((item) => `<option value="${esc(item.name)}">${esc(item.name)}</option>`),
          '<option value="__new__">+ New group…</option>',
        ].join("");
        groupSelect.dataset.sig = groupSig;
      }
      groupSelect.disabled = false;
      if (document.activeElement !== groupSelect) groupSelect.value = group ? group.name : "";
    }
    if ($("bulbEnabled")) $("bulbEnabled").checked = Boolean(light.enabled);
    if (document.activeElement !== $("bulbDim")) {
      $("bulbDim").value = String(baseDim(light));
      $("bulbDimOut").value = String(baseDim(light));
    }
    const zones = ["auto", ...(state.snapshot?.zones || [])];
    const zone = light.zone || "auto";
    if ($("bulbZone") && ($("bulbZone").dataset.zone !== zone || $("bulbZone").options.length !== zones.length)) {
      $("bulbZone").innerHTML = zones.map((item) => `<option value="${esc(item)}"${item === zone ? " selected" : ""}>${esc(item === "auto" ? "Auto — from the layout" : item)}</option>`).join("");
      $("bulbZone").dataset.zone = zone;
    }
    setText($("bulbRssi"), light.online ? "RSSI online" : "RSSI —");
    setText($("bulbFw"), `FW ${light.firmware || "—"}`);
    const watts = Number(light.power);
    setText($("bulbWatts"), Number.isFinite(watts) ? `${round1(watts)} W` : "—");
    setText($("bulbModel"), light.model || "—");
  }

  // --------------------------------------------------------------- session

  function boardGroups() {
    const list = uiGroups();
    const rest = ungrouped();
    if (rest.length) {
      list.push({
        name: "Ungrouped",
        ips: rest.map((light) => light.ip),
        color: "#7d7a74",
        dim: 100,
        pseudo: true,
        ui: { collapsed: false, on: true, solo: false, mute: false },
      });
    }
    return list;
  }

  function trackClip(ip) {
    const track = trackByIp(ip);
    // The hold owns the lamp: a stale name without a hold is ignored.
    return track && track.hold ? track.clip || null : null;
  }

  function clipNames() {
    return [...new Set(tracks().filter((track) => track.hold && track.clip).map((track) => track.clip))];
  }

  function clipName() {
    const names = clipNames();
    if (!names.length) return null;
    return names.length === 1 ? names[0] : `${names.length} clips`;
  }

  function trackPlaying(ip, scene) {
    return trackClip(ip) === scene.name;
  }

  function groupPlaying(group, scene) {
    return group.ips.length > 0 && group.ips.every((ip) => trackPlaying(ip, scene));
  }

  // "all" = every lamp in the group runs this clip, "some" = only part of the
  // group does, "none" = this clip is not on the group. The partial state is
  // visible instead of being rounded to a binary playing/stopped.
  function groupClipState(group, scene) {
    const labels = group.ips.map(trackClip);
    if (!labels.length) return "none";
    const mine = labels.filter((label) => label === scene.name).length;
    if (mine === labels.length) return "all";
    return mine > 0 ? "some" : "none";
  }

  function renderSessionBoard() {
    const board = $("sceneBoard");
    const list = boardGroups();
    const scenes = sceneEntries();
    if (!list.length) {
      if (RENDER_KEYS.get(board) !== "empty") {
        board.style.gridTemplateColumns = "1fr";
        board.innerHTML = '<div class="empty">No groups yet. Create one in the browser, then capture a scene.</div>';
        RENDER_KEYS.set(board, "empty");
      }
      setText($("sceneStatus"), "no groups");
      return;
    }
    const columns = list.reduce((total, group) => total + 1 + group.ips.length, 0);
    const rows = scenes.length;
    // Key first, like renderChannels: an unchanged board never pays for
    // the detached cell build below.
    const key = JSON.stringify({
      groups: list.map((group) => [group.name, Boolean(group.pseudo), group.ips]),
      bulbs: list.map((group) => group.ips.map((ip) => {
        const light = lightByIp(ip);
        return light ? [light.ip, light.name || light.ip] : null;
      })),
      scenes: scenes.map((scene) => scene.name),
      rows,
      holds: tracks().map((track) => [track.ip, Boolean(track.hold), track.clip]),
      summary: clipName(),
    });
    if (!sameRender(board, key)) {
    const cells = [];
    const corner = document.createElement("div");
    corner.className = "scene-cell corner";
    corner.style.gridRow = "span 3";
    corner.textContent = "SCENE";
    cells.push(corner);
    for (const group of list) {
      const head = document.createElement("div");
      head.className = "scene-cell group-head";
      head.dataset.boardGroup = group.name;
      head.style.gridColumn = `span ${1 + group.ips.length}`;
      head.style.setProperty("--c", group.color);
      head.textContent = `${group.name} · ${group.ips.length}`;
      cells.push(head);
    }
    for (const group of list) {
      const groupCell = document.createElement("div");
      groupCell.className = "scene-cell group-col";
      groupCell.dataset.boardGroup = group.name;
      groupCell.style.setProperty("--c", group.color);
      groupCell.textContent = "GRP";
      groupCell.title = `${group.name} group clips`;
      cells.push(groupCell);
      for (const ip of group.ips) {
        const light = lightByIp(ip);
        if (!light) continue;
        const head = document.createElement("div");
        head.className = "scene-cell head";
        head.dataset.boardIp = light.ip;
        head.style.setProperty("--c", colorOf(light));
        head.textContent = light.name || ip;
        head.title = `${light.name || ip} · ${ip}`;
        cells.push(head);
      }
    }
    // STOP row: the first column is covered by the corner, so the row starts
    // in the first group column and mirrors the group/track structure.
    for (const group of list) {
      const stop = document.createElement("button");
      stop.className = "clip stop-clip";
      stop.dataset.stopTarget = group.pseudo ? (group.ips[0] || "") : `group:${group.name}`;
      stop.style.setProperty("--c", group.color);
      stop.textContent = "■";
      stop.title = `Stop clips in ${group.name}`;
      stop.setAttribute("aria-label", `Stop clips in ${group.name}`);
      stop.disabled = group.ips.length === 0;
      cells.push(stop);
      for (const ip of group.ips) {
        const light = lightByIp(ip);
        if (!light) continue;
        const bulbStop = document.createElement("button");
        bulbStop.className = "clip stop-clip";
        bulbStop.dataset.stopTarget = ip;
        bulbStop.style.setProperty("--c", colorOf(light));
        bulbStop.textContent = "■";
        bulbStop.title = `Stop the clip on ${light.name || ip}`;
        bulbStop.setAttribute("aria-label", `Stop the clip on ${light.name || ip}`);
        cells.push(bulbStop);
      }
    }
    scenes.forEach((scene) => {
      const label = document.createElement("div");
      label.className = "scene-cell name" + (trackPlayingFor(scene) ? " playing" : "");
      const wrap = document.createElement("div");
      wrap.className = "scene-name-cell";
      const launch = document.createElement("button");
      launch.className = "scene-launch";
      launch.dataset.sceneApply = scene.name;
      launch.dataset.sceneTarget = "all";
      launch.textContent = `${trackPlayingFor(scene) ? "▶ " : ""}${scene.name}`;
      launch.title = `Launch ${scene.name} on every group`;
      const remove = document.createElement("button");
      remove.className = "scene-del";
      remove.dataset.sceneDelete = scene.name;
      remove.textContent = "×";
      remove.title = `Delete ${scene.name}`;
      remove.setAttribute("aria-label", `Delete scene ${scene.name}`);
      wrap.append(launch, remove);
      label.append(wrap);
      cells.push(label);
      for (const group of list) {
        const playing = groupPlaying(group, scene);
        const clipState = groupClipState(group, scene);
        const clip = document.createElement("button");
        clip.className = "clip group-clip" + (playing ? " playing" : clipState === "some" ? " partial" : "");
        clip.dataset.sceneApply = scene.name;
        clip.dataset.sceneTarget = group.pseudo ? (group.ips[0] || "") : `group:${group.name}`;
        clip.dataset.clipGroup = group.name;
        clip.style.setProperty("--c", group.color);
        clip.textContent = playing
          ? `▶ ${group.name}`
          : clipState === "some"
            ? `◐ ${group.name}`
            : "GRP";
        clip.title = clipState === "some" && !playing
          ? `Only part of ${group.name} runs ${scene.name}`
          : `${scene.name} → ${group.name}`;
        clip.setAttribute("aria-label", `${scene.name} on ${group.name}, ${playing ? "playing" : clipState === "some" ? "partially playing" : "not playing"}`);
        if (group.pseudo) clip.disabled = group.ips.length === 0;
        cells.push(clip);
        for (const ip of group.ips) {
          const light = lightByIp(ip);
          if (!light) continue;
          const playingTrack = trackPlaying(ip, scene);
          const bulbClip = document.createElement("button");
          bulbClip.className = "clip" + (playingTrack ? " playing" : "") + (!light.state ? " muted" : "");
          bulbClip.dataset.sceneApply = scene.name;
          bulbClip.dataset.sceneTarget = ip;
          bulbClip.dataset.clipIp = light.ip;
          bulbClip.style.setProperty("--c", colorOf(light));
          bulbClip.textContent = playingTrack ? `▶ ${scene.name}` : scene.name;
          bulbClip.title = `${scene.name} → ${light.name || ip}`;
          bulbClip.setAttribute("aria-label", `${scene.name} on ${light.name || ip}, ${playingTrack ? "playing" : "not playing"}`);
          cells.push(bulbClip);
        }
      }
    });
    // Keep the board a full grid: Ableton shows empty clip slots, not a blank
    // field. The empty rows carry the same group/bulb column structure.
    for (let row = scenes.length; row < rows; row += 1) {
      const nameSlot = document.createElement("div");
      nameSlot.className = "scene-cell slot-name";
      nameSlot.textContent = "·";
      nameSlot.setAttribute("aria-hidden", "true");
      cells.push(nameSlot);
      for (const group of list) {
        const groupSlot = document.createElement("div");
        groupSlot.className = "clip slot group-slot";
        groupSlot.style.setProperty("--c", group.color);
        groupSlot.setAttribute("aria-hidden", "true");
        cells.push(groupSlot);
        for (const ip of group.ips) {
          const light = lightByIp(ip);
          if (!light) continue;
          const bulbSlot = document.createElement("div");
          bulbSlot.className = "clip slot";
          bulbSlot.style.setProperty("--c", colorOf(light));
          bulbSlot.setAttribute("aria-hidden", "true");
          cells.push(bulbSlot);
        }
      }
    }
    if (!scenes.length) {
      const hint = document.createElement("div");
      hint.className = "board-hint";
      hint.innerHTML = 'No scenes stored — <b class="amber">Capture scene</b> to fill the board.';
      cells.push(hint);
    }
    if (mountNodes(board, cells, key)) {
      board.style.gridTemplateColumns = `128px repeat(${Math.max(1, columns)}, minmax(26px, 1fr))`;
    }
    }
    syncBoardColors(board);
    const heldCount = tracks().filter((track) => track.hold).length;
    const status = clipName()
      ? `${clipName()} · ${heldCount} held`
      : heldCount
        ? `${heldCount} held`
        : "no scene playing";
    if ($("sceneStatus").textContent !== status) $("sceneStatus").textContent = status;
    updateTransportMedia();
  }

  function trackPlayingFor(scene) {
    return tracks().some((track) => trackPlaying(track.ip, scene));
  }

  // Pure card-state derivation, aligned with the Now scene tiles
  // (renderNowScenes): a scene reads Playing when any group runs it
  // fully ("all") — a single-group hold is Playing, never Not playing.
  // `playingFor` is the same holds seen through trackPlayingFor; live,
  // "all" cannot arise without it (groupClipState reads the same
  // trackClip holds), so requiring both signals only guards a snapshot
  // whose tracks and groups disagree, which then reads conservatively.
  function deriveSceneCardState(scene, states, playingFor) {
    const anyAll = states.includes("all");
    const anySome = states.includes("some");
    const playing = Boolean(playingFor) && anyAll;
    const word = playing ? "Playing" : anySome ? "Partial" : "Not playing";
    return { word, playing, anyAll, anySome };
  }

  // S3 horizons, T3 posters (Apple "The Stage"): one gradient poster card
  // per stored scene in a flowing grid above the canonical board — first
  // you launch, then you fine-tune on the board. Same derivation and
  // setters as R3/S3 (deriveSceneCardState / applyScene / deleteScene);
  // Stop this scene releases this scene's holds through stopClips per
  // bulb, the same route Now's stop-all uses. The window sentence above
  // the posters derives from the same holds. Key first, like
  // renderChannels, so a poll with unchanged holds never rebuilds.
  function renderSceneCards() {
    const host = $("sceneCards");
    if (!host) return;
    const scenes = sceneEntries();
    const list = boardGroups();
    const total = lights().length;
    const derived = scenes.map((scene) => {
      const states = list.map((group) => groupClipState(group, scene));
      const onGroups = list.filter((group, index) => states[index] !== "none").map((group) => group.name);
      const cardState = deriveSceneCardState(scene, states, trackPlayingFor(scene));
      const holding = tracks().filter((t) => t.hold && t.clip === scene.name).length;
      return { scene, word: cardState.word, onGroups, playing: cardState.playing, holding };
    });
    const sig = JSON.stringify([
      scenes.map((scene) => scene.name),
      derived.map((entry) => [entry.word, entry.onGroups, entry.holding]),
      clipName(),
    ]);
    // Window sentence from the same real holds (directed write): the
    // count covers only holds carrying a scene clip (a shaper hold
    // without a clip never inflates it), and the verb follows the same
    // session.running truth Now's sentence uses — loaded, not playing,
    // while sync is stopped.
    const heldNames = clipNames();
    const heldScenes = tracks().filter((track) => track.hold && heldNames.includes(track.clip)).length;
    const syncRunning = Boolean(state.snapshot?.session?.running);
    setText(
      $("scenesSentence"),
      !heldScenes
        ? "No scene is playing."
        : !syncRunning
          ? `${heldNames.join(", ")} loaded — sync stopped.`
          : heldNames.length === 1
            ? `${heldNames[0]} is playing on ${heldScenes} of ${total} bulbs.`
            : `${heldScenes} bulbs are holding ${heldNames.length} scenes.`,
    );
    if (sameRender(host, sig)) return;
    const html = derived.length
      ? derived.map(({ scene, word, onGroups, playing, holding }) => {
          const scopeWords = onGroups.length ? `, on ${onGroups.join(", ")}` : "";
          const pill = playing
            ? `Playing on ${onGroups.join(", ")}`
            : word;
          const meta = holding
            ? `${holding} of ${total} bulbs holding${onGroups.length ? ` · on ${onGroups.join(", ")}` : ""}`
            : onGroups.length
              ? `on ${onGroups.join(", ")}`
              : "No bulb holding this look";
          return `<article class="scene-horizon${playing ? " playing" : word === "Partial" ? " partial" : ""}" data-scene-horizon="${esc(scene.name)}">
            <div class="horizon-txt"><span class="horizon-pill">${playing ? "<i></i>" : ""}${esc(pill)}</span><h3 class="horizon-name" title="${esc(scene.name)}">${esc(scene.name)}</h3><p class="horizon-meta" title="${esc(meta)}">${esc(meta)}</p></div>
            <div class="horizon-actions">
              <button type="button" class="horizon-play" data-scene-apply="${esc(scene.name)}" data-scene-target="all" aria-pressed="${playing}" aria-label="Play ${esc(scene.name)} on all groups, ${esc(word.toLowerCase())}${esc(scopeWords)}">▶ Play everywhere</button>
              <button type="button" class="horizon-stop" data-scene-stop="${esc(scene.name)}" aria-label="Stop this scene ${esc(scene.name)}" title="Stop this scene ${esc(scene.name)}" ${holding ? "" : "disabled"}>■ Stop this scene</button>
              <button type="button" class="horizon-delete" data-scene-delete="${esc(scene.name)}" aria-label="Delete ${esc(scene.name)}, ${esc(word.toLowerCase())}${esc(scopeWords)}">Delete scene</button>
            </div>
          </article>`;
        }).join("")
      : '<div class="empty">No scenes stored — <b>Capture scene</b> to fill the board.</div>';
    if (mountHTML(host, html, sig)) {
      host.querySelectorAll("[data-scene-horizon]").forEach((band) => {
        const pair = nowScenePair(scenes.find((s) => s.name === band.dataset.sceneHorizon));
        if (!pair) return;
        band.style.setProperty("--c1", pair[0]);
        band.style.setProperty("--c2", pair[1]);
      });
    }
  }

  function syncBoardColors(board) {
    board.querySelectorAll("[data-board-group]").forEach((node) => {
      const group = groupByName(node.dataset.boardGroup);
      if (group && node.style.getPropertyValue("--c") !== group.color) node.style.setProperty("--c", group.color);
    });
    board.querySelectorAll("[data-clip-group]").forEach((node) => {
      const group = groupByName(node.dataset.clipGroup);
      if (group && node.style.getPropertyValue("--c") !== group.color) node.style.setProperty("--c", group.color);
    });
    board.querySelectorAll("[data-board-ip]").forEach((node) => {
      const color = colorOf(lightByIp(node.dataset.boardIp));
      if (node.style.getPropertyValue("--c") !== color) node.style.setProperty("--c", color);
    });
    board.querySelectorAll("[data-clip-ip]").forEach((node) => {
      const light = lightByIp(node.dataset.clipIp);
      if (!light) return;
      const color = colorOf(light);
      if (node.style.getPropertyValue("--c") !== color) node.style.setProperty("--c", color);
      node.classList.toggle("muted", !light.state);
    });
  }

  async function applyScene(name, target) {
    const scene = sceneEntries().find((item) => item.name === name);
    if (!scene) return;
    const data = await action("/api/scene/apply", { name, target }, `Scene “${name}” applied`);
    if (!data) return;
    // The snapshot already carries tracks[ip].clip, so the indicators are
    // rebuilt from the bus instead of a client-side label map.
    renderSessionBoard();
  }

  async function stopClips(target) {
    let ips;
    if (target === "all") {
      ips = tracks().map((track) => track.ip);
    } else if (target.startsWith("group:")) {
      const group = groupByName(target.slice(6));
      ips = group ? group.ips : [];
    } else {
      ips = [target];
    }
    if (!ips.length) return;
    const patch = {};
    for (const ip of ips) patch[ip] = { hold: null };
    await updateMix({ tracks: patch }, "Clip released");
  }

  function updateTransportMedia() {
    renderTransport();
  }

  // ------------------------------------------------------------- track popover

  // ------------------------------------------------------------------ look

  function fillSelect(select, options, value) {
    const signature = JSON.stringify(options);
    if (select.dataset.signature !== signature) {
      select.innerHTML = options.map(([id, label]) => `<option value="${esc(id)}">${esc(label)}</option>`).join("");
      select.dataset.signature = signature;
    }
    if (document.activeElement !== select) select.value = value;
  }

  // Directed lux readout: runs inside renderSource and on the
  // snapshot-diff skip path, where `lux.age` ticks without a full render.
  function updateLuxReadout() {
    const snapshot = state.snapshot;
    if (!snapshot) return;
    const cfg = config();
    const lux = snapshot.lux || null;
    const luxValue = Number(lux?.value);
    const luxTarget = Math.round(Number(cfg.lux_target) || 50);
    if (!cfg.auto_lux) {
      setText($("luxReadout"), "off");
      setAttr($("luxReadout"), "title", `Auto Lux is off; target ${luxTarget} lx`);
    } else if (!lux || !Number.isFinite(luxValue)) {
      setText($("luxReadout"), "no sensor");
      setAttr($("luxReadout"), "title", `No fresh sensor reading; target ${luxTarget} lx`);
    } else {
      setText($("luxReadout"), `${luxValue.toFixed(luxValue < 10 ? 1 : 0)} lx${lux.fresh ? "" : " · stale"}`);
      setAttr($("luxReadout"), "title", `Sensor ${luxValue.toFixed(1)} lx, target ${luxTarget} lx${lux.fresh ? "" : `, stale ${Math.round(Number(lux.age) || 0)} s`}`);
    }
  }

  // Directed Director readout (S5b): runs inside renderSource and on
  // the snapshot-diff skip path (director is volatile there). Writes
  // textContent only when the composed text actually changes (setText
  // guards), so an idle tick mutates nothing.
  function updateDirectorReadout() {
    const snapshot = state.snapshot;
    if (!snapshot) return;
    const cfg = config();
    const block = snapshot.director || null;
    const mood = block && block.mood ? String(block.mood) : "";
    let chip = "—";
    let tag = "—";
    if (!cfg.director_enabled) {
      chip = "Director off";
      tag = "OFF";
    } else if (mood) {
      const raw = Number(block.confidence);
      const pct = Number.isFinite(raw) ? Math.round(raw <= 1 ? raw * 100 : raw) : 0;
      chip = `Director ${mood} · ${pct}%`;
      tag = mood.toUpperCase();
    }
    setText($("directorMood"), chip);
    setText($("directorMoodTag"), tag);
  }

  function renderSource() {
    const snapshot = state.snapshot;
    if (!snapshot) return;
    const cfg = config();
    setText($("sourceModeTag"), String(cfg.mode || "attach").toUpperCase());
    if (document.activeElement !== $("mediaInput")) $("mediaInput").value = cfg.media || "";
    const reaction = reactionInfo();
    setText($("sourceReactionName"), reaction ? reaction.label : "—");
    setAttr($("sourceReactionName"), "title", reaction ? reaction.label : "");
    setText($("reactTag"), reaction ? reaction.group.toUpperCase() : "—");
    const profile = (reaction?.profiles || []).find((item) => item.id === cfg.react_profile);
    setText($("reactHintShort"), `${profile ? `${profile.label} · ` : ""}${reaction?.audio ? "audio" : "video"}`);
    if (document.activeElement !== $("strength")) $("strength").value = String(Math.round((Number(cfg.react_amount) || 0) * 100));
    setText($("strengthOut"), String(Math.round((Number(cfg.react_amount) || 0) * 100)));
    setFill($("strength"), Number($("strength")?.value) || 0);
    setSwitch($("autoLux"), Boolean(cfg.auto_lux));
    setText($("autoLuxWord"), cfg.auto_lux ? "ON" : "OFF");
    updateLuxReadout();
    fillSelect($("colorMode"), (snapshot.color_modes || []).map((mode) => [mode.id, mode.label]), cfg.react_color_mode);
    setText($("colorModeTag"), String(cfg.react_color_mode || "bands").toUpperCase());
    setSwitch($("whiteLeds"), Boolean(cfg.white_leds));
    setText($("whiteLedsWord"), cfg.white_leds ? "ON" : "OFF");
    fillSelect($("sampling"), SAMPLING_OPTIONS, cfg.sampling || "auto");
    setText($("samplingTag"), `${String(cfg.sampling || "auto").toUpperCase()} · ${String(cfg.layout || "auto").toUpperCase()}`);
    fillSelect($("styleSelect"), (snapshot.styles || []).map((style) => [style, style]), cfg.style);
    setText($("styleTag"), String(cfg.style || "").toUpperCase());
    if (document.activeElement !== $("brightness")) $("brightness").value = String(Math.round(Number(cfg.brightness ?? 100)));
    setText($("brightnessVal"), String(Math.round(Number(cfg.brightness ?? 100))));
    setAttr($("brightness"), "aria-valuetext", `${Math.round(Number(cfg.brightness ?? 100))}%`);
    setFill($("brightness"), Number($("brightness")?.value) || 0);
    const vibrance = Number(cfg.vibrance ?? 1);
    if (document.activeElement !== $("vibrance")) $("vibrance").value = String(Math.round(clamp(vibrance, 0.1, 4) * 10));
    setText($("vibranceVal"), `${vibrance.toFixed(1)}×`);
    setAttr($("vibrance"), "aria-valuetext", `${vibrance.toFixed(1)}×`);
    setFill($("vibrance"), ((Number($("vibrance")?.value) || 10) - 10) * (100 / 30));
    setSwitch($("dryRun"), Boolean(cfg.dry_run));
    setText($("dryRunWord"), cfg.dry_run ? "ON" : "OFF");
    // S5b Director + sources (keys normalized in S5a backend).
    setSwitch($("directorEnabled"), Boolean(cfg.director_enabled));
    setText($("directorEnabledWord"), cfg.director_enabled ? "ON" : "OFF");
    const directorSens = Number(cfg.director_sensitivity ?? 1);
    if (document.activeElement !== $("directorSensitivity")) $("directorSensitivity").value = String(directorSens);
    setText($("directorSensitivityOut"), directorSens.toFixed(1));
    setAttr($("directorSensitivity"), "aria-valuetext", directorSens.toFixed(1));
    setFill($("directorSensitivity"), (Number($("directorSensitivity")?.value) || 0) / 2 * 100);
    fillSelect($("directorRate"), [[1, "1 Hz"], [2, "2 Hz"], [3, "3 Hz"], [4, "4 Hz"], [5, "5 Hz"]].map(([v, l]) => [String(v), l]), String(cfg.director_rate_hz ?? 2));
    setSwitch($("directorEffects"), cfg.director_effects !== false);
    setText($("directorEffectsWord"), cfg.director_effects !== false ? "ON" : "OFF");
    for (const [nodeId, key] of [
      ["directorEffectBreathing", "director_effect_breathing"],
      ["directorEffectCandle", "director_effect_candle"],
      ["directorEffectHeartbeat", "director_effect_heartbeat"],
      ["directorEffectSuspense", "director_effect_suspense"],
      ["directorEffectBeat", "director_effect_beat"],
      ["directorEffectFlash", "director_effect_flash"],
    ]) {
      setSwitch($(nodeId), cfg[key] !== false);
    }
    fillSelect($("videoSource"), [["mpv", "mpv"], ["screen", "Screen"]], cfg.video_source || "mpv");
    if (document.activeElement !== $("screenMonitor")) $("screenMonitor").value = cfg.screen_monitor || "";
    fillSelect($("screenFps"), [[1, "1 Hz"], [2, "2 Hz"], [3, "3 Hz"], [4, "4 Hz"], [5, "5 Hz"]].map(([v, l]) => [String(v), l]), String(cfg.screen_fps ?? 2));
    fillSelect($("audioSource"), [["mpv", "mpv"], ["system", "System"]], cfg.audio_source || "mpv");
    updateDirectorReadout();
    const lua = snapshot.lua || {};
    setText($("luaTag"), lua.installed ? (lua.stale ? "stale" : "installed") : "missing");
    renderPalette();
  }

  // ------------------------------------------------------------- shell + now (R1)
  // Five full-screen views moved around the existing panels (ids are
  // preserved; nothing re-mounts on a tab switch). Now is an honest
  // summary over real state only: every control reuses the setters the
  // owning modules already use (setSelectedGroup, applyScene/stopClips,
  // patchConfig for brightness/vibrance).
  let shellTab = "now";

  function openShellTab(tab, focus = false) {
    const previous = shellTab;
    shellTab = tab;
    document.querySelectorAll(".shell-tabs button").forEach((button) => {
      const active = button.dataset.shellTab === tab;
      button.classList.toggle("active", active);
      setAttr(button, "aria-selected", String(active));
      const tabIndex = active ? 0 : -1;
      if (button.tabIndex !== tabIndex) button.tabIndex = tabIndex;
    });
    // Focus was inside the view being hidden (e.g. a Now card acting as
    // a door): move it to the destination shell tab instead of losing
    // it to <body> when the activator disappears.
    const previousPanel = document.getElementById(`view-${previous}`);
    const focusWasInside =
      previous !== tab && document.activeElement && previousPanel?.contains(document.activeElement);
    document.querySelectorAll(".view").forEach((panel) => {
      const active = panel.id === `view-${tab}`;
      if (panel.hidden === active) panel.hidden = !active;
    });
    if (tab === "devices") {
      renderSource();
      renderGroupBus();
      renderShaper();
      renderEqBands();
      renderEqControls();
      renderMapper();
      drawEq();
      drawScope();
      syncChainArrows();
    }
    if (focus || focusWasInside) {
      const active = document.querySelector('.shell-tabs button[aria-selected="true"]');
      if (active) active.focus();
    }
    if (tab === "now") renderNow();
    if (tab === "rooms") {
      renderBrowserLights();
      renderGroupList();
      renderDevicesTab();
      renderStageSummary();
    }
    if (tab === "scenes") {
      renderSessionBoard();
      renderSceneCards();
    }
    if (tab === "mixer") renderChannels();
  }

  function bindShellTabs() {
    const tabs = [...document.querySelectorAll(".shell-tabs button")];
    tabs.forEach((button, index) => {
      button.addEventListener("click", () => openShellTab(button.dataset.shellTab));
      button.addEventListener("keydown", (event) => {
        let next = null;
        if (event.key === "ArrowRight" || event.key === "ArrowDown") next = (index + 1) % tabs.length;
        else if (event.key === "ArrowLeft" || event.key === "ArrowUp") next = (index - 1 + tabs.length) % tabs.length;
        else if (event.key === "Home") next = 0;
        else if (event.key === "End") next = tabs.length - 1;
        else return;
        event.preventDefault();
        openShellTab(tabs[next].dataset.shellTab, true);
      });
    });
    on("view-now", "click", (event) => {
      const stopAll = event.target.closest("[data-now-scene-stopall]");
      if (stopAll) {
        const name = stopAll.dataset.nowSceneStopall;
        tracks().filter((t) => t.hold && t.clip === name).forEach((t) => stopClips(t.ip));
        return undefined;
      }
      const playAll = event.target.closest("[data-now-scene-playall]");
      if (playAll) return applyScene(playAll.dataset.nowScenePlayall, "all");
      const stop = event.target.closest("[data-now-scene-stop]");
      if (stop) return stopClips(stop.dataset.nowSceneStop);
      const play = event.target.closest("[data-now-scene-play]");
      if (play) return applyScene(play.dataset.nowScenePlay, play.dataset.nowSceneTarget || "all");
      const room = event.target.closest("[data-now-group]");
      if (room) {
        setSelectedGroup(room.dataset.nowGroup);
        return undefined;
      }
      const goto = event.target.closest("[data-now-goto]");
      if (goto) openShellTab(goto.dataset.nowGoto);
      return undefined;
    });
    // T1: the remote Play is only a mirror — it moves focus to the orb,
    // the one real transport toggle. Remote Stop routes through the orb.
    on("nowPlayPause", "click", () => $("playBtn")?.focus());
    on("nowStop", "click", () => { if (state.snapshot?.session?.running) $("playBtn")?.click(); });
    // S1: EQ scope in Now is a readout that opens Devices (data-now-goto);
    // the scope switch itself stays in the EQ device, never duplicated here.
    on("nowBrightness", "input", () => {
      setText($("nowBrightnessVal"), $("nowBrightness").value);
      setAttr($("nowBrightness"), "aria-valuetext", `${$("nowBrightness").value}%`);
    });
    on("nowBrightness", "change", () => patchConfig({ brightness: Number($("nowBrightness").value) }));
    on("nowVibrance", "input", () => {
      const text = `${(Number($("nowVibrance").value) / 10).toFixed(1)}×`;
      setText($("nowVibranceVal"), text);
      setAttr($("nowVibrance"), "aria-valuetext", text);
    });
    on("nowVibrance", "change", () => patchConfig({ vibrance: Number($("nowVibrance").value) / 10 }));
    on("roomsStageTiles", "click", (event) => {
      // S2: zone headers select their group through the same funnel as
      // the group cards below (setSelectedGroup is the only writer).
      const zone = event.target.closest("[data-stage-group]");
      if (zone) {
        if (zone.dataset.stageGroup === "__ungrouped__") {
          setSelectedGroup(null);
          const rest = ungrouped();
          if (rest[0]) selectIp(rest[0].ip);
          renderStageSummary();
          return undefined;
        }
        setSelectedGroup(zone.dataset.stageGroup);
        renderStageSummary();
        return undefined;
      }
      const power = event.target.closest("[data-power-ip]");
      if (power) return toggleBulbPower(power.dataset.powerIp);
      // T2: a tile click only selects the bulb — the always-visible
      // bench below the plan shows it. The popover opens solely from
      // the bench's explicit button (plus the browser's own ⋯ door).
      const tile = event.target.closest("[data-bulb-tile]");
      if (tile) {
        selectIp(tile.dataset.bulbTile);
        return undefined;
      }
      return undefined;
    });
    on("roomsStageTiles", "input", (event) => {
      const slider = event.target.closest("[data-bulb-level]");
      if (slider) setAttr(slider, "aria-valuetext", `${slider.value}%`);
    });
    on("roomsStageTiles", "change", (event) => {
      const slider = event.target.closest("[data-bulb-level]");
      if (slider) setTrackGain(slider.dataset.bulbLevel, Number(slider.value));
    });
    // S2 bench: every control routes to the setter that already owns it.
    on("roomsDetail", "click", (event) => {
      const benchPower = event.target.closest("[data-bench-power]");
      if (benchPower) return toggleBulbPower(benchPower.dataset.benchPower);
      const benchFlag = event.target.closest("[data-bench-flag]");
      if (benchFlag) return toggleTrackFlag(benchFlag.dataset.benchFlagIp, benchFlag.dataset.benchFlag);
      const benchColor = event.target.closest("[data-bench-color]");
      if (benchColor) {
        const lamp = lightByIp(benchColor.dataset.benchColorIp);
        if (!lamp) return undefined;
        const hexValue = benchColor.dataset.benchColor;
        const saved = savedColors().find((item) => item.hex.toLowerCase() === hexValue.toLowerCase());
        return holdTrack(lamp.ip, hexValue, Number(saved?.brightness) || Number(lamp.dimming) || 100);
      }
      const benchNew = event.target.closest("[data-bench-newgroup]");
      if (benchNew) return groupEdit(null, [benchNew.dataset.benchNewgroup]);
      const benchGroup = event.target.closest("[data-bench-group]");
      if (benchGroup) return assignGroup(benchGroup.dataset.benchGroupIp, benchGroup.dataset.benchGroup);
      const rangeMove = event.target.closest("[data-range-move]");
      if (rangeMove) return moveRangeLight(rangeMove.dataset.rangeMove, Number(rangeMove.dataset.rangeDirection));
      // T2 absorbed popover fields, bulb target, same setters as the
      // popover bindings (bindBrowser/bindTrackPopover/bindTransport).
      const benchIdentify = event.target.closest("[data-bench-identify]");
      if (benchIdentify) {
        return action("/api/identify", { ip: benchIdentify.dataset.benchIdentify }, "Flashing the bulb…", benchIdentify);
      }
      if (event.target.closest("[data-bench-enable-all]")) return setAllEnabled(true);
      if (event.target.closest("[data-bench-enable-none]")) return setAllEnabled(false);
      const benchApplyWiz = event.target.closest("[data-bench-applywiz]");
      if (benchApplyWiz) {
        const card = benchApplyWiz.closest(".rooms-detail-card");
        const sceneSelect = card?.querySelector("[data-bench-wizscene]");
        const speedSlider = card?.querySelector("[data-bench-wizspeed]");
        const scene = Number(sceneSelect?.value);
        if (!scene) return undefined;
        const speed = clamp(Math.round(Number(speedSlider?.value) || 100), 20, 200);
        const label = sceneSelect.selectedOptions[0]?.textContent || `scene ${scene}`;
        return sendControl(benchApplyWiz.dataset.benchApplywiz, { scene, speed }, `${label} · speed ${speed}`, benchApplyWiz);
      }
      const benchForget = event.target.closest("[data-bench-forget]");
      if (benchForget) {
        const ip = benchForget.dataset.benchForget;
        const lamp = lightByIp(ip);
        if (!lamp) return undefined;
        // Inline two-step: the first click arms the button in place
        // (no remount, focus kept); the second click forgets.
        if (benchForget.dataset.armed !== "1") {
          benchForget.dataset.armed = "1";
          benchForget.textContent = "Confirm forget";
          setAttr(benchForget, "aria-label", `Confirm forgetting ${lamp.name || ip}`);
          return undefined;
        }
        if (state.popoverIp === ip) closeTrackPopover(false);
        return action("/api/light/delete", { ip }, `Forgot ${lamp.name || ip}`);
      }
      const menu = event.target.closest("[data-track-menu]");
      if (menu) return openTrackPopover(menu.dataset.trackMenu);
      return undefined;
    });
    on("roomsDetail", "input", (event) => {
      const picker = event.target.closest("[data-bench-picker]");
      if (picker) {
        const hexOut = document.querySelector(`[data-bench-hex="${CSS.escape(picker.dataset.benchPicker)}"]`);
        if (hexOut) setText(hexOut, picker.value);
        return;
      }
      const temp = event.target.closest("[data-bench-whitetemp]");
      if (temp) {
        state.control.temp = Number(temp.value);
        setAttr(temp, "aria-valuetext", `${temp.value} K`);
        setText(document.querySelector(`[data-bench-whitetemp-out="${CSS.escape(temp.dataset.benchWhitetemp)}"]`), `${temp.value} K`);
        const fill = `${clamp(((Number(temp.value) - 2200) / 4300) * 100, 0, 100)}%`;
        if (temp.style.getPropertyValue("--fill") !== fill) temp.style.setProperty("--fill", fill);
        return;
      }
      const wizSpeed = event.target.closest("[data-bench-wizspeed]");
      if (wizSpeed) {
        state.control.speed = Number(wizSpeed.value);
        setAttr(wizSpeed, "aria-valuetext", String(wizSpeed.value));
        setText(document.querySelector(`[data-bench-wizspeed-out="${CSS.escape(wizSpeed.dataset.benchWizspeed)}"]`), String(wizSpeed.value));
        const fill = `${clamp(((Number(wizSpeed.value) - 20) / 180) * 100, 0, 100)}%`;
        if (wizSpeed.style.getPropertyValue("--fill") !== fill) wizSpeed.style.setProperty("--fill", fill);
        return;
      }
      const slider = event.target.closest("[data-bulb-level]");
      if (!slider) return;
      setAttr(slider, "aria-valuetext", `${slider.value}%`);
      const out = document.querySelector(`[data-bench-level-val="${CSS.escape(slider.dataset.bulbLevel)}"]`);
      if (out) setText(out, slider.value);
      const fill = `${clamp(Number(slider.value) || 0, 0, 200) / 2}%`;
      if (slider.style.getPropertyValue("--fill") !== fill) slider.style.setProperty("--fill", fill);
    });
    on("roomsDetail", "change", (event) => {
      const picker = event.target.closest("[data-bench-picker]");
      if (picker) return sendControl(picker.dataset.benchPicker, { hex: picker.value }, `Color ${picker.value}`);
      const temp = event.target.closest("[data-bench-whitetemp]");
      if (temp) {
        const kelvin = clamp(Math.round(Number(temp.value) || 3000), 2200, 6500);
        state.control.temp = kelvin;
        return sendControl(temp.dataset.benchWhitetemp, { temp: kelvin }, `White ${kelvin} K`);
      }
      const zone = event.target.closest("[data-bench-zone]");
      if (zone) {
        return action("/api/light", { ip: zone.dataset.benchZone, zone: zone.value === "auto" ? "" : zone.value }, "Zone saved");
      }
      const enabled = event.target.closest("[data-bench-enabled]");
      if (enabled) {
        return action("/api/light", { ip: enabled.dataset.benchEnabled, enabled: enabled.checked }, enabled.checked ? "Bulb included" : "Bulb excluded");
      }
      const sceneSelect = event.target.closest("[data-bench-wizscene]");
      if (sceneSelect) {
        state.control.wizScene = sceneSelect.value;
        const apply = sceneSelect.closest(".bench-row")?.querySelector("[data-bench-applywiz]");
        if (apply) apply.disabled = !sceneSelect.value;
        return undefined;
      }
      const slider = event.target.closest("[data-bulb-level]");
      if (slider) setTrackGain(slider.dataset.bulbLevel, Number(slider.value));
    });
    on("roomsStageGroups", "click", (event) => {
      const card = event.target.closest("[data-stage-group]");
      if (!card) return;
      if (card.dataset.stageGroup === "__ungrouped__") {
        // Clear the group selection through the central setter, then
        // select the first ungrouped bulb so the stage derives the
        // Ungrouped view from the selected bulb.
        setSelectedGroup(null);
        const rest = ungrouped();
        if (rest[0]) selectIp(rest[0].ip);
        renderStageSummary();
        return;
      }
      setSelectedGroup(card.dataset.stageGroup);
      renderStageSummary();
    });
  }

  const NOW_ROOM_PAIRS = {
    Walls: ["#FFB340", "#FF6B35"],
    Shelf: ["#2DD4BF", "#1F7A8C"],
    Desk: ["#64D2FF", "#0A84FF"],
    Ambience: ["#BF5AF2", "#5E5CE6"],
  };
  const NOW_SCENE_PAIRS = {
    Focus: ["#3E9BDE", "#7A5FD0"],
    "Movie Night": ["#FF6B35", "#D9557A"],
    "Warm Evening": ["#FFD60A", "#FF6B35"],
  };
  const NOW_PAIR_FALLBACKS = [
    ["#FFB340", "#FF6B35"],
    ["#2DD4BF", "#1F7A8C"],
    ["#64D2FF", "#0A84FF"],
    ["#BF5AF2", "#5E5CE6"],
    ["#3E9BDE", "#7A5FD0"],
    ["#FFD60A", "#FF6B35"],
  ];

  function nowPairFor(name, table) {
    if (table[name]) return table[name];
    let hash = 0;
    for (const ch of String(name || "")) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
    return NOW_PAIR_FALLBACKS[hash % NOW_PAIR_FALLBACKS.length];
  }

  function nowScenePair(scene) {
    if (!scene) return null;
    if (NOW_SCENE_PAIRS[scene.name]) return NOW_SCENE_PAIRS[scene.name];
    const colors =
      scene.colors && typeof scene.colors === "object"
        ? Object.values(scene.colors).filter((v) => typeof v === "string" && v.startsWith("#"))
        : [];
    const unique = [...new Set(colors)];
    if (unique.length >= 2) return [unique[0], unique[1]];
    if (unique.length === 1) return [unique[0], unique[0]];
    return nowPairFor(scene.name, NOW_SCENE_PAIRS);
  }

  function nowHeroPair(names) {
    // Always a scene gradient: the playing/held scene when there is
    // one, otherwise the first real library scene (dimmed by scrim).
    const sceneName = names.length ? names[0] : sceneEntries()[0]?.name;
    const scenePair = sceneName ? nowScenePair(sceneEntries().find((s) => s.name === sceneName)) : null;
    if (scenePair) return scenePair;
    if (names.length) {
      const held = tracks().find((t) => t.hold && t.clip === names[0]);
      if (held?.hold?.rgb) {
        const c = `rgb(${held.hold.rgb.join(",")})`;
        return [c, c];
      }
    }
    const group = groupByName(state.selectedGroup);
    return group ? nowPairFor(group.name, NOW_ROOM_PAIRS) : NOW_PAIR_FALLBACKS[0];
  }

  function renderNow() {
    const snapshot = state.snapshot;
    if (!snapshot) return;
    const cfg = config();
    const running = Boolean(snapshot.session?.running);
    const reaction = reactionInfo();
    const names = clipNames();
    const hero = $("nowHero");
    if (hero) {
      const pair = nowHeroPair(names);
      const bg = `radial-gradient(120% 140% at 18% 0%, ${pair[0]} 0%, ${pair[1]} 42%, #8e2a5c 74%, #4a1e5c 100%)`;
      if (hero.dataset.bg !== bg) {
        hero.dataset.bg = bg;
        hero.style.setProperty("background", bg);
      }
      hero.classList.toggle("hero-dim", !running);
    }
    setText($("nowHeroChipText"), !running ? "Stopped" : names.length ? "Now playing · Scene" : "Now playing");
    setText($("nowHeroRate"), `${reaction?.audio ? "Audio" : "Video"} · ${cfg.mode || "attach"}`);
    // S1 sentence title, derived only from real holds: a scene name is
    // "playing" only while sync runs and a group fully holds it.
    const leadStates = names.length === 1 ? groups().map((g) => [g.name, groupClipState(g, { name: names[0] })]) : [];
    const inGroups = leadStates.filter(([, s]) => s === "all").map(([n]) => n);
    const partialGroups = leadStates.filter(([, s]) => s === "some").map(([n]) => n);
    setText(
      $("nowState"),
      !running
        ? names.length
          ? `${names.join(", ")} loaded — sync stopped.`
          : "Stopped"
        : names.length === 1
          ? inGroups.length
            ? `${names[0]} is playing in ${inGroups.join(", ")}.`
            : partialGroups.length
              ? `${names[0]} is playing in part of the room.`
              : `${names[0]} is playing.`
          : names.length > 1
            ? `${names.join(", ")} are playing.`
            : "Sync is running.",
    );
    setText(
      $("nowScene"),
      !names.length
        ? running
          ? "Live reaction — no scene hold"
          : "No scene playing"
        : running
          ? partialGroups.length
            ? `Partial in ${partialGroups.join(", ")}`
            : inGroups.length
              ? `Playing in ${inGroups.join(", ")}`
              : "Playing"
          : "Loaded — sync stopped",
    );
    const playPause = $("nowPlayPause");
    if (playPause) {
      const glyph = running ? "❚❚" : "▶";
      if (playPause.textContent !== glyph) playPause.textContent = glyph;
      const playLabel = running ? "Pause sync" : "Play sync";
      if (playPause.getAttribute("aria-label") !== playLabel) playPause.setAttribute("aria-label", playLabel);
      setAttr(playPause, "aria-pressed", String(running));
    }
    setText($("nowHeroSub"), running ? $("mediaName")?.textContent || "Live" : "Sync is stopped — press play");
    const enabledCount = lights().filter((light) => light.enabled).length;
    setText($("nowOnline"), `Dry run ${cfg.dry_run ? "on" : "off"} · ${enabledCount} / ${lights().length} lights online`);
    setText($("nowFilmChip"), $("mediaName")?.textContent || "—");
    renderNowRooms();
    renderNowScenes();
    renderNowSliders();
    renderNowEq();
    renderNowChain();
    renderNowMixer();
  }

  // S1 Light Levels bank: one card per real group at the foot of the field.
  // The slider is the existing group-trim control — data-group-dim /
  // data-group-val, previewed on input and committed by setGroupDim on
  // change (the same wiring as the Rooms detail trim and the browser
  // group rows) — so a level written here is the same value everywhere.
  function renderNowRooms() {
    const host = $("nowRooms");
    if (!host) return;
    const list = groups();
    setText($("nowRoomsCount"), `${list.length} groups · ${list.reduce((n, g) => n + g.ips.length, 0)} bulbs`);
    const anySolo = list.some((g) => g.solo);
    const key = JSON.stringify(list.map((g) => [g.name, g.ips, g.dim, g.mute, g.solo, anySolo, groupUi(g.name).on, state.selectedGroup === g.name]));
    if (sameRender(host, key)) return;
    const html = list.length
      ? list.map((g) => {
          const names = g.ips.map((ip) => lightByIp(ip)?.name || ip).join(" · ");
          const word = g.mute ? "Muted" : g.solo ? "Solo" : groupAudible(g.name) ? "On" : "Off";
          return `<article class="now-level${state.selectedGroup === g.name ? " selected" : ""}"><div class="now-level-head"><button type="button" class="now-level-name" data-now-group="${esc(g.name)}" aria-pressed="${state.selectedGroup === g.name}" aria-label="Select ${esc(g.name)} group">${esc(g.name)}</button><span class="now-level-val"><b data-group-val="${esc(g.name)}">${g.dim}</b>%</span></div><p class="now-level-bulbs" title="${esc(word)} · ${esc(names)}">${word} · ${esc(names)}</p><input class="slider now-level-slider" type="range" min="0" max="100" step="1" value="${g.dim}" data-group-dim="${esc(g.name)}" aria-label="Light level ${esc(g.name)}" aria-valuetext="${g.dim}%"></article>`;
        }).join("")
      : '<div class="empty">No groups yet. Create one in Rooms.</div>';
    if (mountHTML(host, html, key)) {
      host.querySelectorAll("[data-group-dim]").forEach((slider) => {
        const fill = `${slider.value}%`;
        if (slider.style.getPropertyValue("--fill") !== fill) slider.style.setProperty("--fill", fill);
      });
      // T1 vignette dots rebuild with the same signature as the bank:
      // one dot per group filled to its real dim level.
      const vHost = $("nowVignetteDots");
      if (vHost) {
        vHost.innerHTML = list.map((g) => `<span class="now-vdot" title="${esc(g.name)} ${g.dim}%"></span>`).join("");
        vHost.querySelectorAll(".now-vdot").forEach((dot, index) => {
          dot.style.setProperty("--lvl", `${list[index].dim}%`);
          dot.style.setProperty("--c", nowPairFor(list[index].name, NOW_ROOM_PAIRS)[0]);
        });
      }
    }
  }

  function renderNowScenes() {
    const host = $("nowScenes");
    if (!host) return;
    const scenes = sceneEntries();
    const list = boardGroups();
    setText($("nowScenesNote"), scenes.length ? `${scenes.length} saved ${scenes.length === 1 ? "look" : "looks"}` : "saved looks");
    // S1: the word comes from deriveSceneCardState (R3), untouched — the
    // same derivation the Scenes cards use, over the same group states.
    const derived = scenes.map((scene) => {
      const states = list.map((group) => groupClipState(group, scene));
      return { scene, ...deriveSceneCardState(scene, states, trackPlayingFor(scene)) };
    });
    const key = JSON.stringify([scenes.map((s) => s.name), derived.map((d) => [d.word, d.playing])]);
    if (sameRender(host, key)) return;
    const html = scenes.length && list.length
      ? derived.map(({ scene, word, playing }) => {
          const buttons = `<button type="button" class="now-scene-play" data-now-scene-playall="${esc(scene.name)}" aria-label="Play ${esc(scene.name)} everywhere" aria-pressed="${playing}" title="${esc(scene.name)} → every group">▶ Play everywhere</button><button type="button" class="now-scene-stop" data-now-scene-stopall="${esc(scene.name)}" aria-label="Stop this scene ${esc(scene.name)}" title="Stop this scene ${esc(scene.name)}">■ Stop this scene</button>`;
          return `<article class="now-scene-tile${playing ? " playing" : ""}"><span class="now-scene-orb" data-scene-orb="${esc(scene.name)}" aria-hidden="true"></span><span class="now-scene-meta"><b>${esc(scene.name)}</b><span class="now-scene-state">${word}</span></span><span class="now-scene-actions">${buttons}</span></article>`;
        }).join("")
      : `<div class="empty">${scenes.length ? "No groups yet. Create one in Rooms." : "No scenes yet. Capture one in Scenes."}</div>`;
    if (mountHTML(host, html, key)) {
      host.querySelectorAll("[data-scene-orb]").forEach((orb) => {
        const pair = nowPairFor(orb.dataset.sceneOrb, NOW_SCENE_PAIRS);
        orb.style.setProperty("--c1", pair[0]);
        orb.style.setProperty("--c2", pair[1]);
      });
    }
  }

  function renderNowSliders() {
    const cfg = config();
    const brightness = String(Math.round(Number(cfg.brightness ?? 100)));
    const nowBrightness = $("nowBrightness");
    if (nowBrightness && document.activeElement !== nowBrightness && nowBrightness.value !== brightness) {
      nowBrightness.value = brightness;
    }
    setText($("nowBrightnessVal"), brightness);
    if (nowBrightness) setAttr(nowBrightness, "aria-valuetext", `${brightness}%`);
    const vibrance = Number(cfg.vibrance ?? 1);
    const vibSlider = String(Math.round(clamp(vibrance, 0.1, 4) * 10));
    const nowVibrance = $("nowVibrance");
    if (nowVibrance && document.activeElement !== nowVibrance && nowVibrance.value !== vibSlider) {
      nowVibrance.value = vibSlider;
    }
    setText($("nowVibranceVal"), `${vibrance.toFixed(1)}×`);
    if (nowVibrance) setAttr(nowVibrance, "aria-valuetext", `${vibrance.toFixed(1)}×`);
    setText($("nowLightFoot"), `Style ${cfg.style || "—"} · Vibrance ${vibrance.toFixed(1)}× · Auto Lux ${cfg.auto_lux ? "on" : "off"}`);
  }

  let nowEqCurveSig = "";

  // S1: the EQ summary curve is an SVG with shape — a sampled path from
  // curveGain over a log axis, numbered nodes, and the selected band
  // filled amber with a white ring. Rebuilt only when its signature
  // changes (mountHTML key), never on a poll write.
  function drawNowEqCurve() {
    const host = $("nowEqCurve");
    if (!host) return;
    const bands = eqBands();
    const sig = JSON.stringify([
      state.eqScope,
      state.selectedGroup,
      state.eq.signature,
      state.eq.selected,
      state.eq.scale,
      state.eq.adaptive,
      bands.map((band) => [band.freq, band.gain, band.q, band.slope, band.enabled, band.type, band.color]),
    ]);
    if (sig === nowEqCurveSig) return;
    nowEqCurveSig = sig;
    if (!bands.length) {
      mountHTML(host, '<p class="now-note">No EQ bands in the current plan.</p>', sig);
      return;
    }
    const W = 640;
    const H = 120;
    const padX = 16;
    const padTop = 14;
    const padBot = 14;
    const xFor = (freq) => padX + (Math.log(clamp(Number(freq) || 20, 20, 20000) / 20) / Math.log(1000)) * (W - padX * 2);
    const yFor = (gain) => padTop + ((18 - clamp(gain, -18, 18)) / 36) * (H - padTop - padBot);
    const points = [];
    for (let i = 0; i <= 60; i += 1) {
      const f = 20 * Math.pow(1000, i / 60);
      points.push(`${xFor(f).toFixed(1)},${yFor(curveGain(f, bands)).toFixed(1)}`);
    }
    const nodes = bands
      .map((band, index) => {
        const selected = index === state.eq.selected;
        const off = band.enabled === false;
        const x = xFor(band.freq).toFixed(1);
        const y = yFor(curveGain(band.freq, bands));
        const fill = selected ? "#fcbe11" : off ? "#2b2b30" : "#101013";
        const stroke = selected ? "#ffffff" : off ? "#98989f" : "rgba(255,255,255,.65)";
        const ink = selected ? "#171106" : off ? "#a8a8ad" : "#f5f5f7";
        return `<circle cx="${x}" cy="${y.toFixed(1)}" r="${selected ? 11 : 8}" fill="${fill}" stroke="${stroke}" stroke-width="${selected ? 3 : 2}"/><text x="${x}" y="${(y + 4).toFixed(1)}" text-anchor="middle" font-size="11" font-weight="800" fill="${ink}">${index + 1}</text>`;
      })
      .join("");
    const svg = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" aria-hidden="true"><line x1="${padX}" x2="${W - padX}" y1="${yFor(0).toFixed(1)}" y2="${yFor(0).toFixed(1)}" stroke="rgba(255,255,255,.35)" stroke-width="1" stroke-dasharray="5 5"/><path d="M ${points.join(" L ")}" fill="none" stroke="#fcbe11" stroke-width="3" stroke-linejoin="round" stroke-linecap="round"/>${nodes}</svg>`;
    mountHTML(host, svg, sig);
  }

  function renderNowEq() {
    // S1: scope is a readout with a word (GLOBAL or the group), never a
    // second selector — clicking it opens Devices, where scope is set.
    const scopeWord = state.eqScope === "group" ? `Group ${state.selectedGroup || "—"}` : "Global";
    setText($("nowEqScopeWord"), scopeWord);
    const scopeBtn = $("nowEqScope");
    if (scopeBtn) setAttr(scopeBtn, "aria-label", `EQ scope ${scopeWord}. Open Devices.`);
    const band = currentBand();
    const sel = band ? `Band ${state.eq.selected + 1} · ${Math.round(Number(band.freq) || 0)} Hz · ${eqBandGainText(band)} · ${band.enabled === false ? "Off" : "On"}` : "no band";
    setAttr($("nowEqCurve"), "aria-label", `EQ summary: ${(state.snapshot?.bands || []).length} bands, ${sel}, scope ${scopeWord}`);
    setText(
      $("nowEqNote"),
      `${(state.snapshot?.bands || []).length} bands · ${sel} · ${scopeWord} · Audio only in Video`,
    );
    drawNowEqCurve();
  }

  function renderNowChain() {
    const host = $("nowChain");
    if (!host) return;
    const cfg = config();
    const comp = compEffective();
    const selected = state.selectedGroup || "—";
    const selGroup = groupByName(selected);
    const light = selectedLight();
    const note = [
      `Mapper is read-only · ${(state.snapshot?.bands || []).length} bands`,
      `${selected} trim ${Math.round((selGroup?.gain ?? 1) * 100)}`,
      light ? `${light.name || light.ip} follows` : "no track selected",
      `${String(cfg.mode || "attach").toUpperCase()} · ${reactionInfo()?.label || "—"}`,
      `Dynamics ${comp.enabled ? "On" : "Bypassed"}`,
    ].join(" · ");
    const key = JSON.stringify([note, state.selectedGroup, cfg.mode, comp.enabled]);
    if (sameRender(host, key)) return;
    const html = `<p class="now-chain-line"><b>00</b> Source → <b>01</b> EQ → <b>02</b> Dynamics → <b>03</b> Mapper → <b>04</b> Group bus → <b>05</b> Color Shaper</p><p class="now-note">${esc(note)}</p>`;
    mountHTML(host, html, key);
  }

  function renderNowMixer() {
    const host = $("nowMixer");
    if (!host) return;
    const list = groups();
    const key = JSON.stringify(list.map((g) => [g.name, Math.round(g.gain * 100), g.mute, g.solo, state.selectedGroup === g.name]));
    if (sameRender(host, key)) return;
    const html = list.length
      ? list.map((g) => {
          const level = Math.round(g.gain * 100);
          return `<button type="button" class="now-mixrow${g.mute ? " mutedrow" : ""}" data-now-goto="mixer" data-now-mixgroup="${esc(g.name)}" aria-label="${esc(g.name)} level ${level}%${g.mute ? ", muted" : g.solo ? ", solo" : ""}"><span>${esc(g.name)}</span><span class="bar"><i data-now-mixlevel="${level}"></i></span><output>${g.mute ? "Muted" : `${level}%`}</output></button>`;
        }).join("")
      : '<div class="empty">No groups yet.</div>';
    if (mountHTML(host, html, key)) {
      host.querySelectorAll("[data-now-mixlevel]").forEach((fill) => {
        const row = fill.closest(".now-mixrow");
        if (!row) return;
        const pair = nowPairFor(row.dataset.nowMixgroup, NOW_ROOM_PAIRS);
        row.style.setProperty("--c1", pair[0]);
        row.style.setProperty("--c2", pair[1]);
        const width = `${clamp(Number(fill.dataset.nowMixlevel) || 0, 0, 200) / 2}%`;
        if (fill.style.getPropertyValue("--lvl") !== width) fill.style.setProperty("--lvl", width);
      });
    }
  }

  // One word precedence for every surface (tiles, stage head, detail):
  // Offline -> Off (enabled === false) -> Muted -> Held -> Solo ->
  // inaudible group (Off) -> On/Standby. The tiles share this order and
  // read "Following" for the last step instead of the power word.
  function bulbStateWord(light) {
    const track = trackByIp(light.ip);
    const group = groupOfIp(light.ip);
    if (!light.online) return "Offline";
    if (light.enabled === false) return "Off";
    if (track?.mute || group?.mute) return "Muted";
    if (track?.hold) return "Held";
    if (group?.solo) return "Solo";
    if (group && !groupAudible(group.name)) return "Off";
    return light.state ? "On" : "Standby";
  }

  // S2 bench (was the R2 side detail), T2 absorption: the selected-bulb
  // editor under the plan, always visible. Every control reuses the
  // setter that already owns it — colour swatches holdTrack with the
  // saved brightness, like the shaper palette, Power toggleBulbPower,
  // Mute/Solo toggleTrackFlag, membership assignGroup, range order
  // moveRangeLight, trim data-group-dim/setGroupDim, Level setTrackGain.
  // T2 also absorbs the popover's single-bulb fields here (picker direct
  // send, white temp, WiZ scene/speed, zone, sync inclusion, Identify,
  // two-step Forget) with the popover's own setters at target=bulb. The
  // popover survives only as the residual broad-target surface (target
  // bulb/group/all direct sends + direct dimming), opened from the
  // bench button below. Model/Firmware/RSSI/watts rows appear only when
  // the light object carries them; watts tick through a directed setText
  // so they never remount the bench mid-drag.
  function renderBulbDetail(stageEntry) {
    const host = $("roomsDetailBody");
    if (!host) return;
    const light = selectedLight();
    if (!light) {
      mountHTML(host, '<div class="rooms-detail-card"><b>No bulb selected</b><span class="rooms-detail-note">No bulbs yet. Use <b>Scan</b> in the browser to find them.</span></div>', "empty");
      return;
    }
    const group = groupOfIp(light.ip);
    const trimGroup = group || stageEntry;
    const track = trackByIp(light.ip);
    const watts = Number(light.power);
    const hasPower = light.power != null && Number.isFinite(watts);
    // Derived snapshot tracks expose `level` (percent), not mix-entry
    // `gain` — same fallback as the Shaper (S4 micro), so the bench Level
    // reads back the persisted write instead of always falling back to 100.
    const level = Number.isFinite(Number(track?.gain))
      ? Math.round(Number(track.gain) * 100)
      : Number.isFinite(Number(track?.level))
        ? Math.round(Number(track.level))
        : 100;
    const rank = rangeRank(light.ip);
    const total = lights().length;
    const colors = savedColors().slice(0, 8);
    // T2 absorbed popover fields (bulb target): the reported white
    // temperature, the WiZ scene choice and the zone list ride the same
    // signature, with the same fallbacks renderControl uses in the
    // popover. Speed and the control-derived temperature fallback do
    // NOT: the sliders themselves write those values on input, so a key
    // entry would remount the bench under the pointer on the next poll
    // (micro T2). They update through directed writes below instead.
    const reportedTemp = light.temp != null && Number.isFinite(Number(light.temp)) ? Number(light.temp) : null;
    const benchTemp = clamp(Math.round(reportedTemp ?? state.control.temp ?? 3000), 2200, 6500);
    const wizScenes = state.snapshot?.wiz_scenes || [];
    const benchSceneId = wizScenes.some((scene) => String(scene.id) === String(state.control.wizScene))
      ? String(state.control.wizScene)
      : String(wizScenes[0]?.id ?? "");
    const benchSpeed = clamp(Math.round(Number(state.control.speed) || 100), 20, 200);
    // Key first, like renderChannels: everything the bench shows except the
    // watts value and RSSI (same directed-update contract as R2).
    const sig = JSON.stringify([
      light.ip, light.name, light.zone, light.online, light.state, light.enabled,
      light.model || "", light.firmware || "", hasPower,
      group?.name || "", group?.mute, group?.solo, anySolo(),
      group ? groupUi(group.name).on : null,
      track?.mute, track?.solo, track?.hold || null, level,
      trimGroup?.name || "", trimGroup?.dim,
      colorOf(light), rank, total,
      groups().map((g) => g.name),
      colors.map((c) => c.hex),
      light.temp ?? null, benchSceneId,
      (state.snapshot?.zones || []).join(","),
      wizScenes.map((scene) => [scene.id, scene.name]),
    ]);
    if (sameRender(host, sig)) {
      const node = host.querySelector(".rooms-detail-power");
      if (node && hasPower) setText(node, `${round1(watts)} W`);
      // Directed mirrors for the two slider-owned values (watts pattern):
      // value/readout/valtext/fill update in place, and never while that
      // slider holds focus (Shaper S4 guard), so a poll mid-drag neither
      // remounts the bench nor steps on the slider under the pointer.
      // Reported temp keeps riding the signature above — server state.
      const syncDirected = (selector, readoutSelector, value, valuetext) => {
        const slider = host.querySelector(selector);
        if (!slider || document.activeElement === slider) return;
        if (slider.value !== String(value)) slider.value = String(value);
        setAttr(slider, "aria-valuetext", valuetext);
        const out = host.querySelector(readoutSelector);
        if (out) setText(out, valuetext);
        const min = Number(slider.min);
        const max = Number(slider.max);
        const fill = `${clamp(((Number(slider.value) - min) / (max - min)) * 100, 0, 100)}%`;
        if (slider.style.getPropertyValue("--fill") !== fill) slider.style.setProperty("--fill", fill);
      };
      syncDirected("[data-bench-whitetemp]", "[data-bench-whitetemp-out]", benchTemp, `${benchTemp} K`);
      syncDirected("[data-bench-wizspeed]", "[data-bench-wizspeed-out]", benchSpeed, String(benchSpeed));
      return;
    }
    const rows = [
      ["IP", light.ip],
      ["Zone", light.zone || "auto"],
      ["Group", group ? group.name : "Ungrouped"],
    ];
    if (light.model) rows.push(["Model", light.model]);
    if (light.firmware) rows.push(["Firmware", `FW ${light.firmware}`]);
    if (light.rssi != null && light.rssi !== "" && Number.isFinite(Number(light.rssi))) rows.push(["RSSI", `${light.rssi} dBm`]);
    else if (light.online && light.rssi == null) rows.push(["RSSI", "online"]);
    if (hasPower) rows.push(["Power", `${round1(watts)} W`]);
    const name = light.name || light.ip;
    const shownHex = colorOf(light);
    const swatches = colors.length
      ? colors.map((item) => {
          const isOn = Boolean(track?.hold?.rgb) && JSON.stringify(hexToRgb(item.hex)) === JSON.stringify(track.hold.rgb);
          const atSaved = item.brightness && item.brightness !== 100 ? ` at ${item.brightness}%` : "";
          return `<button type="button" class="bench-swatch${isOn ? " on" : ""}" data-c="${esc(item.hex)}" data-bench-color="${esc(item.hex)}" data-bench-color-ip="${esc(light.ip)}" aria-pressed="${isOn}" aria-label="Hold ${esc(item.hex)} on ${esc(name)}${atSaved}" title="${esc(item.hex)} — click to hold${atSaved}"></button>`;
        }).join("")
      : '<span class="bench-note">No saved colours — open track controls to pick one.</span>';
    const benchSwitch = (label, checked, attrs) => `<div class="bench-switch-row"><span class="bench-switch-label">${label}</span><button type="button" class="switch bench-switch${checked ? " on" : ""}" role="switch" aria-checked="${checked}" ${attrs} aria-label="${label} ${esc(name)}"></button><span class="bench-switch-state">${checked ? "ON" : "OFF"}</span></div>`;
    const memberChips = [
      ...groups().map((g) => {
        const current = group?.name === g.name;
        return `<button type="button" class="bench-chip${current ? " on" : ""}" data-bench-group="${esc(g.name)}" data-bench-group-ip="${esc(light.ip)}" aria-pressed="${current}" aria-label="${current ? `${esc(g.name)} is the current group` : `Move ${esc(name)} to ${esc(g.name)}`}">${current ? `${esc(g.name)} — member ✓` : `Move to ${esc(g.name)}`}</button>`;
      }).join(""),
      `<button type="button" class="bench-chip${!group ? " on" : ""}" data-bench-group="" data-bench-group-ip="${esc(light.ip)}" aria-pressed="${!group}" aria-label="Remove ${esc(name)} from its group">No group</button>`,
      `<button type="button" class="bench-chip" data-bench-newgroup="${esc(light.ip)}" aria-label="New group for ${esc(name)}">+ New group…</button>`,
    ].join("");
    const trim = trimGroup
      ? `<div class="rooms-detail-trim"><div class="rooms-detail-trim-head"><span class="t">Group trim · ${esc(trimGroup.name)}</span><span class="gc-val" data-group-val="${esc(trimGroup.name)}">${trimGroup.dim}</span></div><input class="slider gc-slider" type="range" min="0" max="100" value="${trimGroup.dim}" data-group-dim="${esc(trimGroup.name)}" aria-label="Group trim · ${esc(trimGroup.name)}" aria-valuetext="${trimGroup.dim}%"></div>`
      : '<p class="rooms-detail-note">Ungrouped — no group trim applies.</p>';
    const sceneOptions = wizScenes
      .map((scene) => `<option value="${esc(scene.id)}"${String(scene.id) === benchSceneId ? " selected" : ""}>${esc(scene.name)} (${esc(scene.id)})</option>`)
      .join("");
    const zoneOptions = ["auto", ...(state.snapshot?.zones || [])]
      .map((item) => `<option value="${esc(item)}"${item === (light.zone || "auto") ? " selected" : ""}>${esc(item === "auto" ? "Auto — from the layout" : item)}</option>`)
      .join("");
    const html = `<article class="rooms-detail-card bench-card">
      <div class="bench-grid">
        <section class="bench-col">
          <header class="rooms-detail-head"><span class="bulb-orb rooms-detail-orb" data-c="${esc(colorOf(light))}"></span><span class="rooms-detail-name"><b>${esc(name)}</b><span class="rooms-detail-sub">${esc(light.ip)} · ${esc(light.zone || "auto")}</span></span><span class="rooms-detail-word">${esc(bulbStateWord(light))}</span></header>
          <div class="rooms-detail-rows">${rows.map(([k, v]) => `<div class="rooms-detail-row"><span class="k">${esc(k)}</span><span class="v${k === "Power" ? " rooms-detail-power" : ""}" title="${esc(v)}">${esc(v)}</span></div>`).join("")}</div>
          <h3 class="bench-h">Colour — ${esc(name)}</h3>
          <div class="bench-swatches">${swatches}</div>
          <p class="bench-note">Selected: <b>${track?.hold ? `Held · #${track.hold.rgb.map((v) => Number(v).toString(16).padStart(2, "0")).join("")} · ${track.hold.dim ?? 100}%` : esc(shownHex)}</b></p>
          <div class="bench-picker-row"><input type="color" class="bench-picker" data-bench-picker="${esc(light.ip)}" value="${esc(shownHex)}" aria-label="Send a colour directly to ${esc(name)}"><span class="bench-hex" data-bench-hex="${esc(light.ip)}">${esc(shownHex)}</span><span class="bench-note">Picker sends directly — no hold.</span></div>
          ${benchSwitch("Power", Boolean(light.state), `data-bench-power="${esc(light.ip)}"`)}
          ${benchSwitch("Mute", Boolean(track?.mute), `data-bench-flag="mute" data-bench-flag-ip="${esc(light.ip)}"`)}
          ${benchSwitch("Solo", Boolean(track?.solo), `data-bench-flag="solo" data-bench-flag-ip="${esc(light.ip)}"`)}
        </section>
        <section class="bench-col">
          <h3 class="bench-h">Membership &amp; range order</h3>
          <p class="bench-note">Member of <b>${esc(group ? group.name : "no group")}</b></p>
          <div class="bench-chips">${memberChips}</div>
          <h4 class="bench-h">Range order (bass → treble)</h4>
          <div class="bench-stepper">
            <button type="button" data-range-move="${esc(light.ip)}" data-range-direction="-1" aria-label="Decrease range order for ${esc(name)}" ${rank <= 0 ? "disabled" : ""}>−</button>
            <b>Order ${rank + 1} of ${total}</b>
            <button type="button" data-range-move="${esc(light.ip)}" data-range-direction="1" aria-label="Increase range order for ${esc(name)}" ${rank >= total - 1 ? "disabled" : ""}>+</button>
          </div>
          <p class="bench-note">Order decides where this bulb sits in the ${total}-stop range gradient, bass (1) to treble (${total}).</p>
        </section>
        <section class="bench-col">
          <h3 class="bench-h">Levels — this bulb &amp; its group</h3>
          ${trim}
          <div class="bench-level">
            <div class="rooms-detail-trim-head"><span class="t">Level — track gain</span><span class="bench-level-val"><b data-bench-level-val="${esc(light.ip)}">${level}</b>%</span></div>
            <input class="slider gc-slider bench-level-slider" type="range" min="0" max="200" step="1" value="${level}" data-bulb-level="${esc(light.ip)}" aria-label="Track gain — ${esc(name)}" aria-valuetext="${level}%">
            <p class="bench-note"><b>Level is track gain only</b> — it multiplies the synced colour sent to ${esc(name)}. Group trim multiplies every ${esc(group ? `${group.name} ` : "")}bulb after its track gains.</p>
          </div>
        </section>
      </div>
      <section class="bench-direct" aria-label="Direct controls for ${esc(name)}">
        <h3 class="bench-h">Direct — ${esc(name)} only</h3>
        <div class="bench-direct-grid">
          <div class="bench-row"><span class="bench-switch-label">White temperature</span><input class="slider gc-slider bench-direct-slider" type="range" min="2200" max="6500" step="100" value="${benchTemp}" data-bench-whitetemp="${esc(light.ip)}" aria-label="White temperature for ${esc(name)}" aria-valuetext="${benchTemp} K"><output class="bench-out" data-bench-whitetemp-out="${esc(light.ip)}">${benchTemp} K</output></div>
          <div class="bench-row"><span class="bench-switch-label">WiZ scene</span><select class="group-select bench-select" data-bench-wizscene="${esc(light.ip)}" aria-label="WiZ scene for ${esc(name)}">${sceneOptions || '<option value="">No WiZ scenes</option>'}</select><input class="slider gc-slider bench-direct-slider" type="range" min="20" max="200" step="5" value="${benchSpeed}" data-bench-wizspeed="${esc(light.ip)}" aria-label="WiZ scene speed for ${esc(name)}" aria-valuetext="${benchSpeed}"><output class="bench-out" data-bench-wizspeed-out="${esc(light.ip)}">${benchSpeed}</output><button type="button" class="ghost" data-bench-applywiz="${esc(light.ip)}" aria-label="Apply WiZ scene to ${esc(name)}"${benchSceneId ? "" : " disabled"}>Apply</button></div>
          <div class="bench-row"><span class="bench-switch-label">Zone</span><select class="group-select bench-select" data-bench-zone="${esc(light.ip)}" aria-label="Zone for ${esc(name)}">${zoneOptions}</select></div>
          <div class="bench-row"><span class="bench-switch-label">Sync inclusion</span><label class="check bench-check"><input type="checkbox" data-bench-enabled="${esc(light.ip)}"${light.enabled ? " checked" : ""}> Included</label><button type="button" class="ghost" data-bench-enable-all aria-label="Include every bulb in the sync">All</button><button type="button" class="ghost" data-bench-enable-none aria-label="Keep every bulb out of the sync">None</button></div>
          <div class="bench-row"><button type="button" class="ghost" data-bench-identify="${esc(light.ip)}" aria-label="Identify ${esc(name)} (flash)">Identify</button><button type="button" class="ghost danger bench-forget" data-bench-forget="${esc(light.ip)}" aria-label="Forget ${esc(name)}">Forget</button><span class="bench-note">Forget removes ${esc(name)} from the panel; the bulb keeps its colour. Group/all direct sends stay in track controls below.</span></div>
        </div>
      </section>
      <button type="button" class="rooms-detail-open" data-track-menu="${esc(light.ip)}" aria-label="Open ${esc(name)} controls in the track popover">Open track controls</button>
    </article>`;
    mountHTML(host, html, sig);
    paintColors(host);
    const levelSlider = host.querySelector("[data-bulb-level]");
    if (levelSlider) {
      const fill = `${clamp(level, 0, 200) / 2}%`;
      if (levelSlider.style.getPropertyValue("--fill") !== fill) levelSlider.style.setProperty("--fill", fill);
    }
    host.querySelectorAll("[data-bench-whitetemp], [data-bench-wizspeed]").forEach((slider) => {
      const min = Number(slider.min);
      const max = Number(slider.max);
      const fill = `${clamp(((Number(slider.value) - min) / (max - min)) * 100, 0, 100)}%`;
      if (slider.style.getPropertyValue("--fill") !== fill) slider.style.setProperty("--fill", fill);
    });
  }

  function renderStageSummary() {
    const titleEl = $("roomsStageTitle");
    if (!titleEl) return;
    const list = groups();
    const selLight = selectedLight();
    const selGroupName = selLight ? groupOfIp(selLight.ip)?.name : null;
    let stageName, stageIps, stageEntry = null;
    if (selLight && !groupOfIp(selLight.ip) && ungrouped().length) {
      // The selected bulb's own membership wins over the group-bus
      // fallback selection, so Ungrouped stays shown after its click.
      stageName = "Ungrouped";
      stageIps = ungrouped().map((l) => l.ip);
    } else if (selGroupName) {
      stageEntry = list.find((g) => g.name === selGroupName) || null;
      stageName = selGroupName;
      stageIps = stageEntry ? stageEntry.ips : [];
    } else if (!state.selectedGroup && ungrouped().length) {
      stageName = "Ungrouped";
      stageIps = ungrouped().map((l) => l.ip);
    } else {
      stageEntry = groupByName(state.selectedGroup) || list[0] || null;
      stageName = stageEntry ? stageEntry.name : "Ungrouped";
      stageIps = stageEntry ? stageEntry.ips : ungrouped().map((l) => l.ip);
    }
    // T2: the window title is a sentence derived from the selected bulb
    // and its real state word/membership — never invented copy.
    const selWord = selLight ? bulbStateWord(selLight) : null;
    const selLower = { On: "on", Off: "off", Muted: "muted", Held: "held", Solo: "solo", Standby: "on standby", Offline: "offline" }[selWord] || "off";
    setText(
      titleEl,
      selLight
        ? `${selLight.name || selLight.ip} is ${selLower}${selGroupName ? ` in ${selGroupName}` : " and has no group"}.`
        : `${stageName} — ${stageIps.length} bulbs.`,
    );
    const word = !stageEntry ? "On" : stageEntry.mute ? "Muted" : stageEntry.solo ? "Solo" : groupAudible(stageName) ? "On" : "Off";
    setText(
      $("roomsStageSub"),
      stageEntry
        ? `${stageIps.length} bulbs · ${Math.round((stageEntry.gain ?? 1) * 100)}% · ${word}`
        : `${stageIps.length} bulbs · No group trim · ${word}`,
    );
    setText($("roomsStageBulb"), selLight ? `Selected bulb · ${selLight.name || selLight.ip} · ${selLight.ip}` : "Select a bulb to drive it from the bench below");
    const dot = $("roomsStageDot");
    if (dot) {
      const color = stageEntry?.color || "#98989f";
      if (dot.style.getPropertyValue("--c") !== color) dot.style.setProperty("--c", color);
    }
    // S2 plan: every group is a territory cell and its bulbs flow inside
    // it (flex-wrap) — no absolute positioning, so tiles can never overlap.
    // The head above still derives the selected group the R2 way; the plan
    // itself always shows every zone.
    const rest = ungrouped();
    const wordFor = (ips, entry) => {
      if (entry?.mute) return "Muted";
      if (!ips.length) return "Off";
      if (entry && !groupAudible(entry.name)) return "Off";
      const onCount = ips.filter((ip) => {
        const l = lightByIp(ip);
        const t = trackByIp(ip);
        return Boolean(l?.online && l.enabled !== false && l.state && !t?.mute);
      }).length;
      return onCount === 0 ? "Off" : onCount === ips.length ? "On" : "Mixed";
    };
    const zones = [
      ...list.map((g) => ({ name: g.name, ips: g.ips, entry: g })),
      ...(rest.length ? [{ name: "Ungrouped", ips: rest.map((l) => l.ip), entry: null }] : []),
    ];
    // Pressed/ring state follows the group selection itself
    // (state.selectedGroup, written only by setSelectedGroup); Ungrouped
    // keeps the derived-stage semantics above. The head title still
    // derives from the selected bulb, as before.
    const zoneSelected = (zone) => (zone.entry ? state.selectedGroup === zone.name : stageName === "Ungrouped");
    const host = $("roomsStageTiles");
    if (host) {
      const sig = JSON.stringify([
        stageName,
        state.selectedGroup,
        state.selectedIp,
        zones.map((zone) => [
          zone.name,
          zone.ips,
          zone.entry ? [zone.entry.dim, zone.entry.mute, zone.entry.solo, groupUi(zone.name).on] : null,
          zone.ips.map((ip) => {
            const l = lightByIp(ip);
            const t = trackByIp(ip);
            return [l?.name, l?.state, l?.enabled, l?.online, l?.zone, t?.mute, t?.solo, t?.hold ? 1 : 0, colorOf(l)];
          }),
        ]),
      ]);
      const tileFor = (ip) => {
        const light = lightByIp(ip);
        if (!light) return "";
        const selected = ip === state.selectedIp;
        return `<article class="bulb-tile${selected ? " selected" : ""}"><button type="button" class="bulb-tile-main" data-bulb-tile="${esc(ip)}"${selected ? ' aria-current="true"' : ""} aria-label="Select ${esc(light.name || ip)} bulb"><span class="bulb-orb" data-c="${esc(colorOf(light))}"></span><b>${esc(light.name || ip)}</b><span class="bulb-tile-meta">${esc(bulbStateWord(light))} · ${esc(ip)} · ${esc(light.zone || "auto")}</span></button></article>`;
      };
      const zonesHtml = zones.length
        ? zones.map((zone) => {
            const selected = zoneSelected(zone);
            const word = wordFor(zone.ips, zone.entry);
            const tiles = zone.ips.map(tileFor).join("") || '<span class="empty">No bulbs in this group yet.</span>';
            return `<section class="plan-zone${selected ? " selected" : ""}"><header class="plan-zone-head" data-stage-group="${zone.entry ? esc(zone.name) : "__ungrouped__"}"><button type="button" class="plan-zone-pick" data-stage-group="${zone.entry ? esc(zone.name) : "__ungrouped__"}" aria-pressed="${selected}"${selected ? ' aria-current="true"' : ""} aria-label="Select ${esc(zone.name)} group"><span class="dot" data-c="${esc(zone.entry?.color || "#7d7a74")}"></span>${esc(zone.name)}</button><span class="plan-zone-word">${word}</span><span class="plan-zone-count">${zone.ips.length} bulbs${zone.entry ? ` · ${zone.entry.dim}% trim` : ""}</span></header><div class="plan-zone-tiles">${tiles}</div></section>`;
          }).join("")
        : `<div class="empty">${lights().length ? "No bulbs in this group yet." : "No bulbs yet. Use <b>Scan</b> in the browser to find them."}</div>`;
      const html = `<div class="plan-marker"><span>TV — screen</span></div><div class="plan-zones">${zonesHtml}</div><div class="plan-marker"><span>Sofa</span></div>`;
      if (mountHTML(host, html, sig)) paintColors(host);
    }
    const groupsHost = $("roomsStageGroups");
    if (groupsHost) {
      const key = JSON.stringify([
        zones.map((zone) => [
          zone.name,
          zone.ips.map((ip) => lightByIp(ip)?.name || ip),
          zone.entry ? [zone.entry.dim, zone.entry.mute, zone.entry.solo, groupUi(zone.name).on] : null,
          wordFor(zone.ips, zone.entry),
          zoneSelected(zone),
        ]),
      ]);
      const cards = zones
        .map((zone) => {
          const selected = zoneSelected(zone);
          const names = zone.ips.map((ip) => lightByIp(ip)?.name || ip).join(" · ");
          const word = wordFor(zone.ips, zone.entry);
          return `<button type="button" class="room-group-card${selected ? " on" : ""}" data-stage-group="${zone.entry ? esc(zone.name) : "__ungrouped__"}" data-c="${esc(zone.entry?.color || "#7d7a74")}" aria-pressed="${selected}" aria-label="${esc(zone.name)} group, ${word}, ${zone.ips.length} bulbs${zone.entry ? `, trim ${zone.entry.dim}%` : ""}"><span class="rgc-head"><span class="dot"></span><b>${esc(zone.name)}</b><span class="rgc-word">${word}</span></span><span class="rgc-members" title="${esc(names)}">${esc(names || "No bulbs")}</span><span class="rgc-trim">${zone.entry ? `<b>${zone.entry.dim}%</b> trim` : "No group trim"}</span></button>`;
        })
        .join("");
      if (mountHTML(groupsHost, cards || '<div class="empty">No groups yet. Use <b>+ New group</b> in the browser Groups tab.</div>', key)) paintColors(groupsHost);
    }
    renderBulbDetail(stageEntry);
  }

  function renderTrackPopover() {
    const root = $("trackPopover");
    if (!root) return;
    root.classList.toggle("hidden", !state.popoverIp);
    if (state.popoverIp) renderControl();
  }

  function renderGroupBus() {
    const list = groups();
    const group = groupByName(state.selectedGroup) || list[0] || null;
    if (group) setSelectedGroup(group.name);
    setText($("groupBusName"), group ? group.name : "no group");
    setAttr($("groupBusName"), "title", group ? group.name : "");
    const bus = group ? groupBus(group.name) : {};
    const gain = group ? Math.round(clamp(group.gain * 100, 0, 200)) : 100;
    if ($("groupBusGain") && document.activeElement !== $("groupBusGain")) $("groupBusGain").value = String(gain);
    setText($("groupBusGainOut"), String(gain));
    setAttr($("groupBusGain"), "aria-valuetext", `${gain}%`);
    setFill($("groupBusGain"), gain / 2);
    const hue = Math.round(Number(bus.hue) || 0);
    if ($("groupBusTint") && document.activeElement !== $("groupBusTint")) $("groupBusTint").value = String(hue);
    setText($("groupBusTintOut"), `${hue > 0 ? "+" : ""}${hue}°`);
    setAttr($("groupBusTint"), "aria-valuetext", `${hue > 0 ? "+" : ""}${hue}°`);
    setFill($("groupBusTint"), ((hue + 180) / 360) * 100);
    const mute = Boolean(bus.mute);
    const solo = Boolean(bus.solo);
    if ($("groupBusMute")) {
      $("groupBusMute").classList.toggle("on", mute);
      setAttr($("groupBusMute"), "aria-checked", String(mute));
      setText($("groupBusMuteWord"), mute ? "ON" : "OFF");
    }
    if ($("groupBusSolo")) {
      $("groupBusSolo").classList.toggle("on", solo);
      setAttr($("groupBusSolo"), "aria-checked", String(solo));
      setText($("groupBusSoloWord"), solo ? "ON" : "OFF");
    }
    const power = $("groupBusPower");
    if (power) {
      const on = group ? groupUi(group.name).on : false;
      power.classList.toggle("on", Boolean(on));
      setAttr(power, "aria-checked", String(Boolean(on)));
      setAttr(power, "aria-label", group ? `Group bus power ${on ? "on" : "off"} for ${group.name}` : "Group bus power off");
      setText($("groupBusPowerWord"), on ? "ON" : "OFF");
    }
    $("groupBusEdit").disabled = !group;
    const members = $("groupBusMembers");
    if (members) {
      const sig = JSON.stringify({ name: group?.name || "", ips: (group?.ips || []).map((ip) => {
        const light = lightByIp(ip);
        return light ? [light.ip, light.name || light.ip, colorOf(light), light.ip === state.selectedIp] : null;
      }) });
      const html = (group?.ips || []).map((ip) => {
        const light = lightByIp(ip);
        if (!light) return "";
        return `<button type="button" data-select-ip="${esc(light.ip)}" class="${light.ip === state.selectedIp ? "selected" : ""}">
          <i data-c="${colorOf(light)}"></i>${esc(light.name || light.ip)}<b>${trackByIp(light.ip)?.level ?? 100}</b>
        </button>`;
      }).join("") || '<span class="sub">Select a group in the browser.</span>';
      if (mountHTML(members, html, sig)) paintColors(members);
    }
    const meter = $("groupBusMeter");
    if (meter && group) {
      const levels = group.ips.map((ip) => trackByIp(ip)?.dimming ?? lightByIp(ip)?.dimming ?? 0).filter((value) => Number.isFinite(Number(value)));
      const live = levels.length ? Math.round(levels.reduce((sum, value) => sum + Number(value), 0) / levels.length) : 0;
      const meterWidth = `${clamp(live, 0, 100)}%`;
      if (meter.style.width !== meterWidth) meter.style.width = meterWidth;
    }
  }

  function renderShaper() {
    const light = selectedLight();
    const track = light ? trackByIp(light.ip) : null;
    setText($("shaperTrack"), light ? (light.name || light.ip) : "—");
    const held = Boolean(track?.hold);
    const mode = held ? "hold" : state.shaperMode;
    document.querySelectorAll("#shaperMode [data-shaper-mode]").forEach((button) => {
      const active = button.dataset.shaperMode === mode;
      button.classList.toggle("on", active);
      setAttr(button, "aria-pressed", String(active));
    });
    const hue = Math.round(Number(track?.hue) || 0);
    const sat = Number.isFinite(Number(track?.sat)) ? Number(track.sat) * 100 : 100;
    // Derived snapshot tracks expose `level` (percent), not mix-entry
    // `gain`; read the real persisted level so the readout follows the
    // write instead of falling back to 100 on every poll.
    const level = Number.isFinite(Number(track?.gain))
      ? Number(track.gain) * 100
      : Number.isFinite(Number(track?.level))
        ? Number(track.level)
        : 100;
    // While a slider is focused, its readout mirrors the just-written
    // value (the preview path); the poll must not overwrite it with the
    // pre-write snapshot. Same guard the slider values already use.
    const hueShown = document.activeElement === $("shaperHue") ? Math.round(Number($("shaperHue").value) || 0) : hue;
    const satShown = document.activeElement === $("shaperSat") ? clamp(Math.round(Number($("shaperSat").value) || 0), 0, 300) : clamp(Math.round(sat), 0, 300);
    const levelShown = document.activeElement === $("shaperLevel") ? clamp(Math.round(Number($("shaperLevel").value) || 0), 0, 200) : clamp(Math.round(level), 0, 200);
    if ($("shaperHue") && document.activeElement !== $("shaperHue")) $("shaperHue").value = String(hue);
    setText($("shaperHueOut"), `${hueShown > 0 ? "+" : ""}${hueShown}°`);
    setAttr($("shaperHue"), "aria-valuetext", `${hueShown > 0 ? "+" : ""}${hueShown}°`);
    setFill($("shaperHue"), ((hueShown + 180) / 360) * 100);
    if ($("shaperSat") && document.activeElement !== $("shaperSat")) $("shaperSat").value = String(Math.round(clamp(sat, 0, 300)));
    setText($("shaperSatOut"), `${(satShown / 100).toFixed(2)}×`);
    setAttr($("shaperSat"), "aria-valuetext", `${satShown}%`);
    setFill($("shaperSat"), satShown / 3);
    if ($("shaperLevel") && document.activeElement !== $("shaperLevel")) $("shaperLevel").value = String(clamp(Math.round(level), 0, 200));
    setText($("shaperLevelOut"), `${levelShown}%`);
    setAttr($("shaperLevel"), "aria-valuetext", `${levelShown}%`);
    setFill($("shaperLevel"), levelShown / 2);
    const hold = track?.hold || null;
    const swatch = $("shaperHoldSwatch");
    const label = $("shaperHoldLabel");
    if (hold?.off) {
      if (swatch) {
        if (!swatch.classList.contains("empty")) swatch.classList.add("empty");
        setColor(swatch, "#1b1b1c");
      }
      setText(label, "held off");
    } else if (hold?.rgb) {
      if (swatch) {
        if (swatch.classList.contains("empty")) swatch.classList.remove("empty");
        setColor(swatch, `rgb(${hold.rgb.join(",")})`);
      }
      setText(label, `held · ${hold.rgb.map((value) => Number(value).toString(16).padStart(2, "0")).join("")} · ${hold.dim ?? 100}%`);
    } else {
      if (swatch) {
        if (!swatch.classList.contains("empty")) swatch.classList.add("empty");
        setColor(swatch, "#4a4a4d");
      }
      setText(label, light ? "live — follows the source" : "no track selected");
    }
    if ($("shaperCapture").disabled !== !light) $("shaperCapture").disabled = !light;
    if ($("shaperRelease").disabled !== !held) $("shaperRelease").disabled = !held;
    const palette = $("shaperPalette");
    if (palette) {
      const colors = savedColors();
      const html = colors.map((item) => {
        const active = hold?.rgb && JSON.stringify(hexToRgb(item.hex)) === JSON.stringify(hold.rgb);
        return `<button type="button" data-shaper-color="${esc(item.hex)}" data-c="${hex(item.hex, "#888")}" class="${active ? "on" : ""}" title="${esc(item.hex)} — click to hold${item.brightness && item.brightness !== 100 ? ` at ${item.brightness}%` : ""}, Alt-click to remove"></button>`;
      }).join("") || '<span class="sub">No saved colours.</span>';
      if (mountHTML(palette, html, JSON.stringify(colors.map((item) => item.hex)))) paintColors(palette);
    }
    if ($("addColorBtn").disabled) $("addColorBtn").disabled = false;
  }

  function setSwitch(node, on) {
    node.classList.toggle("on", Boolean(on));
    setAttr(node, "aria-checked", String(Boolean(on)));
  }

  // S4: --fill for the fat sliders (guarded, like setAttr).
  function setFill(node, pct) {
    if (!node) return;
    const value = `${clamp(Math.round(pct), 0, 100)}%`;
    if (node.style.getPropertyValue?.("--fill") !== value) node.style.setProperty("--fill", value);
  }

  // ---------------------------------------------------------------- mixer

  // T5: Mixer faders are native horizontal ranges. The data contract
  // (min/max/step/value/reset + data-fader-*) is the one commitVf has
  // always read, so setters and the 260ms commit debounce are unchanged;
  // only the paint/drag machinery of the vertical vf is gone.
  function rangeMarkup(options) {
    const { min, max, step, value, reset, label } = options;
    const attrs = [];
    if (options.ip) attrs.push(`data-fader-ip="${esc(options.ip)}"`);
    if (options.group) attrs.push(`data-fader-group="${esc(options.group)}"`);
    if (options.groupDim) attrs.push(`data-group-dim="${esc(options.groupDim)}"`);
    if (options.master) attrs.push(`data-fader-master="1"`);
    return `<input type="range" class="slider mixer-range" min="${min}" max="${max}" step="${step}" value="${value}" data-min="${min}" data-max="${max}" data-step="${step}" data-value="${value}" data-reset="${reset}" ${attrs.join(" ")} aria-label="${esc(label)}" aria-valuetext="${value}%">`;
  }

  function rangePaint(el) {
    const min = Number(el.dataset.min);
    const max = Number(el.dataset.max);
    const value = Number(el.dataset.value);
    const pos = max === min ? 0 : clamp(((value - min) / (max - min)) * 100, 0, 100);
    const fill = `${pos}%`;
    if (el.style.getPropertyValue("--fill") !== fill) el.style.setProperty("--fill", fill);
    setAttr(el, "aria-valuetext", `${value}%`);
  }

  function vfSet(el, next, emit = true) {
    const min = Number(el.dataset.min);
    const max = Number(el.dataset.max);
    const step = Number(el.dataset.step) || 1;
    let value = min + Math.round((Number(next) - min) / step) * step;
    value = clamp(Number(value.toFixed(6)), min, max);
    // Quantized value unchanged: no writes, no input event.
    if (Number(el.dataset.value) === value) return value;
    el.dataset.value = String(value);
    if (el.value !== String(value)) el.value = String(value);
    rangePaint(el);
    if (emit) el.dispatchEvent(new Event("input", { bubbles: true }));
    return value;
  }

  function channelStrip(light) {
    const group = groupOfIp(light.ip);
    const track = trackByIp(light.ip) || {};
    const gain = clamp(Math.round(Number.isFinite(Number(track.gain)) ? Number(track.gain) * 100 : Number.isFinite(Number(track.level)) ? Number(track.level) : 100), 0, 200);
    const channel = document.createElement("div");
    channel.className = "channel child" + (light.ip === state.selectedIp ? " selected" : "") + (light.enabled ? "" : " off");
    channel.dataset.ip = light.ip;
    const zoneTitle = `${group ? `${group.name} · ` : ""}${light.zone || "auto"} · ${light.ip}`;
    channel.innerHTML = `
      <div class="bulb-row">
        <span class="ch-dot" data-c="${colorOf(light)}"></span>
        <span class="bulb-id">
          <button type="button" class="ch-name" data-select-ip="${esc(light.ip)}" title="${esc(light.name || light.ip)}"${light.ip === state.selectedIp ? ' aria-current="true"' : ""}>${esc(light.name || light.ip)}</button>
          <span class="ch-zone"><span class="ch-zone-a" title="${esc(zoneTitle)}">${esc(group ? group.name : light.zone || "auto")}</span><span class="ch-zone-b" title="${esc(zoneTitle)}">${esc(light.ip)} · ${esc(light.zone || "auto")}</span></span>
        </span>
        <span class="meter bulb-meter"><i data-meter-ip="${esc(light.ip)}"></i></span>
        ${rangeMarkup({ min: 0, max: 200, step: 1, value: gain, reset: 100, label: `${light.name || light.ip} track gain`, ip: light.ip })}
        <output class="ch-val" data-gain-val="${esc(light.ip)}">${gain}</output>
        <span class="ch-btns">
          <button class="power ${light.state ? "on" : ""}" data-power-ip="${esc(light.ip)}" aria-label="Power ${esc(light.name || light.ip)}" aria-pressed="${Boolean(light.state)}"><i></i></button>
          <button class="${track.solo ? "on" : ""}" data-bulb-solo="${esc(light.ip)}" aria-pressed="${Boolean(track.solo)}" title="Solo ${esc(light.name || light.ip)}" aria-label="Solo ${esc(light.name || light.ip)}">S</button>
          <button class="${track.mute ? "on" : ""}" data-bulb-mute="${esc(light.ip)}" aria-pressed="${Boolean(track.mute)}" title="Mute ${esc(light.name || light.ip)}" aria-label="Mute ${esc(light.name || light.ip)}">M</button>
          <button class="swatch" data-bulb-color="${esc(light.ip)}" data-c="${colorOf(light)}" title="Colour ${esc(light.name || light.ip)}" aria-label="Colour ${esc(light.name || light.ip)}"></button>
        </span>
      </div>`;
    return channel;
  }

  // S5 shelves: the group strip becomes the shelf header (fold, name,
  // state word, bus trim vf, power, Solo/Mute, edit swatch — same attrs
  // and setters as before); bulb strips flow inside the shelf body.
  function groupStrip(group, word) {
    const ui = group.ui;
    const strip = document.createElement("section");
    strip.className = "mixer-shelf" + (ui.collapsed ? " collapsed" : "") + (groupAudible(group.name) ? "" : " off");
    strip.dataset.group = group.name;
    strip.style.setProperty("--c", group.color);
    const countText = `${group.ips.length} ${group.ips.length === 1 ? "bulb" : "bulbs"}`;
    strip.innerHTML = `
      <header class="mixer-shelf-head">
        <button class="collapse" data-group-fold="${esc(group.name)}" aria-expanded="${!ui.collapsed}" title="${ui.collapsed ? "Expand" : "Collapse"} ${esc(group.name)}" aria-label="${ui.collapsed ? "Expand" : "Collapse"} ${esc(group.name)}">${ui.collapsed ? "▸" : "▾"}</button>
        <span class="group-dot"></span>
        <button type="button" class="ch-name" data-group-select="${esc(group.name)}" title="${esc(group.name)}"${state.selectedGroup === group.name ? ' aria-current="true"' : ""}>${esc(group.name)}</button>
        <span class="shelf-word">${esc(word)}</span>
        <span class="shelf-count">${esc(countText)}</span>
        <div class="shelf-trim">
          <span class="shelf-trim-lab">Trim</span>
          <div class="meter shelf-meter"><i data-group-meter="${esc(group.name)}"></i></div>
          ${rangeMarkup({ min: 0, max: 100, step: 1, value: group.dim, reset: 100, label: `${group.name} group trim`, group: group.name, groupDim: group.name })}
          <output class="ch-val" data-group-val="${esc(group.name)}">${group.dim}</output>
        </div>
        <div class="shelf-btns">
          <button class="power ${ui.on ? "on" : ""}" data-group-power="${esc(group.name)}" aria-label="Power ${esc(group.name)}" aria-pressed="${ui.on}"><i></i></button>
          <button class="${group.solo ? "on" : ""}" data-group-solo="${esc(group.name)}" aria-pressed="${Boolean(group.solo)}" aria-label="Solo ${esc(group.name)}">S</button>
          <button class="${group.mute ? "on" : ""}" data-group-mute="${esc(group.name)}" aria-pressed="${Boolean(group.mute)}" aria-label="Mute ${esc(group.name)}">M</button>
          <button class="swatch" data-group-edit="${esc(group.name)}" data-c="${group.color}" title="Edit ${esc(group.name)}" aria-label="Edit ${esc(group.name)}"></button>
        </div>
      </header>
      <div class="mixer-shelf-strips"></div>`;
    return strip;
  }

  function ungroupedShelf(rest, word) {
    const strip = document.createElement("section");
    strip.className = "mixer-shelf ungrouped";
    strip.style.setProperty("--c", "#7d7a74");
    strip.innerHTML = `
      <header class="mixer-shelf-head">
        <span class="group-dot"></span>
        <span class="ch-name static">Ungrouped</span>
        <span class="shelf-word">${esc(word)}</span>
        <span class="shelf-count">${rest.length} ${rest.length === 1 ? "bulb" : "bulbs"}</span>
        <span class="shelf-trim-lab">No group trim</span>
      </header>
      <div class="mixer-shelf-strips"></div>`;
    return strip;
  }

  // Range sync: dataset mirrors the shown value (commitVf and the spine
  // preview read it). While the range itself holds focus (drag/keyboard
  // in flight) a poll writes nothing — neither dataset nor value — so
  // the commit always reads what the user left under the thumb. The
  // RESET repaint passes force to override the guard for one write.
  function syncFader(el, value, force = false) {
    if (!el) return;
    if (!force && document.activeElement === el) return;
    const text = String(value);
    if (el.dataset.value !== text) el.dataset.value = text;
    if (el.value !== text) el.value = text;
    rangePaint(el);
  }

  function syncChannelValues(root) {
    root.querySelectorAll(".channel.child[data-ip]").forEach((channel) => {
      const light = lightByIp(channel.dataset.ip);
      if (!light) return;
      const track = trackByIp(light.ip) || {};
      const gain = clamp(Math.round(Number.isFinite(Number(track.gain)) ? Number(track.gain) * 100 : Number.isFinite(Number(track.level)) ? Number(track.level) : 100), 0, 200);
      channel.classList.toggle("selected", light.ip === state.selectedIp);
      channel.classList.toggle("off", !light.enabled);
      setColor(channel.querySelector(".ch-dot"), colorOf(light));
      const power = channel.querySelector("[data-power-ip]");
      if (power) {
        power.classList.toggle("on", Boolean(light.state));
        setAttr(power, "aria-pressed", String(Boolean(light.state)));
      }
      syncFader(channel.querySelector(".mixer-range"), gain);
      const nameBtn = channel.querySelector("[data-select-ip]");
      if (nameBtn) setAttr(nameBtn, "aria-current", String(light.ip === state.selectedIp));
      const val = channel.querySelector("[data-gain-val]");
      if (val && val.textContent !== String(gain)) val.textContent = String(gain);
      const solo = channel.querySelector("[data-bulb-solo]");
      if (solo) {
        const on = Boolean(track.solo);
        solo.classList.toggle("on", on);
        setAttr(solo, "aria-pressed", String(on));
      }
      const mute = channel.querySelector("[data-bulb-mute]");
      if (mute) {
        const on = Boolean(track.mute);
        mute.classList.toggle("on", on);
        setAttr(mute, "aria-pressed", String(on));
      }
      const swatch = channel.querySelector("[data-bulb-color]");
      if (swatch) {
        setColor(swatch, colorOf(light));
        if (swatch.title !== colorOf(light)) swatch.title = colorOf(light);
      }
    });
    root.querySelectorAll(".mixer-shelf[data-group]").forEach((strip) => {
      const group = groupByName(strip.dataset.group);
      if (!group) return;
      const ui = groupUi(group.name);
      strip.classList.toggle("collapsed", Boolean(ui.collapsed));
      strip.classList.toggle("off", !groupAudible(group.name));
      if (strip.style.getPropertyValue("--c") !== group.color) strip.style.setProperty("--c", group.color);
      const fold = strip.querySelector("[data-group-fold]");
      if (fold) {
        setText(fold, ui.collapsed ? "▸" : "▾");
        if (fold.getAttribute("aria-expanded") !== String(!ui.collapsed)) setAttr(fold, "aria-expanded", String(!ui.collapsed));
        const title = `${ui.collapsed ? "Expand" : "Collapse"} ${group.name}`;
        if (fold.title !== title) fold.title = title;
      }
      const power = strip.querySelector("[data-group-power]");
      if (power) {
        power.classList.toggle("on", Boolean(ui.on));
        setAttr(power, "aria-pressed", String(Boolean(ui.on)));
      }
      syncFader(strip.querySelector(".mixer-range"), group.dim);
      const groupNameBtn = strip.querySelector("[data-group-select]");
      if (groupNameBtn) setAttr(groupNameBtn, "aria-current", String(state.selectedGroup === group.name));
      const val = strip.querySelector("[data-group-val]");
      if (val && val.textContent !== String(group.dim)) val.textContent = String(group.dim);
      const solo = strip.querySelector("[data-group-solo]");
      if (solo) {
        solo.classList.toggle("on", Boolean(group.solo));
        setAttr(solo, "aria-pressed", String(Boolean(group.solo)));
      }
      const mute = strip.querySelector("[data-group-mute]");
      if (mute) {
        mute.classList.toggle("on", Boolean(group.mute));
        setAttr(mute, "aria-pressed", String(Boolean(group.mute)));
      }
      const swatch = strip.querySelector("[data-group-edit]");
      if (swatch) {
        setColor(swatch, group.color);
        const title = `Edit ${group.name}`;
        if (swatch.title !== title) swatch.title = title;
      }
    });
  }

  function renderChannels() {
    const root = $("channelList");
    const list = uiGroups();
    // S5 shelves: state word per group from the same bulb states the
    // Rooms plan uses (mute wins, then inaudible, then on/mixed/off).
    const wordFor = (ips, entry) => {
      if (entry?.mute) return "Muted";
      if (!ips.length) return "Off";
      if (entry && !groupAudible(entry.name)) return "Off";
      const onCount = ips.filter((ip) => {
        const l = lightByIp(ip);
        const t = trackByIp(ip);
        return Boolean(l?.online && l.enabled !== false && l.state && !t?.mute);
      }).length;
      return onCount === 0 ? "Off" : onCount === ips.length ? "On" : "Mixed";
    };
    const rest = ungrouped();
    const entries = [];
    for (const group of list) {
      entries.push(["group", group.name, group.color, group.ui.collapsed, group.ips, wordFor(group.ips, group)]);
      if (group.ui.collapsed) continue;
      for (const ip of group.ips) {
        const light = lightByIp(ip);
        if (light) entries.push(["light", light.ip, light.name || light.ip, light.zone || "auto"]);
      }
    }
    if (rest.length) entries.push(["ungrouped", rest.map((l) => l.ip), wordFor(rest.map((l) => l.ip), null)]);
    for (const light of rest) entries.push(["light", light.ip, light.name || light.ip, light.zone || "auto"]);
    const key = JSON.stringify(entries);
    if (!entries.length) {
      if (RENDER_KEYS.get(root) !== "empty") {
        const empty = document.createElement("div");
        empty.className = "empty";
        empty.style.cssText = "margin:8px;align-self:center";
        empty.innerHTML = "No bulbs or groups yet. <b>Scan network</b> first.";
        root.replaceChildren(empty);
        RENDER_KEYS.set(root, "empty");
      }
    } else if (!sameRender(root, key) && !mixerRangeDrag) {
      const nodes = [];
      for (const group of list) {
        const shelf = groupStrip(group, wordFor(group.ips, group));
        nodes.push(shelf);
        if (group.ui.collapsed) continue;
        const row = shelf.querySelector(".mixer-shelf-strips");
        for (const ip of group.ips) {
          const light = lightByIp(ip);
          if (light) row.append(channelStrip(light));
        }
      }
      if (rest.length) {
        const shelf = ungroupedShelf(rest, wordFor(rest.map((l) => l.ip), null));
        nodes.push(shelf);
        const row = shelf.querySelector(".mixer-shelf-strips");
        for (const light of rest) row.append(channelStrip(light));
      }
      mountNodes(root, nodes, key);
      root.querySelectorAll(".mixer-range").forEach((el) => rangePaint(el));
      paintColors(root);
    }
    syncChannelValues(root);
    const master = $("masterFader");
    const masterMix = mix().master || {};
    const gain = clamp(Math.round(Number(masterMix.gain ?? 1) * 100), 0, 200);
    const muted = Boolean(masterMix.mute);
    syncFader(master, gain);
    const out = $("masterVal");
    if (out.textContent !== String(gain)) out.textContent = String(gain);
    // The spine preview mirrors the range just synced (or the live
    // input value while the master itself is moving), so it lands in
    // this same pass instead of one render behind.
    setText($("spinePreviewMixer"), `Master ${master?.dataset.value ?? 100}%`);
    const power = $("masterPower");
    if (power) {
      power.classList.toggle("on", !muted);
      setAttr(power, "aria-pressed", String(!muted));
    }
    // Display-only head summary: setText writes only when the words change.
    const heldCount = tracks().filter((track) => track.hold).length;
    const clip = clipName();
    setText(
      $("mixerStatus"),
      `Master ${gain}%${muted ? " · Muted" : ""}${clip ? ` · ${clip} · ${heldCount} held` : heldCount ? ` · ${heldCount} held` : ""}`,
    );
    // Window sentence from the same real state: the shown master value
    // (dataset mirrors in-session writes; the snapshot exposes none).
    setText($("mixerSentence"), mixerSentenceText(master?.dataset.value ?? gain));
  }

  // Shared by renderChannels and the master commit path: the snapshot
  // never exposes master, so a written value must carry every display
  // of it (range, val, spine preview, sentence) in its own cycle.
  function mixerSentenceText(masterPct) {
    const muted = Boolean(mix().master?.mute);
    const clip = clipName();
    const heldCount = tracks().filter((track) => track.hold).length;
    const running = Boolean(state.snapshot?.session?.running);
    return muted
      ? `Master muted at ${masterPct}%.`
      : clip
        ? running
          ? `${clip} is playing · master ${masterPct}%.`
          : `${clip} loaded — sync stopped · master ${masterPct}%.`
        : heldCount
          ? `${heldCount} held · master ${masterPct}%.`
          : `Master ${masterPct}% — nothing held.`;
  }

  // -------------------------------------------------------------- actions

  async function updateMix(patch, message, button) {
    return action("/api/mix", patch, message, button, refresh);
  }

  function canSend(ip) {
    const group = groupOfIp(ip);
    if (group && !groupAudible(group.name)) return false;
    const track = trackByIp(ip);
    if (track?.mute) return false;
    const soloed = tracks().some((item) => item.solo);
    if (soloed && !track?.solo) return false;
    return true;
  }

  async function sendControl(target, payload, message) {
    if (target.startsWith("group:")) {
      const group = groupByName(target.slice(6));
      if (group && !groupAudible(group.name)) return null;
    } else if (target !== "all") {
      if (!canSend(target)) return null;
    }
    const data = await action("/api/control", { target, ...payload }, message);
    return data;
  }

  async function setDirectDim(ip, base) {
    const light = lightByIp(ip);
    if (!light) return;
    const effective = effectiveDim(light, base);
    if ($("bulbDimOut")) $("bulbDimOut").value = String(base);
    await sendControl(ip, { brightness: effective });
  }

  async function setTrackGain(ip, value) {
    const track = trackByIp(ip);
    if (!track) return;
    const gain = clamp(Math.round(Number(value) || 0), 0, 200);
    await updateMix(
      { tracks: { [ip]: { gain: gain / 100 } } },
      `${track.name || ip} gain ${gain}`,
    );
  }

  async function setGroupDim(name, value) {
    const group = groupByName(name);
    if (!group) return;
    const dim = clamp(Math.round(Number(value) || 0), 0, 100);
    document.querySelectorAll(`[data-group-val="${CSS.escape(name)}"]`).forEach((node) => { node.textContent = String(dim); });
    document.querySelectorAll(`[data-group-dim="${CSS.escape(name)}"]`).forEach((node) => {
      if (node !== document.activeElement) node.value = String(dim);
      if (node.type === "range") {
        node.setAttribute("aria-valuetext", `${dim}%`);
        const fill = `${dim}%`;
        if (node.style.getPropertyValue("--fill") !== fill) node.style.setProperty("--fill", fill);
      }
    });
    // The Mix Bus is the only persistent and runtime route. With Sync stopped
    // the value is still stored and will apply when Sync resumes.
    await updateMix(
      { groups: { [name]: { gain: dim / 100 } } },
      `${name} trim ${dim}`,
    );
  }

  async function setGroupPower(name, on) {
    const group = groupByName(name);
    if (!group) return;
    const ui = groupUi(name);
    ui.on = Boolean(on);
    saveJson(GROUP_UI_KEY, state.groupUi);
    await action("/api/control", { target: `group:${name}`, power: Boolean(on) }, `${name} ${on ? "on" : "off"}`);
    renderGroupList();
    renderBrowserLights();
    renderChannels();
  }

  async function toggleBulbPower(ip) {
    const light = lightByIp(ip);
    if (!light) return;
    const on = !light.state;
    await sendControl(ip, { power: on }, `${light.name || ip} ${on ? "on" : "off"}`);
  }

  async function toggleMasterPower() {
    const muted = Boolean(mix().master?.mute);
    await updateMix(
      { master: { mute: !muted } },
      `Master ${muted ? "on" : "off"}`,
      $("masterPower"),
    );
  }

  // T5: native ranges own drag/keyboard themselves; the only custom
  // gesture left is dblclick-to-reset (same data-reset, same debounce).
  document.addEventListener("dblclick", (event) => {
    const range = event.target.closest?.(".mixer-range");
    if (!range || range.disabled) return;
    const reset = Number(range.dataset.reset);
    if (!Number.isFinite(reset)) return;
    vfSet(range, reset);
    window.clearTimeout(range.keyTimer);
    range.keyTimer = window.setTimeout(() => commitVf(range), 260);
  });

  // Active native-range drag (pointer down, no up yet): while set,
  // renderChannels skips structural remounts so a poll can never replace
  // the node under the pointer mid-drag (the vfDrag guard's equivalent).
  let mixerRangeDrag = null;

  function commitVf(vf) {
    const value = Number(vf.dataset.value);
    if (vf.dataset.faderIp) {
      setTrackGain(vf.dataset.faderIp, value);
      return;
    }
    if (vf.dataset.faderGroup) {
      setGroupDim(vf.dataset.faderGroup, value);
      return;
    }
    if (vf.dataset.faderMaster) {
      // The write itself carries every master display in the same
      // cycle; the snapshot does not expose master, so no render pass
      // would (spine preview pattern from the T1 micro-correction).
      setText($("spinePreviewMixer"), `Master ${value}%`);
      setText($("masterVal"), String(value));
      setText($("mixerSentence"), mixerSentenceText(value));
      updateMix(
        { master: { gain: clamp(value, 0, 200) / 100 } },
        `Master gain ${value}`,
      );
    }
  }

  const FOCUSABLE = 'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
  let dialogReturnFocus = null;
  let popoverReturnFocus = null;

  function activeDialog() {
    return ["groupEditor", "sceneEditor", "setupEditor", "logEditor"]
      .map((id) => $(id))
      .find((node) => node && !node.classList.contains("hidden")) || null;
  }

  // While a modal is open, application siblings outside .app (the track
  // popover and the activity drawer) are inert too, restored on close.
  function setDialogInert() {
    const stillOpen = Boolean(activeDialog());
    const app = document.querySelector(".app");
    if (app) app.inert = stillOpen;
    const popover = $("trackPopover");
    if (popover) popover.inert = stillOpen;
    const drawer = $("activityDrawer");
    if (drawer) drawer.inert = stillOpen;
  }

  function showDialog(id) {
    const dialog = $(id);
    if (!dialog) return;
    dialogReturnFocus = document.activeElement;
    dialog.querySelectorAll("[aria-invalid]").forEach((field) => {
      field.removeAttribute("aria-invalid");
      field.removeAttribute("aria-describedby");
    });
    const span = $(`${id}Error`);
    if (span) {
      span.hidden = true;
      span.textContent = "";
    }
    dialog.classList.remove("hidden");
    setDialogInert();
  }

  function hideDialog(id) {
    const dialog = $(id);
    if (!dialog || dialog.classList.contains("hidden")) return;
    dialog.classList.add("hidden");
    setDialogInert();
    if (activeDialog()) return;
    const back = dialogReturnFocus;
    dialogReturnFocus = null;
    if (back && back !== document.body && document.contains(back)) {
      back.focus();
      return;
    }
    document.querySelector('.shell-tabs button[aria-selected="true"]')?.focus();
  }

  function setDialogError(dialogId, field, message) {
    const span = $(`${dialogId}Error`);
    if (!span) return;
    setText(span, message);
    span.hidden = !message;
    if (!field) return;
    if (message) {
      field.setAttribute("aria-invalid", "true");
      field.setAttribute("aria-describedby", span.id);
      field.focus();
    } else {
      field.removeAttribute("aria-invalid");
      field.removeAttribute("aria-describedby");
    }
  }

  function trapDialogFocus(event, dialog) {
    const items = [...dialog.querySelectorAll(FOCUSABLE)].filter((node) => node.offsetParent !== null);
    if (!items.length) {
      event.preventDefault();
      return;
    }
    const first = items[0];
    const last = items[items.length - 1];
    const current = document.activeElement;
    if (event.shiftKey && (current === first || !dialog.contains(current))) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && (current === last || !dialog.contains(current))) {
      event.preventDefault();
      first.focus();
    }
  }

  function groupEdit(name, preselect = []) {
    const existing = name ? groupByName(name) : null;
    const all = lights();
    const taken = new Map();
    for (const group of groups()) for (const ip of group.ips) taken.set(ip, group.name);
    state.dialogs.group = {
      previous: existing ? existing.name : null,
      color: existing ? existing.color : GROUP_COLORS[groups().length % GROUP_COLORS.length],
      ips: new Set(existing ? existing.ips : preselect),
    };
    $("groupEditorTitle").textContent = existing ? `Edit ${existing.name}` : "New group";
    $("groupName").value = existing ? existing.name : "";
    $("groupColors").innerHTML = GROUP_COLORS.map((color) => `<button type="button" data-group-color="${color}" class="${color === state.dialogs.group.color ? "on" : ""}" data-c="${color}" aria-label="Colour ${color}"></button>`).join("");
    $("groupMembers").innerHTML = all.map((light) => {
      const owner = taken.get(light.ip);
      const moving = owner && owner !== (existing ? existing.name : null);
      return `<label><input type="checkbox" value="${esc(light.ip)}"${state.dialogs.group.ips.has(light.ip) ? " checked" : ""}> ${esc(light.name || light.ip)} <span class="sub">${esc(light.ip)}${moving ? ` · moves from ${esc(owner)}` : owner ? ` · ${esc(owner)}` : ""}</span></label>`;
    }).join("") || '<span class="sub">Scan the network to find bulbs first.</span>';
    $("groupDelete").classList.toggle("hidden", !existing);
    paintColors($("groupEditor"));
    showDialog("groupEditor");
    $("groupName").focus();
  }

  function closeGroupEditor() {
    if ($("groupEditor").classList.contains("hidden")) return;
    state.dialogs.group = null;
    hideDialog("groupEditor");
  }

  async function saveGroupEditor() {
    const dialog = state.dialogs.group;
    if (!dialog) return;
    const name = $("groupName").value.trim();
    if (!name) {
      setDialogError("groupEditor", $("groupName"), "Give the group a name.");
      toast("Give the group a name.", true);
      return;
    }
    const ips = [...document.querySelectorAll("#groupMembers input:checked")].map((input) => input.value);
    if (!ips.length) {
      setDialogError("groupEditor", document.querySelector("#groupMembers input"), "Pick at least one bulb.");
      toast("Pick at least one bulb.", true);
      return;
    }
    // Suspend a pending Dynamics/EQ save for the old name while the
    // rename is in flight; on success it follows the group to its new
    // name, on failure it is restored against the name that exists.
    const suspended =
      dialog.previous && dialog.previous !== name
        ? suspendPendingCompGroup(dialog.previous)
        : null;
    const suspendedEq =
      dialog.previous && dialog.previous !== name ? suspendPendingEqGroup(dialog.previous) : null;
    const data = await action("/api/group", {
      name,
      previous: dialog.previous || "",
      ips,
      color: dialog.color,
    }, null, $("groupSave"));
    if (!data) {
      restoreSuspendedCompSave(await reconciledSuspendedSave(suspended, name));
      await restoreSuspendedEqAfterRenameFailure(suspendedEq, name);
      return;
    }
    if (suspended) {
      suspended.group = name;
      restoreSuspendedCompSave(suspended);
    }
    if (suspendedEq) {
      suspendedEq.group = name;
      restoreSuspendedEqSave(suspendedEq);
    }
    if (dialog.previous && dialog.previous !== name) {
      retargetGroupEqEdits(dialog.previous, name);
      delete state.groupUi[dialog.previous];
      saveJson(GROUP_UI_KEY, state.groupUi);
    }
    closeGroupEditor();
    toast(dialog.previous ? `Group “${name}” saved` : `Group “${name}” created`);
    renderAll();
  }

  async function deleteGroup(name) {
    if (!window.confirm(`Delete the group “${name}”? The bulbs stay paired.`)) return;
    // Suspend the group's pending Dynamics/EQ saves while the delete
    // is in flight: dropped on success, restored untouched on failure.
    // Other targets' pending saves are never affected.
    const suspended = suspendPendingCompGroup(name);
    const suspendedEq = suspendPendingEqGroup(name);
    const data = await action("/api/group", { name, delete: true }, `Deleted group “${name}”`);
    if (!data) {
      restoreSuspendedCompSave(await reconciledSuspendedSave(suspended));
      await restoreSuspendedEqAfterDeleteFailure(suspendedEq);
      return;
    }
    discardSuspendedEqSave(suspendedEq);
    discardGroupEqEdits(name);
    delete state.groupUi[name];
    saveJson(GROUP_UI_KEY, state.groupUi);
    closeGroupEditor();
    renderAll();
  }

  async function assignGroup(ip, name) {
    const light = lightByIp(ip);
    if (!light) return;
    const label = name ? `Moved ${light.name || ip} to ${name}` : `Removed ${light.name || ip} from its group`;
    const data = await action("/api/group/assign", { ip, group: name }, label);
    if (data) renderAll();
  }

  function sceneEditor() {
    $("sceneName").value = "";
    showDialog("sceneEditor");
    $("sceneName").focus();
  }

  async function saveScene() {
    const name = $("sceneName").value.trim();
    if (!name) {
      setDialogError("sceneEditor", $("sceneName"), "Give the scene a name.");
      toast("Give the scene a name.", true);
      return;
    }
    const data = await action("/api/scene/save", { name }, `Scene “${name}” captured`, $("sceneSave"));
    if (!data) return;
    hideDialog("sceneEditor");
    renderAll();
  }

  async function deleteScene(name) {
    if (!window.confirm(`Delete the scene “${name}”?`)) return;
    const data = await action("/api/scene/delete", { name }, `Deleted scene “${name}”`);
    if (!data) return;
    renderAll();
  }

  function setupEditor() {
    const cfg = config();
    const reaction = (state.snapshot?.reactions || []).find((item) => item.id === cfg.react);
    fillSelect($("setupLayout"), (state.snapshot?.layouts || ["auto"]).map((layout) => [layout, layout]), cfg.layout || "auto");
    const profiles = reaction?.profiles || [];
    fillSelect($("setupProfile"), profiles.map((profile) => [profile.id, profile.label]), cfg.react_profile || "balanced");
    $("setupProfile").disabled = profiles.length === 0;
    $("setupTargetField").classList.toggle("hidden", cfg.react !== "equalize");
    const target = Math.round((Number(cfg.react_target) || 0.45) * 100);
    $("setupTarget").value = String(target);
    setText($("setupTargetOut"), String(target));
    const fps = clamp(Number(cfg.sampling_fps) || 15, 1, 30);
    $("setupFps").value = String(fps);
    setText($("setupFpsOut"), String(fps));
    $("setupGrid").value = String(clamp(Number(cfg.sampling_grid) || 80, 24, 240));
    $("setupBlock").value = String(clamp(Number(cfg.sampling_block) || 1, 1, 4));
    $("setupCapture").value = cfg.sampling_capture || "auto";
    $("setupLux").value = String(clamp(Math.round(Number(cfg.lux_target) || 50), 1, 5000));
    showDialog("setupEditor");
    $("setupLayout").focus();
  }

  async function saveSetup() {
    const cfg = config();
    const reaction = (state.snapshot?.reactions || []).find((item) => item.id === cfg.react);
    const profile = reaction?.profiles?.length ? $("setupProfile").value : cfg.react_profile || "balanced";
    const data = await action("/api/config", {
      layout: $("setupLayout").value,
      react_profile: profile,
      react_target: clamp(Number($("setupTarget").value) / 100, 0.05, 0.95),
      lux_target: clamp(Math.round(Number($("setupLux").value) || 50), 1, 5000),
      sampling_fps: clamp(Math.round(Number($("setupFps").value) || 15), 1, 30),
      sampling_grid: clamp(Math.round(Number($("setupGrid").value) || 80), 24, 240),
      sampling_block: clamp(Math.round(Number($("setupBlock").value) || 1), 1, 4),
      sampling_capture: $("setupCapture").value || "auto",
    }, "Source setup saved", $("setupSave"));
    if (!data) return;
    hideDialog("setupEditor");
    renderAll();
  }

  function logEditor() {
    renderLog(true);
    showDialog("logEditor");
    $("logClose").focus();
  }

  // -------------------------------------------------------------------- EQ

  function eqBands() {
    return state.eq.bands;
  }

  function currentBand() {
    return eqBands()[state.eq.selected] || eqBands()[0] || null;
  }

  // Stage 6.2c.1/.2: EQ scope + the centralized selection setter (R7).
  // The working copy derives its effective values immediately (6.2c.2):
  // shared geometry from the normalized snapshot plan, gains/scale from
  // the selected group's sparse override when present. Since 6.2c.4,
  // GROUP scope edits per-band gains and the group scale only;
  // eqLocked() guards every global-only control (power, geometry,
  // topology, detection, adaptive Q, solo, A/B) at its entry point.
  function eqLocked() {
    return state.eqScope === "group";
  }

  function cancelEqGesture() {
    state.eq.dragging = null;
    state.eq.knobDrag = null;
    state.eq.rowDrag = null;
    document.querySelector(".eq-num-input")?.remove();
  }

  function setSelectedGroup(name) {
    const valid = name && groupByName(name) ? name : null;
    const changed = valid !== state.selectedGroup;
    state.selectedGroup = valid;
    if (changed) {
      cancelEqGesture();
      if (!valid && state.eqScope === "group") state.eqScope = "global";
      // A captured pending EQ save (either scope) flushes with its
      // captured payload before derivation overwrites the working copy
      // with the newly selected group's effective values.
      flushEqPending();
      syncEqFromSnapshot(true);
    }
    syncEqScopeUi();
  }

  function flushEqPending() {
    // Only a captured, not-yet-fired save can flush. Once it has fired
    // (pendingSave consumed), a selection/scope change during the
    // in-flight request must never re-enter persistEq: the working
    // copy by then holds group-derived values, not the global plan.
    if (!state.eq.pendingSave) return;
    window.clearTimeout(state.eq.scheduled);
    fireEqSave();
  }

  // Session record of explicit GROUP gain edits, per group
  // (noteGroupEqGainEdit): cleared for the keys a successful group
  // save carried, kept when the write fails, moved on rename and
  // discarded on delete/vanish — a stale record must never resurrect
  // keys into a later scale-only save.
  function discardGroupEqEdits(name) {
    if (state.eq.groupEdits) delete state.eq.groupEdits[name];
  }

  function retargetGroupEqEdits(oldName, newName) {
    const edits = state.eq.groupEdits;
    if (!edits || !edits[oldName] || oldName === newName) return;
    edits[newName] = { ...(edits[newName] || {}), ...edits[oldName] };
    delete edits[oldName];
  }

  function clearCapturedGroupEqEdits(name, gains) {
    const edits = state.eq.groupEdits?.[name];
    if (!edits) return;
    for (const [key, value] of Object.entries(gains || {})) {
      if (edits[key] === value) delete edits[key];
    }
    if (!Object.keys(edits).length) delete state.eq.groupEdits[name];
  }

  // Target-scoped cancellation of the captured EQ save: a
  // group-specific cancel only ever touches that group's pending
  // save — a GLOBAL pending save or another group's must survive,
  // mirroring cancelPendingCompSave. Cancelling a group save also
  // discards its session edit record.
  function cancelEqPending(groupName = null) {
    if (!state.eq.pendingSave) return;
    if (
      groupName !== null &&
      (state.eq.pendingSave.scope !== "group" || state.eq.pendingSave.group !== groupName)
    ) {
      return;
    }
    const target = state.eq.pendingSave;
    window.clearTimeout(state.eq.scheduled);
    state.eq.pendingSave = null;
    state.eq.pending = false;
    if (target.scope === "group") discardGroupEqEdits(target.group);
  }

  // While a group rename/delete request is in flight, its pending EQ
  // save is suspended: taken out of the slot with its timer stopped,
  // so nothing can fire mid-operation. The caller resolves it from
  // the outcome — retargeted on rename success, restored as-is on
  // failure, dropped on delete success, restored on delete failure —
  // by mutating `.group` (rename) and calling restoreSuspendedEqSave.
  function suspendPendingEqGroup(name) {
    const pending = state.eq.pendingSave;
    if (!pending || pending.scope !== "group" || pending.group !== name) return null;
    window.clearTimeout(state.eq.scheduled);
    state.eq.pendingSave = null;
    return pending;
  }

  // After a failed lifecycle request the outcome can be ambiguous
  // (the server may have applied it before the response was lost).
  // Decide from the server's current group list: a renamed group
  // resolves to the new name, a vanished group discards the save,
  // anything else keeps the original target. Unknown list (null)
  // keeps the target.
  function resolveSuspendedEqAfterFailure(suspended, groupNames, newName = null) {
    if (!suspended) return null;
    if (!Array.isArray(groupNames)) return suspended;
    if (
      newName &&
      groupNames.includes(newName) &&
      !groupNames.includes(suspended.group)
    ) {
      suspended.group = newName;
      return suspended;
    }
    if (!groupNames.includes(suspended.group)) return null;
    return suspended;
  }

  async function reconciledSuspendedEqSave(suspended, newName = null) {
    if (!suspended) return null;
    let groupNames = null;
    try {
      const response = await fetch("/api/state", { cache: "no-store" });
      const fresh = await response.json();
      groupNames = fresh?.config?.groups ? Object.keys(fresh.config.groups) : null;
    } catch {
      groupNames = null;
    }
    return resolveSuspendedEqAfterFailure(suspended, groupNames, newName);
  }

  function restoreSuspendedEqSave(suspended) {
    if (!suspended) return;
    if (state.eq.pendingSave) {
      // A newer save for the same target supersedes the suspended
      // one; a different target's pending save is flushed first.
      if (eqSaveTargetKey(state.eq.pendingSave) === eqSaveTargetKey(suspended)) return;
      flushEqPending();
    }
    state.eq.pendingSave = suspended;
    window.clearTimeout(state.eq.scheduled);
    state.eq.pending = true;
    state.eq.scheduled = window.setTimeout(fireEqSave, 380);
  }

  // A suspended save resolved as dropped (delete success, or a fresh
  // snapshot proves the group gone): discard its edit record and
  // release the pending flag unless a newer save owns the slot now.
  function discardSuspendedEqSave(suspended) {
    if (!suspended) return;
    discardGroupEqEdits(suspended.group);
    if (!state.eq.pendingSave) state.eq.pending = false;
  }

  async function restoreSuspendedEqAfterRenameFailure(suspended, newName) {
    if (!suspended) return;
    const oldName = suspended.group;
    const reconciled = await reconciledSuspendedEqSave(suspended, newName);
    if (!reconciled) {
      discardSuspendedEqSave(suspended);
      return;
    }
    if (reconciled.group !== oldName) retargetGroupEqEdits(oldName, reconciled.group);
    restoreSuspendedEqSave(reconciled);
  }

  async function restoreSuspendedEqAfterDeleteFailure(suspended) {
    if (!suspended) return;
    const reconciled = await reconciledSuspendedEqSave(suspended);
    if (reconciled) restoreSuspendedEqSave(reconciled);
    else discardSuspendedEqSave(suspended);
  }

  // Canonical band identity, mirroring the backend `band_key`: only
  // normalized snapshot-plan values may be keyed, never in-progress
  // editing geometry.
  function eqBandKey(band) {
    const freq = Number(band.freq) || 0;
    const q = Number(band.q) || 1.4;
    return `f${freq.toFixed(2)}|${band.type || "bell"}|${Math.trunc(Number(band.slope) || 24)}|${q.toFixed(2)}`;
  }

  function eqEffectivePlan() {
    const cfg = config();
    const plan = (state.snapshot?.bands || []).map((band) => ({ ...band }));
    const globalScale = clamp(Number(cfg.react_eq_scale ?? 100), 0, 200);
    if (state.eqScope !== "group") return { bands: plan, scale: globalScale };
    const name = state.selectedGroup && groupByName(state.selectedGroup) ? state.selectedGroup : null;
    const eq = name ? groupBus(name).eq || null : null;
    if (!eq) return { bands: plan, scale: globalScale };
    const gains = eq.gains || {};
    for (const band of plan) {
      const key = eqBandKey(band);
      if (Object.prototype.hasOwnProperty.call(gains, key)) band.gain = Number(gains[key]);
    }
    return { bands: plan, scale: clamp(Number(eq.scale ?? globalScale), 0, 200) };
  }

  function setEqScope(scope) {
    if (scope === "group") {
      if (!compGroupName() || state.eqScope === "group") return;
      cancelEqGesture();
      flushEqPending();
      state.eqScope = "group";
    } else {
      if (state.eqScope === "global") return;
      cancelEqGesture();
      state.eqScope = "global";
    }
    syncEqFromSnapshot(true);
  }

  function syncEqScopeUi() {
    if (state.eqScope === "group" && !(state.selectedGroup && groupByName(state.selectedGroup))) {
      state.eqScope = "global";
    }
    const groupMode = state.eqScope === "group";
    const name = groupMode ? state.selectedGroup : null;
    // classList.toggle(..., force) with an unchanged state is a no-op in
    // Chrome (no idle mutation), so these stay bare intentionally —
    // unlike the property writes in this function, which are guarded.
    $("eqScopeGlobal")?.classList.toggle("on", !groupMode);
    setAttr($("eqScopeGlobal"), "aria-pressed", String(!groupMode));
    const groupButton = $("eqScopeGroup");
    if (groupButton) {
      const groupDisabled = !(state.selectedGroup && groupByName(state.selectedGroup));
      if (groupButton.disabled !== groupDisabled) groupButton.disabled = groupDisabled;
      groupButton.classList.toggle("on", groupMode);
      setAttr(groupButton, "aria-pressed", String(groupMode));
      const groupTitle = name ? `Group ${name} — gains and scale only` : "Select a group first";
      if (groupButton.title !== groupTitle) groupButton.title = groupTitle;
      setText(groupButton, name ? `GROUP · ${name}` : "GROUP");
    }
    const label = $("eqScopeState");
    if (label) {
      setText(label, groupMode ? `GROUP · GAINS + SCALE` : "GLOBAL");
    }
    // T4: the consequence phrase under the scope bar and the window
    // sentence both derive from the same scope state (directed writes).
    setText(
      $("eqScopeConsequence"),
      groupMode ? `${name} band gains + scale only — the shared plan stays untouched.` : "Editing the shared band plan — every group follows.",
    );
    setText($("studioSentence"), groupMode ? `${name} has its own EQ plan.` : "The whole room shares one EQ plan.");
    $("eqDevice")?.classList.toggle("group-scope", groupMode);
    // Global-only controls stay disabled in GROUP; the scale slider
    // and the gain knob remain enabled (6.2c.4).
    for (const id of ["eqPower", "eqDetect", "eqAdaptive", "eqSolo"]) {
      const control = $(id);
      if (control && control.disabled !== groupMode) control.disabled = groupMode;
    }
    document.querySelectorAll("[data-count], [data-ab]").forEach((button) => {
      if (button.disabled !== groupMode) button.disabled = groupMode;
    });
    // Band-row power/type/slope are global-only: native disabled also
    // drops them from the tab order, like the inert knobs' tabindex.
    document.querySelectorAll("[data-band-power], [data-band-type], [data-band-slope]").forEach((button) => {
      if (button.disabled !== groupMode) button.disabled = groupMode;
    });
    document.querySelectorAll(".eq-knob").forEach((knob) => {
      const locked = groupMode && knob.dataset.eqknob !== "gain";
      setAttr(knob, "aria-disabled", String(locked));
      const tabIndex = locked ? -1 : 0;
      if (knob.tabIndex !== tabIndex) knob.tabIndex = tabIndex;
    });
  }

  function syncEqFromSnapshot(force = false) {
    const cfg = config();
    if (!force && state.eq.pending) return;
    const effective = eqEffectivePlan();
    const signature = JSON.stringify([
      state.eqScope,
      state.selectedGroup,
      effective.scale,
      effective.bands.map((band) => [band.freq, band.type, band.gain, band.q, band.slope, band.enabled, band.solo, band.color]),
    ]);
    if (force || !state.eq.bands.length || signature !== state.eq.signature) {
      state.eq.bands = effective.bands;
      state.eq.signature = signature;
    }
    state.eq.scale = effective.scale;
    state.eq.adaptive = cfg.react_eq_adaptive !== false;
    state.eq.selected = clamp(state.eq.selected, 0, Math.max(0, state.eq.bands.length - 1));
    syncEqScopeUi();
  }

  function bandGain(freq, band) {
    if (band.enabled === false) return 0;
    const centre = Math.max(20, Number(band.freq) || 1000);
    const kind = band.type || "bell";
    const scale = clamp(Number(state.eq.scale) || 0, 0, 200) / 100;
    const gain = bandAllowsGain(band) ? (Number(band.gain) || 0) * scale : 0;
    const q = effectiveQ(band);
    const octaves = Math.log2(freq / centre);
    const sigma = Math.max(0.045, 0.5 / q);
    // A cut still resonates at its corner: Q is the peak of the first filter
    // section, so the curve has to show it or the knob would look dead.
    const resonance = 20 * Math.log10(Math.max(q, 0.1) / 0.7071);
    const bump = resonance * Math.exp(-0.5 * Math.pow(octaves / 0.45, 2));
    if (kind === "lowpass") {
      const order = Math.max(1, Number(band.slope || 24) / 6);
      return gain - 24 * (1 - 1 / (1 + Math.pow(freq / centre, order))) + bump;
    }
    if (kind === "highpass") {
      const order = Math.max(1, Number(band.slope || 24) / 6);
      return gain - 24 * (1 - 1 / (1 + Math.pow(centre / freq, order))) + bump;
    }
    if (kind === "notch") return gain - 24 * Math.exp(-0.5 * Math.pow(octaves / sigma, 2));
    if (kind === "flat") return gain;
    if (kind === "bandpass") {
      const order = Math.max(1, Number(band.slope || 24) / 6);
      const edge = Math.pow(2, 0.5 / q);
      const below = 1 / (1 + Math.pow(centre / edge / freq, order));
      const above = 1 / (1 + Math.pow(freq / (centre * edge), order));
      return gain - 24 * (1 - below * above);
    }
    return gain * Math.exp(-0.5 * Math.pow(octaves / sigma, 2));
  }

  function curveGain(freq, bands) {
    let total = 0;
    for (const band of bands) total += bandGain(freq, band);
    return clamp(total, -18, 18);
  }

  function bandDisplayGain(band) {
    // The handle follows the band's own gain, never the filter's -12 dB
    // corner, so every shape can be raised and lowered from the graph.
    return Number(band.gain) || 0;
  }

  function renderEqBands() {
    // Structural signature only (no selection): a selection change never
    // rebuilds the strip, so focus on a band button survives selection
    // and polls; selectBand moves the .selected class in place.
    const plan = JSON.stringify({
      bands: eqBands().map((band) => [band.type, band.enabled, band.color]),
    });
    const host = $("eqBands");
    if (sameRender(host, plan)) {
      eqBands().forEach((_, index) => syncBandDom(index));
      return;
    }
    const html = eqBands().map((band, index) => {
      const cut = EQ_CUT_TYPES.has(band.type);
      const icon = EQ_ICONS[band.type] || EQ_ICONS.bell;
      return `<div class="eq-band${index === state.eq.selected ? " selected" : ""}${band.enabled === false ? " off" : ""}${cut ? " cut" : ""}" data-band-index="${index}">
        <button class="band-power ${band.enabled === false ? "" : "on"}" data-band-power="${index}" title="Enable or mute band ${index + 1}" aria-label="Band ${index + 1} power" aria-pressed="${band.enabled !== false}"${eqLocked() ? " disabled" : ""}>●</button>
        <button class="type-btn" data-band-type="${index}" title="${esc(TYPE_LABEL[band.type] || band.type)} — click to cycle the shape" aria-label="Band ${index + 1} shape ${esc(TYPE_LABEL[band.type] || band.type)}"${eqLocked() ? " disabled" : ""}><svg viewBox="0 0 24 14" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round">${icon}</svg></button>
        <span class="read"><span class="freq" data-band-freq="${index}" title="${esc(fmtFreq(band.freq))} Hz">${esc(fmtFreq(band.freq))}</span><span class="gain" data-band-gain="${index}">${eqBandGainText(band)}</span></span>
        <button class="slope-btn" data-band-slope="${index}" title="Slope — click to cycle" aria-label="Band ${index + 1} slope ${Number(band.slope) || 24} dB"${eqLocked() ? " disabled" : ""}>${Number(band.slope) || 24}</button>
      </div>`;
    }).join("");
    mountHTML(host, html, plan);
    eqBands().forEach((_, index) => syncBandDom(index));
  }

  function eqBandGainText(band) {
    if (!bandAllowsGain(band)) return TYPE_SHORT[band.type] || "—";
    const gain = Number(band.gain) || 0;
    return `${gain >= 0 ? "+" : MINUS}${Math.abs(gain).toFixed(1)}`;
  }

  function syncBandDom(index) {
    const band = eqBands()[index];
    if (!band) return;
    const column = document.querySelector(`.eq-band[data-band-index="${index}"]`);
    if (!column) return;
    const gain = column.querySelector(`[data-band-gain="${index}"]`);
    const freq = column.querySelector(`[data-band-freq="${index}"]`);
    const power = column.querySelector(`[data-band-power="${index}"]`);
    const slope = column.querySelector(`[data-band-slope="${index}"]`);
    if (freq) {
      setText(freq, String(fmtFreq(band.freq)));
      setAttr(freq, "title", `${fmtFreq(band.freq)} Hz`);
    }
    if (gain) setText(gain, eqBandGainText(band));
    if (power) {
      power.classList.toggle("on", band.enabled !== false);
      setAttr(power, "aria-pressed", String(band.enabled !== false));
    }
    if (slope) {
      setText(slope, String(Number(band.slope) || 24));
      setAttr(slope, "aria-label", `Band ${index + 1} slope ${Number(band.slope) || 24} dB`);
    }
  }

  function renderEqControls() {
    const cfg = config();
    const bands = eqBands();
    const enabled = cfg.react_eq_enabled !== false;
    const active = bands.filter((band) => band.enabled !== false).length;
    $("eqDevice").classList.toggle("off", !enabled);
    $("eqPower").classList.toggle("on", enabled);
    setAttr($("eqPower"), "aria-pressed", String(enabled));
    setText($("eqAssign"), `${bands.length} bands · ${active} active`);
    setAttr($("eqAssign"), "title", `${bands.length} bands · ${active} active`);
    document.querySelectorAll("[data-count]").forEach((button) => {
      const active = Number(button.dataset.count) === bands.length;
      button.classList.toggle("on", active);
      setAttr(button, "aria-pressed", String(active));
    });
    $("eqDetect").checked = Boolean(cfg.react_active_bands);
    if (document.activeElement !== $("eqScale")) $("eqScale").value = String(Math.round(state.eq.scale / 5) * 5);
    setText($("eqScaleOut"), `${Math.round(state.eq.scale)}%`);
    $("eqAdaptive").classList.toggle("on", state.eq.adaptive);
    setAttr($("eqAdaptive"), "aria-pressed", String(state.eq.adaptive));
    const band = currentBand();
    const solo = Boolean(band && band.solo);
    $("eqSolo").classList.toggle("on", solo);
    setAttr($("eqSolo"), "aria-pressed", String(solo));
    document.querySelectorAll("[data-ab]").forEach((button) => {
      const on = button.dataset.ab === state.eq.memory;
      button.classList.toggle("on", on);
      setAttr(button, "aria-pressed", String(on));
    });
    syncEqKnobs();
    updateEqDetail();
  }

  function syncEqKnobs() {
    const band = currentBand();
    if (!band) return;
    document.querySelectorAll(".eq-knob").forEach((knob) => {
      const key = knob.dataset.eqknob;
      const min = Number(knob.dataset.min);
      const max = Number(knob.dataset.max);
      const disabled = eqLocked() && key !== "gain";
      knob.classList.toggle("disabled", disabled);
      const raw = Number(band[key]);
      const value = Number.isFinite(raw) ? raw : min;
      const turn = String(clamp(
        key === "freq"
          ? Math.log(Math.max(min, value) / min) / Math.log(max / min)
          : (value - min) / (max - min),
        0,
        1,
      ));
      if (knob.style.getPropertyValue("--turn") !== turn) knob.style.setProperty("--turn", turn);
      setAttr(knob, "aria-valuemin", String(min));
      setAttr(knob, "aria-valuemax", String(max));
      setAttr(knob, "aria-valuenow", String(value));
      setAttr(knob, "aria-valuetext", key === "freq"
        ? `${Math.round(value)} Hz`
        : key === "gain"
          ? `${value >= 0 ? "+" : ""}${value.toFixed(1)} dB`
          : `${value.toFixed(2)} Q`);
      setAttr(knob, "aria-disabled", String(disabled));
    });
    setText($("eqFreqOut"), band.freq >= 1000 ? `${round1(band.freq / 1000)}k` : String(Math.round(band.freq)));
    setText($("eqGainOut"), bandAllowsGain(band) ? `${Number(band.gain) >= 0 ? "+" : MINUS}${Math.abs(Number(band.gain) || 0).toFixed(1)}` : "—");
    setText($("eqQOut"), Number(band.q).toFixed(2).replace(/0$/, ""));
  }

  function updateEqDetail() {
    const band = currentBand();
    if (!band) return;
    setText($("detailIndex"), String(state.eq.selected + 1));
    setText($("detailShape"), TYPE_LABEL[band.type] || band.type);
    setText($("detailFreq"), `${fmtFreq(band.freq)} Hz`);
    setText($("detailQ"), Number(band.q).toFixed(2));
    setText($("detailSlope"), EQ_SLOPE_TYPES.has(band.type) ? `${Number(band.slope) || 24} dB` : "—");
    setText($("detailGain"), bandAllowsGain(band) ? `${Number(band.gain) >= 0 ? "+" : MINUS}${Math.abs(Number(band.gain) || 0).toFixed(1)} dB` : "—");
    setText($("detailLamp"), band.enabled === false ? "Bypassed" : band.solo ? "Audition" : "On");
  }

  function selectBand(index) {
    if (!eqBands()[index]) return;
    const previous = state.eq.selected;
    state.eq.selected = index;
    if (previous !== index) {
      document.querySelectorAll(".eq-band.selected").forEach((node) => node.classList.remove("selected"));
      document.querySelector(`.eq-band[data-band-index="${index}"]`)?.classList.add("selected");
    }
    renderEqControls();
    drawEq();
  }

  function setBandEnabled(index, enabled) {
    if (eqLocked()) return;
    const band = eqBands()[index];
    if (!band) return;
    band.enabled = Boolean(enabled);
    if (band.enabled) state.eq.selected = index;
    renderEqBands();
    renderEqControls();
    drawEq();
    scheduleEqSave();
  }

  function cycleBandType(index) {
    if (eqLocked()) return;
    const band = eqBands()[index];
    if (!band) return;
    const types = EQ_TYPES.filter((type) => (state.snapshot?.eq_limits?.types || []).some((item) => item.id === type) || !state.snapshot?.eq_limits);
    const order = types.length ? types : EQ_TYPES;
    const current = order.indexOf(band.type);
    band.type = order[(current + 1) % order.length] || "bell";
    if (!bandAllowsGain(band)) band.gain = 0;
    state.eq.selected = index;
    renderEqBands();
    renderEqControls();
    drawEq();
    scheduleEqSave();
  }

  function cycleBandSlope(index) {
    if (eqLocked()) return;
    const band = eqBands()[index];
    if (!band || !EQ_SLOPE_TYPES.has(band.type)) return;
    const slopes = state.snapshot?.eq_limits?.slopes || [12, 24, 48];
    const current = slopes.indexOf(Number(band.slope));
    band.slope = slopes[(current + 1) % slopes.length];
    syncBandDom(index);
    renderEqControls();
    drawEq();
    scheduleEqSave();
  }

  // The EQ save payload is captured immutably at schedule time — scope,
  // group and complete values — so a later scope/selection change
  // (which re-derives the working copy) can never rewrite what a
  // pending or in-flight save will POST. This is the one EQ
  // persistence path; there is no live-state fallback.
  function captureGlobalEqPayload() {
    return {
      selectedFreq: eqBands()[state.eq.selected]?.freq,
      bands: eqBands().map((band) => ({
        freq: Number(band.freq),
        type: band.type,
        gain: Number(band.gain) || 0,
        q: Number(band.q) || 1.4,
        slope: Number(band.slope) || 24,
        lamp: Number.isInteger(band.lamp) ? band.lamp : -1,
        solo: Boolean(band.solo),
        enabled: band.enabled !== false,
      })),
      scale: state.eq.scale,
      adaptive: state.eq.adaptive,
    };
  }

  // Explicit GROUP gain edits, per group: canonical key (from the
  // normalized snapshot plan band at this index) -> last base gain
  // edited there. Capture unions these with the stored overrides;
  // untouched bands never materialize (§4).
  function noteGroupEqGainEdit(index) {
    if (state.eqScope !== "group") return;
    const name = compGroupName();
    const planBand = state.snapshot?.bands?.[index];
    const working = state.eq.bands[index];
    if (!name || !planBand || !working) return;
    if (!state.eq.groupEdits) state.eq.groupEdits = {};
    const edits = state.eq.groupEdits[name] || (state.eq.groupEdits[name] = {});
    edits[eqBandKey(planBand)] = Number(working.gain) || 0;
  }

  function captureGroupEqPayload(name) {
    // Sparse candidates (§4): every stored override key plus every
    // key explicitly edited in GROUP. Values come from the working
    // copy where the band is in the plan (kept in plan order by the
    // derivation), recorded edit values win for edited keys, and
    // stored values stand for keys outside the plan. Nothing is
    // filtered here: persistEq applies the single authoritative
    // §4.5 pruning against the resulting normalized plan at build.
    const existing = groupBus(name).eq || null;
    const existingGains = existing?.gains || {};
    const edited = state.eq.groupEdits?.[name] || {};
    const gains = {};
    for (const [key, value] of Object.entries(existingGains)) {
      gains[key] = Number(value);
    }
    (state.snapshot?.bands || []).forEach((band, index) => {
      const key = eqBandKey(band);
      if (!Object.prototype.hasOwnProperty.call(gains, key)) return;
      const working = state.eq.bands[index];
      if (working) gains[key] = Number(working.gain) || 0;
    });
    for (const [key, value] of Object.entries(edited)) {
      gains[key] = Number(value) || 0;
    }
    return { scale: clamp(Number(state.eq.scale) || 0, 0, 200), gains };
  }

  function captureEqSave() {
    if (state.eqScope === "group") {
      const name = compGroupName();
      if (!name) return null;
      return { scope: "group", group: name, eq: captureGroupEqPayload(name) };
    }
    return { scope: "global", payload: captureGlobalEqPayload() };
  }

  function eqSaveTargetKey(save) {
    return save.scope === "group" ? `group:${save.group}` : "global";
  }

  function fireEqSave() {
    const captured = state.eq.pendingSave;
    if (!captured) return;
    state.eq.pendingSave = null;
    persistEq(captured);
  }

  function scheduleEqSave(delay = 380) {
    // Persistence machinery for both scopes. Global-only entry points
    // guard themselves with eqLocked(); the gain/scale entry points
    // are enabled in GROUP since 6.2c.4 and legitimately schedule.
    const captured = captureEqSave();
    if (!captured) return;
    // Same target: coalesce into the pending debounce. Different
    // target: flush the captured write first (it rides actionQueue
    // ahead of anything scheduled later), then schedule the new one.
    if (
      state.eq.pendingSave &&
      eqSaveTargetKey(state.eq.pendingSave) !== eqSaveTargetKey(captured)
    ) {
      flushEqPending();
    }
    state.eq.pendingSave = captured;
    window.clearTimeout(state.eq.scheduled);
    state.eq.pending = true;
    state.eq.scheduled = window.setTimeout(fireEqSave, delay);
  }

  async function persistEq(captured) {
    if (captured?.scope === "group") {
      // Build the payload against the normalized snapshot plan only
      // after every write queued ahead of this one has resolved — a
      // pending or in-flight GLOBAL geometry save included — so the
      // keys below always come from that resulting plan, never from
      // mutable working-copy geometry. This filter is the single
      // authoritative §4.5 pruning point: keys outside the resulting
      // plan drop here and only here. The write itself then rides
      // the same actionQueue behind anything enqueued meanwhile.
      let queue;
      do {
        queue = actionQueue;
        await queue;
      } while (actionQueue !== queue);
      // Reconciled against current server state: a group that no
      // longer exists (renamed away, deleted, vanished externally)
      // is never resurrected by this delayed write; the server's
      // unknown-group rejection remains the backstop for writes
      // already on the wire.
      if (!groupByName(captured.group)) {
        if (!state.eq.pendingSave) state.eq.pending = false;
        return null;
      }
      const planKeys = new Set((state.snapshot?.bands || []).map((band) => eqBandKey(band)));
      const gains = {};
      for (const [key, value] of Object.entries(captured.eq.gains || {})) {
        if (planKeys.has(key)) gains[key] = value;
      }
      const eq = { scale: captured.eq.scale, gains };
      try {
        const result = await action("/api/mix", { groups: { [captured.group]: { eq } } }, null);
        // A successful write turns the carried edits into stored
        // overrides: drop their session record. A failed write
        // (null) keeps it, so a later save can carry them again.
        if (result) clearCapturedGroupEqEdits(captured.group, eq.gains);
        return result;
      } finally {
        if (!state.eq.pendingSave) state.eq.pending = false;
      }
    }
    // GLOBAL: the core keeps bands sorted by frequency, so a drag can
    // change the index of the selected band. Remember which frequency
    // was selected and re-find it once the saved snapshot comes back.
    const selectedFreq = captured.payload.selectedFreq;
    const cap = captured.payload;
    const payload = {
      react_eq: cap.bands,
      react_eq_bands: cap.bands.length,
      react_eq_scale: cap.scale,
      react_eq_adaptive: cap.adaptive,
    };
    try {
      const data = await action("/api/config", payload, null);
      if (data && data.config) {
        state.snapshot = data;
        if (!state.eq.pendingSave) state.eq.pending = false;
        syncEqFromSnapshot(true);
        if (Number.isFinite(selectedFreq)) {
          let best = state.eq.selected;
          let distance = Infinity;
          state.eq.bands.forEach((band, index) => {
            const gap = Math.abs(Math.log((Number(band.freq) || 1) / selectedFreq));
            if (gap < distance) {
              distance = gap;
              best = index;
            }
          });
          state.eq.selected = best;
          renderEqBands();
          renderEqControls();
          drawEq();
        }
        renderAll();
      }
    } catch (error) {
      toast(error.message, true);
    } finally {
      if (!state.eq.pendingSave) state.eq.pending = false;
    }
  }

  function storeEqMemory(slot) {
    if (eqLocked()) return;
    state.eq.memories[slot] = {
      bands: eqBands().map((band) => ({ ...band, solo: false })),
      scale: state.eq.scale,
      adaptive: state.eq.adaptive,
    };
    saveJson(EQ_MEMORY_KEY, state.eq.memories);
    state.eq.memory = slot;
    toast(`EQ memory ${slot} stored`);
    renderEqControls();
  }

  function recallEqMemory(slot) {
    if (eqLocked()) return;
    const memory = state.eq.memories[slot];
    if (!memory) {
      storeEqMemory(slot);
      return;
    }
    state.eq.bands = memory.bands.map((band, index) => ({
      ...band,
      solo: false,
      color: band.color || PALETTE[index % PALETTE.length],
    }));
    state.eq.scale = clamp(Number(memory.scale) || 100, 0, 200);
    state.eq.adaptive = memory.adaptive !== false;
    state.eq.selected = clamp(state.eq.selected, 0, state.eq.bands.length - 1);
    state.eq.memory = slot;
    renderEqBands();
    renderEqControls();
    drawEq();
    scheduleEqSave(0);
    toast(`EQ memory ${slot} recalled`);
  }

  function addBand(freq) {
    if (eqLocked()) return;
    const max = state.snapshot?.eq_limits?.max || 16;
    if (eqBands().length >= max) {
      toast(`${max} bands is the maximum.`, true);
      return;
    }
    eqBands().push({
      freq: clamp(freq || 1000, 20, 20000),
      type: "bell",
      gain: 0,
      q: 1.4,
      slope: 24,
      lamp: -1,
      solo: false,
      enabled: true,
      color: PALETTE[eqBands().length % PALETTE.length],
    });
    state.eq.selected = eqBands().length - 1;
    renderEqBands();
    renderEqControls();
    drawEq();
    scheduleEqSave(80);
  }

  function setBandCount(count) {
    if (eqLocked()) return;
    const next = clamp(Number(count) || 8, state.snapshot?.eq_limits?.min || 2, state.snapshot?.eq_limits?.max || 16);
    const current = eqBands();
    if (next === current.length) return;
    if (next < current.length) {
      state.eq.bands = current.slice(0, next);
    } else {
      for (let index = current.length; index < next; index += 1) {
        const ratio = Math.pow(16000 / 32, index / (next - 1));
        state.eq.bands.push({
          freq: clamp(32 * ratio, 20, 20000),
          type: "bell",
          gain: 0,
          q: 1.4,
          slope: 24,
          lamp: -1,
          solo: false,
          enabled: true,
          color: PALETTE[index % PALETTE.length],
        });
      }
    }
    state.eq.selected = clamp(state.eq.selected, 0, state.eq.bands.length - 1);
    renderEqBands();
    renderEqControls();
    drawEq();
    scheduleEqSave(60);
  }

  // ------------------------------------------------------------- EQ canvas

  const F_MIN = 20;
  const F_MAX = 20000;

  function freqFromX(x, width) {
    const ratio = clamp(x / Math.max(1, width), 0, 1);
    return F_MIN * Math.pow(F_MAX / F_MIN, ratio);
  }

  function xFromFreq(freq, width) {
    return (Math.log(clamp(freq, F_MIN, F_MAX) / F_MIN) / Math.log(F_MAX / F_MIN)) * width;
  }

  function gainFromY(y, height) {
    return clamp(18 - (y / Math.max(1, height)) * 36, -18, 18);
  }

  function yFromGain(gain, height) {
    return ((18 - clamp(gain, -18, 18)) / 36) * height;
  }

  // Per-canvas ctx/size cache: a hit skips getContext and the backing-size
  // work; the CSS-size check still catches layout changes, and resize
  // clears the map outright (see scheduleCanvasRedraw).
  const canvasCache = new Map();
  function prepareCanvas(canvas) {
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const hit = canvasCache.get(canvas);
    if (hit && hit.dpr === dpr && canvas.clientWidth === hit.cssW && canvas.clientHeight === hit.cssH
      && canvas.width === hit.bw && canvas.height === hit.bh) {
      hit.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      hit.ctx.clearRect(0, 0, hit.cssW, hit.cssH);
      return { ctx: hit.ctx, width: hit.cssW, height: hit.cssH };
    }
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const width = Math.round(rect.width * dpr);
    const height = Math.round(rect.height * dpr);
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, rect.width, rect.height);
    canvasCache.set(canvas, { ctx, dpr, cssW: rect.width, cssH: rect.height, bw: width, bh: height });
    return { ctx, width: rect.width, height: rect.height };
  }

  let eqDrawKey = "";
  function drawEq() {
    const canvas = $("eqCanvas");
    if (!canvas) return;
    // Effective-signature cache: identical bands (slope included — it
    // shapes the cut curves)/scope/selection/size, drag state and meter
    // levels mean the previous frame is still on the canvas. Meter levels
    // are quantized to whole dB in the key: sub-dB wobble is invisible at
    // these heights, so this is a deliberate frame-equality approximation,
    // not an exact one.
    const drawKey = JSON.stringify([
      state.eq.signature, state.eqScope, state.selectedGroup, state.eq.selected,
      state.eq.scale, state.eq.adaptive, config().react_eq_enabled !== false,
      canvas.clientWidth, canvas.clientHeight,
      state.eq.dragging ? [state.eq.dragging.index, state.eq.dragging.mode] : null,
      eqBands().map((band) => [band.freq, band.gain, band.q, band.slope, band.enabled, band.type, band.color]),
      (state.meter.bands || []).map((value) => (Number.isFinite(Number(value)) ? Math.round(Number(value)) : null)),
    ]);
    if (drawKey === eqDrawKey && canvas.width) return;
    eqDrawKey = drawKey;
    const prepared = prepareCanvas(canvas);
    if (!prepared) return;
    const { ctx, width, height } = prepared;
    const enabled = config().react_eq_enabled !== false;
    const bands = eqBands();
    const gridColor = "#232325";
    const dimColor = "#46464a";
    ctx.font = "6px ui-monospace, monospace";
    ctx.textBaseline = "middle";
    for (const freq of [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]) {
      const x = xFromFreq(freq, width);
      ctx.strokeStyle = freq === 1000 ? "#2f2f31" : gridColor;
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, height);
      ctx.stroke();
      if (width > 320) {
        ctx.fillStyle = dimColor;
        ctx.fillText(freq >= 1000 ? `${freq / 1000}k` : String(freq), x + 2, height - 6);
      }
    }
    for (const gain of [-18, -12, -6, 0, 6, 12, 18]) {
      const y = yFromGain(gain, height);
      ctx.strokeStyle = gain === 0 ? "#3a3a3d" : gridColor;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
      ctx.stroke();
      if (width > 320) {
        ctx.fillStyle = dimColor;
        ctx.fillText(gain > 0 ? `+${gain}` : String(gain), 3, y - 5);
      }
    }
    // live band levels along the bottom edge
    const levels = state.meter.bands || [];
    bands.forEach((band, index) => {
      const value = Number(levels[index]);
      if (!Number.isFinite(value)) return;
      const normalized = clamp((value + 60) / 60, 0, 1);
      const x = xFromFreq(band.freq, width);
      ctx.fillStyle = band.color || "#fcbe11";
      ctx.globalAlpha = 0.14 + normalized * 0.18;
      ctx.fillRect(x - 2, height - normalized * 14, 4, normalized * 14);
      ctx.globalAlpha = 1;
    });
    ctx.beginPath();
    const points = Math.max(120, Math.round(width));
    for (let index = 0; index <= points; index += 1) {
      const x = (index / points) * width;
      const freq = freqFromX(x, width);
      const y = yFromGain(curveGain(freq, bands), height);
      if (index === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.strokeStyle = enabled ? "#fcbe11" : "#6d6a63";
    ctx.lineWidth = 1.4;
    ctx.stroke();
    ctx.lineTo(width, yFromGain(0, height));
    ctx.lineTo(0, yFromGain(0, height));
    ctx.closePath();
    ctx.fillStyle = enabled ? "rgba(252,190,17,.09)" : "rgba(120,117,110,.06)";
    ctx.fill();
    ctx.lineWidth = 1;
    bands.forEach((band, index) => {
      const x = xFromFreq(band.freq, width);
      const y = yFromGain(bandDisplayGain(band), height);
      const selected = index === state.eq.selected;
      const radius = selected ? 6 : 4.5;
      ctx.beginPath();
      ctx.arc(x, y, radius, 0, Math.PI * 2);
      ctx.fillStyle = band.enabled === false ? "#141415" : (band.color || "#fcbe11");
      ctx.fill();
      ctx.strokeStyle = selected ? "#e9e7e2" : "#0a0a0b";
      ctx.lineWidth = selected ? 1.5 : 1;
      ctx.stroke();
      ctx.lineWidth = 1;
      if (radius >= 5) {
        ctx.fillStyle = "#0a0a0b";
        ctx.font = "600 6px ui-monospace, monospace";
        ctx.textAlign = "center";
        ctx.fillText(String(index + 1), x, y + 0.5);
        ctx.textAlign = "left";
      }
    });
    if (state.eq.dragging) {
      const band = bands[state.eq.dragging.index];
      if (band) {
        const x = xFromFreq(band.freq, width);
        const y = yFromGain(bandDisplayGain(band), height);
        ctx.strokeStyle = "rgba(233,231,226,.28)";
        ctx.setLineDash([2, 2]);
        ctx.beginPath();
        ctx.moveTo(x, 0);
        ctx.lineTo(x, height);
        ctx.moveTo(0, y);
        ctx.lineTo(width, y);
        ctx.stroke();
        ctx.setLineDash([]);
      }
    }
  }

  function eqHitNode(x, y) {
    const canvas = $("eqCanvas");
    const rect = canvas.getBoundingClientRect();
    const width = rect.width;
    const height = rect.height;
    let best = -1;
    let bestDistance = 14;
    eqBands().forEach((band, index) => {
      const nodeX = xFromFreq(band.freq, width);
      const nodeY = yFromGain(bandDisplayGain(band), height);
      const distance = Math.hypot(nodeX - x, nodeY - y);
      if (distance < bestDistance) {
        bestDistance = distance;
        best = index;
      }
    });
    return best;
  }

  function eqPoint(event) {
    const rect = $("eqCanvas").getBoundingClientRect();
    return {
      x: event.clientX - rect.left,
      y: event.clientY - rect.top,
      width: rect.width,
      height: rect.height,
      left: rect.left,
      top: rect.top,
    };
  }

  function startEqDrag(event) {
    const point = eqPoint(event);
    const index = eqHitNode(point.x, point.y);
    if (index < 0) return;
    selectBand(index);
    const band = eqBands()[index];
    state.eq.dragging = {
      index,
      // GROUP scope drags gain only: Q (Alt/right) stays inert there.
      mode: !eqLocked() && (event.altKey || event.button === 2) ? "q" : "xy",
      startX: point.x,
      startY: point.y,
      startFreq: band.freq,
      startGain: Number(band.gain) || 0,
      startQ: Number(band.q) || 1.4,
      width: point.width,
      height: point.height,
      left: point.left ?? point.x - event.clientX,
      top: point.top ?? point.y - event.clientY,
    };
    drawEq();
    event.preventDefault();
  }

  // Drag moves coalesce into one pending frame; the latest coordinates
  // win and pointerup flushes them synchronously for an exact final state.
  function moveEqDrag(event) {
    if (!state.eq.dragging) return;
    state.eq.dragPoint = { clientX: event.clientX, clientY: event.clientY, shiftKey: Boolean(event.shiftKey) };
    if (typeof requestAnimationFrame !== "function") {
      applyEqDragPoint();
      return;
    }
    if (state.eq.dragFrame) return;
    state.eq.dragFrame = requestAnimationFrame(() => {
      state.eq.dragFrame = null;
      applyEqDragPoint();
    });
  }

  function applyEqDragPoint() {
    const drag = state.eq.dragging;
    const saved = state.eq.dragPoint;
    if (!drag || !saved) return;
    const band = eqBands()[drag.index];
    if (!band) return;
    const point = {
      x: saved.clientX - (drag.left || 0),
      y: saved.clientY - (drag.top || 0),
      width: drag.width,
      height: drag.height,
    };
    const fine = saved.shiftKey ? 0.2 : 1;
    if (drag.mode === "q") {
      if (!eqLocked()) {
        band.q = clamp(drag.startQ * Math.pow(2, (-(point.y - drag.startY) / 90) * fine), 0.1, 18);
      }
    } else {
      if (!eqLocked()) {
        const targetFreq = freqFromX(point.x, drag.width);
        const ratio = targetFreq / clamp(drag.startFreq, F_MIN, F_MAX);
        band.freq = clamp(drag.startFreq * Math.pow(ratio, fine), F_MIN, F_MAX);
      }
      if (bandAllowsGain(band)) {
        const targetGain = gainFromY(point.y, drag.height);
        band.gain = clamp(round1(drag.startGain + (targetGain - gainFromY(drag.startY, drag.height)) * fine), -18, 18);
      }
    }
    syncBandDom(drag.index);
    renderEqControls();
    drawEq();
  }

  function endEqDrag() {
    if (state.eq.dragFrame) {
      if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(state.eq.dragFrame);
      state.eq.dragFrame = null;
      applyEqDragPoint();
    }
    const drag = state.eq.dragging;
    if (!drag) return;
    state.eq.dragging = null;
    drawEq();
    const band = eqBands()[drag.index];
    if (!band) return;
    const gainChanged = (Number(band.gain) || 0) !== (Number(drag.startGain) || 0);
    const changed =
      gainChanged ||
      Number(band.freq) !== Number(drag.startFreq) ||
      Number(band.q) !== Number(drag.startQ);
    if (!changed) return;
    if (gainChanged && drag.mode !== "q" && bandAllowsGain(band)) {
      noteGroupEqGainEdit(drag.index);
    }
    scheduleEqSave();
  }

  function eqWheel(event) {
    if (eqLocked()) return;
    const point = eqPoint(event);
    const index = eqHitNode(point.x, point.y);
    const band = eqBands()[index >= 0 ? index : state.eq.selected];
    if (!band) return;
    event.preventDefault();
    if (index >= 0) selectBand(index);
    const fine = event.shiftKey ? 0.25 : 1;
    const delta = Number.isFinite(event.deltaY) ? event.deltaY : 0;
    band.q = clamp((Number(band.q) || 1.4) * Math.pow(2, (delta / 480) * fine), 0.1, 18);
    syncBandDom(state.eq.selected);
    renderEqControls();
    drawEq();
    scheduleEqSave(260);
  }

  // ------------------------------------------------------------ dynamics

  // Stage 6.1: Dynamics scope. GLOBAL edits the shared configuration
  // (existing behaviour, sync restart on change). GROUP edits only that
  // group's `dyn` object in the mix bus — applied live by the running
  // sync, per lamp, with no restart. A group without `dyn` inherits
  // GLOBAL exactly; the first edit materialises a complete dyn object
  // seeded from the effective (global) values.
  function compGroupName() {
    return state.selectedGroup && groupByName(state.selectedGroup)
      ? state.selectedGroup
      : null;
  }

  function compGlobalValues() {
    const cfg = config();
    const values = { auto: cfg.react_auto || "off", enabled: cfg.react_comp_enabled !== false };
    for (const key of Object.keys(COMP_DEFAULTS)) {
      const value = Number(cfg[`react_${key}`]);
      values[key] = Number.isFinite(value) ? value : COMP_DEFAULTS[key];
    }
    return values;
  }

  function compEffective() {
    const global = compGlobalValues();
    if (state.compScope !== "group") return { ...global, inherited: false, dyn: null };
    const name = compGroupName();
    if (!name) return { ...global, inherited: false, dyn: null };
    const dyn = groupBus(name).dyn || null;
    if (!dyn) return { ...global, inherited: true, dyn: null };
    return {
      threshold: dyn.threshold ?? global.threshold,
      attack: dyn.attack ?? global.attack,
      release: dyn.release ?? global.release,
      punch: dyn.punch ?? global.punch,
      auto: dyn.auto ?? global.auto,
      enabled: dyn.enabled ?? global.enabled,
      inherited: false,
      dyn,
    };
  }

  function syncCompScopeUi(effective) {
    const name = compGroupName();
    const groupMode = state.compScope === "group" && Boolean(name);
    // Same intentional no-op toggles as syncEqScopeUi (see there).
    $("compScopeGlobal")?.classList.toggle("on", !groupMode);
    setAttr($("compScopeGlobal"), "aria-pressed", String(!groupMode));
    const groupButton = $("compScopeGroup");
    if (groupButton) {
      if (groupButton.disabled !== !name) groupButton.disabled = !name;
      groupButton.classList.toggle("on", groupMode);
      setAttr(groupButton, "aria-pressed", String(groupMode));
      const groupTitle = name ? `Edit Dynamics for group ${name}` : "Select a group first";
      if (groupButton.title !== groupTitle) groupButton.title = groupTitle;
    }
    const label = $("compScopeState");
    if (label) {
      setText(
        label,
        !groupMode ? "GLOBAL" : effective.inherited ? "INHERIT GLOBAL" : `GROUP · ${name.toUpperCase()}`,
      );
    }
    const inherit = $("compInherit");
    if (inherit) {
      const showInherit = !(groupMode && effective.dyn);
      if (inherit.hidden !== showInherit) inherit.hidden = showInherit;
    }
    $("compDevice")?.classList.toggle("group-scope", groupMode);
  }

  function syncCompFromSnapshot() {
    const cfg = config();
    if (state.compScope === "group" && !compGroupName()) state.compScope = "global";
    const effective = compEffective();
    if (!knobDrag) {
      for (const key of Object.keys(COMP_DEFAULTS)) {
        const value = Number(effective[key]);
        if (Number.isFinite(value)) state.comp[key] = value;
      }
    }
    const compOn = effective.enabled;
    $("compDevice").classList.toggle("off", !compOn);
    $("compPower").classList.toggle("on", compOn);
    setAttr($("compPower"), "aria-pressed", String(compOn));
    syncCompScopeUi(effective);
    const dynamics = state.snapshot?.dynamics || [];
    fillSelect($("compPreset"), [["custom", "Custom"], ...dynamics.map((preset) => [preset.id, preset.label])], presetForDynamics(dynamics));
    fillSelect($("compAuto"), [["off", "Off"], ...(state.snapshot?.auto_modes || []).map((mode) => [mode.id, mode.label])], effective.auto || "off");
    syncKnobs();
  }

  function presetForDynamics(dynamics) {
    for (const preset of dynamics) {
      if (["threshold", "attack", "release", "punch"].every((key) => Math.abs(Number(preset[key]) - Number(state.comp[key] ?? COMP_DEFAULTS[key])) < 0.001)) {
        return preset.id;
      }
    }
    return "custom";
  }

  function knobText(key, value) {
    if (key === "threshold") return `${Math.round(value)} dB`;
    if (key === "punch") return `${Number(value).toFixed(1)}×`;
    if (key === "attack") return `${Math.round(value)} ms`;
    return `${Math.round(value)} ms`;
  }

  function syncKnobs() {
    document.querySelectorAll(".knob[data-knob]").forEach((knob) => {
      const key = knob.dataset.knob;
      const min = Number(knob.dataset.min);
      const max = Number(knob.dataset.max);
      const value = clamp(Number(state.comp[key] ?? COMP_DEFAULTS[key]), min, max);
      const turn = (value - min) / (max - min);
      const nextTurn = String(clamp(turn, 0, 1));
      if (knob.style.getPropertyValue("--turn") !== nextTurn) knob.style.setProperty("--turn", nextTurn);
      if (knob.dataset.value !== String(value)) knob.dataset.value = String(value);
      setAttr(knob, "aria-valuenow", String(value));
      const text = knobText(key, value);
      setAttr(knob, "aria-valuetext", text);
      const output = knob.querySelector("output");
      if (output) setText(output, text);
    });
  }

  let knobDrag = null;
  function startKnob(event, key, node) {
    const min = Number(node.dataset.min);
    const max = Number(node.dataset.max);
    knobDrag = {
      key,
      node,
      startY: event.clientY,
      startValue: clamp(Number(state.comp[key] ?? COMP_DEFAULTS[key]), min, max),
      min,
      max,
    };
    event.preventDefault();
  }

  function moveKnob(event) {
    if (!knobDrag) return;
    const { key, node, startY, startValue, min, max } = knobDrag;
    const fine = event.shiftKey ? 0.2 : 1;
    const span = max - min;
    const value = clamp(startValue + ((startY - event.clientY) / 120) * span * fine, min, max);
    setCompValue(key, value);
  }

  function setCompValue(key, value) {
    const def = COMP_DEFAULTS[key] ?? 0;
    state.comp[key] = key === "threshold" || key === "attack" || key === "release"
      ? Math.round(value)
      : round1(value);
    syncKnobs();
  }

  // --- comp save capture (Stage 6.1) ---
  // A debounced save captures its target at schedule time: scope, group
  // name and the complete values. The callback writes exactly there,
  // wherever the user has navigated by the time it fires. Immediate
  // group writes (power/auto) and Inherit global cancel a pending save
  // for the same group first, so a stale timer can never recreate an
  // override that was just removed or overwrite a fresher write.
  let compTimer = 0;
  let compPending = null;

  function captureCompSave() {
    if (state.compScope === "group") {
      const name = compGroupName();
      if (name) {
        const effective = compEffective();
        return {
          scope: "group",
          group: name,
          dyn: {
            threshold: state.comp.threshold,
            attack: state.comp.attack,
            release: state.comp.release,
            punch: state.comp.punch,
            auto: effective.auto,
            enabled: effective.enabled,
          },
        };
      }
    }
    return {
      scope: "global",
      values: {
        react_threshold: state.comp.threshold,
        react_attack: state.comp.attack,
        react_release: state.comp.release,
        react_punch: state.comp.punch,
      },
    };
  }

  function pendingTargetKey(pending) {
    return pending.scope === "group" ? `group:${pending.group}` : "global";
  }

  function cancelPendingCompSave(groupName = null) {
    if (!compPending) return;
    // A group-specific cancel only ever touches that group's pending
    // save: a GLOBAL pending save (or another group's) must survive.
    if (
      groupName !== null &&
      (compPending.scope !== "group" || compPending.group !== groupName)
    ) {
      return;
    }
    window.clearTimeout(compTimer);
    compPending = null;
  }

  // While a group rename/delete request is in flight, its pending
  // Dynamics save is suspended: taken out of compPending with its timer
  // stopped, so nothing can fire mid-operation. The caller resolves it
  // from the outcome — retargeted on rename success, restored as-is on
  // failure, dropped on delete success, restored on delete failure —
  // by mutating `.group` (rename) and calling restoreSuspendedCompSave.
  function suspendPendingCompGroup(name) {
    if (!compPending || compPending.scope !== "group" || compPending.group !== name) {
      return null;
    }
    window.clearTimeout(compTimer);
    const suspended = compPending;
    compPending = null;
    return suspended;
  }

  // After a failed lifecycle request the outcome can be ambiguous (the
  // server may have applied it before the response was lost). Decide
  // from the server's current group list: a renamed group resolves to
  // the new name, a vanished group discards the save, anything else
  // keeps the original target. Unknown list (null) keeps the target.
  function resolveSuspendedAfterFailure(suspended, groupNames, newName = null) {
    if (!suspended) return null;
    if (!Array.isArray(groupNames)) return suspended;
    if (
      newName &&
      groupNames.includes(newName) &&
      !groupNames.includes(suspended.group)
    ) {
      suspended.group = newName;
      return suspended;
    }
    if (!groupNames.includes(suspended.group)) return null;
    return suspended;
  }

  async function reconciledSuspendedSave(suspended, newName = null) {
    if (!suspended) return null;
    let groupNames = null;
    try {
      const response = await fetch("/api/state", { cache: "no-store" });
      const fresh = await response.json();
      groupNames = fresh?.config?.groups ? Object.keys(fresh.config.groups) : null;
    } catch {
      groupNames = null;
    }
    return resolveSuspendedAfterFailure(suspended, groupNames, newName);
  }

  function restoreSuspendedCompSave(suspended) {
    if (!suspended) return;
    if (compPending) {
      // A newer save for the same target supersedes the suspended one;
      // a different target's pending save is flushed first (disjoint
      // payloads, so their relative order cannot lose either write).
      if (pendingTargetKey(compPending) === pendingTargetKey(suspended)) return;
      flushCompPending();
    }
    compPending = suspended;
    window.clearTimeout(compTimer);
    compTimer = window.setTimeout(flushCompPending, 320);
  }

  function flushCompPending() {
    window.clearTimeout(compTimer);
    const pending = compPending;
    compPending = null;
    if (!pending) return;
    if (pending.scope === "group") {
      action("/api/mix", { groups: { [pending.group]: { dyn: pending.dyn } } }, null);
    } else {
      action("/api/config", pending.values, null);
    }
  }

  function saveComp() {
    const captured = captureCompSave();
    // Same target: coalesce into the pending debounce. Different
    // target: flush the previous captured write first, so navigating
    // between contexts within 320 ms never discards an earlier edit.
    if (compPending && pendingTargetKey(compPending) !== pendingTargetKey(captured)) {
      flushCompPending();
    }
    compPending = captured;
    window.clearTimeout(compTimer);
    compTimer = window.setTimeout(flushCompPending, 320);
  }

  function saveGroupDyn(patch = {}) {
    const name = compGroupName();
    if (!name) return;
    const pending =
      compPending && compPending.scope === "group" && compPending.group === name
        ? compPending.dyn
        : null;
    const effective = compEffective();
    const base = pending || {
      threshold: state.comp.threshold,
      attack: state.comp.attack,
      release: state.comp.release,
      punch: state.comp.punch,
      auto: effective.auto,
      enabled: effective.enabled,
    };
    cancelPendingCompSave(name);
    action("/api/mix", { groups: { [name]: { dyn: { ...base, ...patch } } } }, null);
  }
  // --- end comp save capture ---

  function pulseLevel(db, threshold, ceiling, punch) {
    const low = threshold;
    const high = Math.max(low + 12, ceiling);
    const value = clamp((db - low) / (high - low), 0, 1);
    return Math.pow(value, 1 / Math.max(1, punch));
  }

  function drawScope() {
    const canvas = $("dynCanvas");
    if (!canvas) return;
    const prepared = prepareCanvas(canvas);
    if (!prepared) return;
    const { ctx, width, height } = prepared;
    const on = compEffective().enabled;
    const meter = state.meter;
    const ceiling = Number(meter.ceiling) || -6;
    const db = Number.isFinite(meter.db) ? meter.db : -60;
    ctx.strokeStyle = "#232325";
    for (let index = 1; index < 6; index += 1) {
      const x = (index / 6) * width;
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, height);
      ctx.stroke();
    }
    for (let index = 1; index < 4; index += 1) {
      const y = (index / 4) * height;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
      ctx.stroke();
    }
    ctx.beginPath();
    for (let index = 0; index <= 120; index += 1) {
      const input = -36 + (index / 120) * 36;
      const level = on ? pulseLevel(input, state.comp.threshold, ceiling, state.comp.punch) : clamp((input + 36) / 36, 0, 1);
      const x = (index / 120) * width;
      const y = height - level * height;
      if (index === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.strokeStyle = on ? "#2dd4bf" : "#5a5a5e";
    ctx.lineWidth = 1.4;
    ctx.stroke();
    ctx.lineWidth = 1;
    if (on) {
      const x = ((clamp(state.comp.threshold, -36, 0) + 36) / 36) * width;
      ctx.strokeStyle = "rgba(252,190,17,.5)";
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, height);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    if (Number.isFinite(meter.db)) {
      const light = on ? pulseLevel(meter.db, state.comp.threshold, ceiling, state.comp.punch) : clamp((meter.db + 36) / 36, 0, 1);
      const x = ((clamp(meter.db, -36, 0) + 36) / 36) * width;
      const y = height - light * height;
      ctx.beginPath();
      ctx.arc(x, y, 3, 0, Math.PI * 2);
      ctx.fillStyle = "#e9e7e2";
      ctx.fill();
      const lightText = `LIGHT ${Math.round(light * 100)} %`;
      if ($("driveVal").textContent !== lightText) $("driveVal").textContent = lightText;
      const lightClass = `light${light > 0.78 ? " hot" : light > 0.45 ? " warm" : ""}`;
      if ($("driveVal").className !== lightClass) $("driveVal").className = lightClass;
    }
  }

  function updateDynamicsReadout() {
    const meter = state.meter;
    if (Number.isFinite(meter.db)) {
      setText($("dbVal"), `${minus(meter.db.toFixed(1))} dB`);
    } else {
      setText($("dbVal"), `${MINUS}∞ dB`);
      setText($("driveVal"), "LIGHT 0 %");
    }
    const selected = document.querySelector('.knob[data-knob="threshold"] .live');
    if (selected && Number.isFinite(meter.db)) {
      const turn = clamp((meter.db + 36) / 36, 0, 1);
      const angle = `${-135 + turn * 270}deg`;
      if (selected.style.getPropertyValue("--live-angle") !== angle) selected.style.setProperty("--live-angle", angle);
    }
  }

  // -------------------------------------------------------------- mapper

  function renderMapper() {
    const lamps = state.snapshot?.lamps || [];
    const bands = eqBands();
    const grid = $("mapGrid");
    if (!lamps.length) {
      if (RENDER_KEYS.get(grid) !== "empty") {
        grid.style.gridTemplateColumns = "1fr";
        grid.innerHTML = '<div class="map-cell">No bulbs mapped — scan the network and enable a light.</div>';
        RENDER_KEYS.set(grid, "empty");
      }
      setText($("mapAssign"), `${bands.length} bands · 0 bulbs · auto`);
      return;
    }
    // Key first, like renderChannels: an unchanged grid never pays for
    // the detached cell build below.
    const key = JSON.stringify({
      bands: bands.map((band) => band.freq),
      lamps: lamps.map((lamp) => [lamp.ip, lamp.name || lamp.ip]),
      active: Boolean(config().react_active_bands),
    });
    if (!sameRender(grid, key)) {
    const cells = [];
    const corner = document.createElement("div");
    corner.className = "map-cell corner";
    corner.title = "Filled dot: band assigned to the bulb · outline: unused band";
    corner.innerHTML = '<span class="corner-title">BAND → BULB</span><span class="map-legend"><i class="dot solid"></i>assigned</span><span class="map-legend"><i class="dot empty"></i>unused</span>';
    cells.push(corner);
    bands.forEach((band, index) => {
      const cell = document.createElement("div");
      cell.className = "map-cell freq";
      cell.title = `Band ${index + 1} · ${fmtFreq(band.freq)} Hz`;
      cell.innerHTML = `<small>${index + 1}</small><span class="map-freq">${esc(fmtFreq(band.freq))}</span>`;
      cells.push(cell);
    });
    const total = lamps.length;
    lamps.forEach((lamp, lampIndex) => {
      const label = lamp.name || lamp.ip;
      const name = document.createElement("div");
      name.className = "map-cell name";
      name.dataset.mapLamp = String(lampIndex);
      name.style.setProperty("--c", "#2dd4bf");
      name.innerHTML = `<span class="dot" data-c="${colorOf(lightByIp(lamp.ip))}"></span><span class="map-name">${esc(label)}</span>`;
      cells.push(name);
      const start = total ? Math.floor((lampIndex * bands.length) / total) : 0;
      const end = total ? Math.max(start + 1, Math.floor(((lampIndex + 1) * bands.length) / total)) : bands.length;
      const assigned = end - start;
      name.title = `${label} — ${assigned} of ${bands.length} bands assigned`;
      bands.forEach((band, bandIndex) => {
        const cell = document.createElement("div");
        const hit = bandIndex >= start && bandIndex < end;
        cell.className = "map-cell" + (hit ? " hit" : "");
        cell.dataset.c = colorOf(lightByIp(lamp.ip)) || band.color;
        cell.style.setProperty("--c", cell.dataset.c);
        cell.dataset.mapLamp = String(lampIndex);
        cell.dataset.mapBand = String(bandIndex);
        cell.title = hit
          ? `Band ${bandIndex + 1} · ${fmtFreq(band.freq)} Hz → ${label}`
          : `Band ${bandIndex + 1} · ${fmtFreq(band.freq)} Hz — not assigned to ${label}`;
        cell.setAttribute("aria-label", `Band ${bandIndex + 1} ${fmtFreq(band.freq)} Hz to ${label}: ${hit ? "assigned" : "not assigned"}`);
        cells.push(cell);
      });
    });
    if (mountNodes(grid, cells, key)) {
      grid.style.gridTemplateColumns = `minmax(56px, 4.3fr) repeat(${Math.max(1, bands.length)}, minmax(0, 1fr))`;
      paintColors(grid);
    }
    }
    syncMapperColors();
    setText($("mapAssign"), `${bands.length} bands · ${lamps.length} bulbs · ${config().react_active_bands ? "active" : "auto"}`);
  }

  function syncMapperColors() {
    const lamps = state.snapshot?.lamps || [];
    const bands = eqBands();
    const grid = $("mapGrid");
    grid.querySelectorAll(".map-cell.name[data-map-lamp]").forEach((cell) => {
      const lamp = lamps[Number(cell.dataset.mapLamp)];
      if (!lamp) return;
      setColor(cell.querySelector(".dot"), colorOf(lightByIp(lamp.ip)));
    });
    grid.querySelectorAll(".map-cell[data-map-band]").forEach((cell) => {
      const lamp = lamps[Number(cell.dataset.mapLamp)];
      const band = bands[Number(cell.dataset.mapBand)];
      if (!band) return;
      setColor(cell, (lamp && colorOf(lightByIp(lamp.ip))) || band.color);
    });
  }

  const mapperCellCache = { sig: null, cells: [] };
  function updateMapper() {
    const grid = $("mapGrid");
    const sig = grid ? RENDER_KEYS.get(grid) : null;
    if (!grid || mapperCellCache.sig !== sig) {
      mapperCellCache.sig = sig;
      mapperCellCache.cells = [];
      if (grid) {
        grid.querySelectorAll("[data-map-band]").forEach((cell) => {
          if (cell.classList.contains("hit")) mapperCellCache.cells.push([cell, Number(cell.dataset.mapBand)]);
        });
      }
    }
    const levels = state.meter.bands || [];
    mapperCellCache.cells.forEach(([cell, index]) => {
      const level = Number(levels[index]);
      const normalized = Number.isFinite(level) ? clamp((level + 60) / 60, 0, 1) : 0.1;
      const next = normalized.toFixed(3);
      if (cell.style.getPropertyValue("--a") !== next) cell.style.setProperty("--a", next);
    });
  }

  // ---------------------------------------------------------- input analyser

  function renderSpec() {
    const root = $("specBars");
    if (!root) return;
    const bands = eqBands();
    const html = bands.map((band, index) => `<div class="spec-bar" data-c="${esc(band.color || PALETTE[index % PALETTE.length])}">
      <div class="spec-well"><i data-spec-index="${index}"></i></div>
      <span>${esc(fmtFreq(band.freq))}</span>
    </div>`).join("");
    const key = JSON.stringify(bands.map((band, index) => [band.freq, band.color || PALETTE[index % PALETTE.length]]));
    if (mountHTML(root, html, key)) {
      paintColors(root);
      updateSpec();
    }
    const strip = $("transportBands");
    if (strip) {
      const stripHtml = bands.map((band, index) => `<i data-tband-index="${index}" data-c="${esc(band.color || PALETTE[index % PALETTE.length])}"></i>`).join("");
      if (mountHTML(strip, stripHtml, key)) {
        paintColors(strip);
        updateSpec();
      }
    }
  }

  const specNodeCache = { sig: null, spec: [], tband: [] };
  function updateSpec() {
    const specRoot = $("specBars");
    const tbandRoot = $("transportBands");
    const sig = `${RENDER_KEYS.get(specRoot) || ""}|${RENDER_KEYS.get(tbandRoot) || ""}`;
    if (specNodeCache.sig !== sig) {
      specNodeCache.sig = sig;
      specNodeCache.spec = [];
      specNodeCache.tband = [];
      if (specRoot) {
        specRoot.querySelectorAll("[data-spec-index]").forEach((bar) => {
          specNodeCache.spec[Number(bar.dataset.specIndex)] = bar;
        });
      }
      if (tbandRoot) {
        tbandRoot.querySelectorAll("[data-tband-index]").forEach((bar) => {
          specNodeCache.tband[Number(bar.dataset.tbandIndex)] = bar;
        });
      }
    }
    const levels = state.meter.bands || [];
    // The transport bars live in the top bar and update in every view;
    // the analyser card and its stats only write while Mixer is shown.
    const inMixer = shellTab === "mixer";
    if (inMixer) {
      specNodeCache.spec.forEach((bar, index) => {
        if (!bar) return;
        const level = Number(levels[index]);
        const height = Number.isFinite(level) ? clamp((level + 60) / 60, 0.02, 1) * 100 : 2;
        const next = `${height.toFixed(1)}%`;
        if (bar.style.height !== next) bar.style.height = next;
      });
    }
    specNodeCache.tband.forEach((bar, index) => {
      if (!bar) return;
      const level = Number(levels[index]);
      const height = Number.isFinite(level) ? clamp((level + 60) / 60, 0.05, 1) * 100 : 4;
      const next = `${height.toFixed(0)}%`;
      if (bar.style.height !== next) bar.style.height = next;
    });
    if (!inMixer) return;
    const meter = state.meter;
    setText($("inRms"), Number.isFinite(meter.rms) ? minus(meter.rms.toFixed(1)) : "—");
    setText($("inPeak"), Number.isFinite(meter.peak) ? minus(meter.peak.toFixed(1)) : "—");
    setText($("inCrest"), Number.isFinite(meter.peak) && Number.isFinite(meter.rms) ? round1(meter.peak - meter.rms) : "—");
    const res = state.snapshot?.resources || {};
    setText($("inRate"), Number.isFinite(res.capture_fps) ? `${round1(res.capture_fps)} fps` : "—");
    setText($("inChannels"), res.capture_w && res.capture_h ? `${res.capture_w}×${res.capture_h}` : "—");
  }

  function renderLog(force = false) {
    const view = $("logView");
    if (!view) return;
    if (!force && $("logEditor").classList.contains("hidden")) return;
    const lines = state.snapshot?.session?.log || [];
    const text = lines.join("\n") || (state.snapshot?.session?.running ? "Starting…" : "No activity yet.");
    if (view.textContent !== text) {
      view.textContent = text;
      view.scrollTop = view.scrollHeight;
    }
  }

  const meterNodeCache = { sig: null, byIp: new Map(), byGroup: new Map() };
  function updateMeters() {
    const root = $("channelList");
    const sig = root ? RENDER_KEYS.get(root) : null;
    if (!root || meterNodeCache.sig !== sig) {
      meterNodeCache.sig = sig;
      meterNodeCache.byIp = new Map();
      meterNodeCache.byGroup = new Map();
      if (root) {
        root.querySelectorAll("[data-meter-ip]").forEach((bar) => {
          const list = meterNodeCache.byIp.get(bar.dataset.meterIp) || [];
          list.push(bar);
          meterNodeCache.byIp.set(bar.dataset.meterIp, list);
        });
        root.querySelectorAll("[data-group-meter]").forEach((bar) => {
          const list = meterNodeCache.byGroup.get(bar.dataset.groupMeter) || [];
          list.push(bar);
          meterNodeCache.byGroup.set(bar.dataset.groupMeter, list);
        });
      }
    }
    const level = Number.isFinite(state.meter.db) ? clamp((state.meter.db + 60) / 60, 0, 1) : 0;
    lights().forEach((light) => {
      const height = light.online ? Math.max(6, level * 100) : 0;
      const next = `${height.toFixed(1)}%`;
      (meterNodeCache.byIp.get(light.ip) || []).forEach((bar) => {
        if (bar.style.height !== next) bar.style.height = next;
      });
    });
    for (const group of uiGroups()) {
      const audible = groupAudible(group.name);
      const members = group.ips.map((ip) => lightByIp(ip)).filter(Boolean);
      const average = members.length
        ? members.reduce((sum, light) => sum + Number(light.dimming || 0), 0) / members.length
        : 0;
      const next = `${audible ? clamp(average, 0, 100) : 0}%`;
      (meterNodeCache.byGroup.get(group.name) || []).forEach((bar) => {
        if (bar.style.height !== next) bar.style.height = next;
      });
    }
  }

  // -------------------------------------------------------------- activity

  function pushPerf() {
    const res = state.snapshot?.resources;
    if (!res || !Number.isFinite(res.at)) return;
    if (state.perfAt === res.at) return;
    state.perfAt = res.at;
    state.perf.push({
      at: res.at,
      mpv: Number.isFinite(res.cpu_mpv) ? res.cpu_mpv : null,
      wiz: Number.isFinite(res.cpu_wiz) ? res.cpu_wiz : (Number.isFinite(res.cpu) ? res.cpu : null),
      ram: Number.isFinite(res.ram_mb) ? res.ram_mb : null,
      udp: Number.isFinite(res.udp_kbps) ? res.udp_kbps : null,
    });
    const cutoff = Date.now() / 1000 - 75;
    state.perf = state.perf.filter((sample) => sample.at >= cutoff).slice(-150);
    setText($("perfMpv"), Number.isFinite(res.cpu_mpv) ? `${round1(res.cpu_mpv)}%` : "—");
    setText($("perfPanel"), Number.isFinite(res.cpu_wiz) ? `${round1(res.cpu_wiz)}%` : "—");
    setText($("perfRam"), Number.isFinite(res.ram_mb) ? `${Math.round(res.ram_mb)}` : "—");
    setText($("perfUdp"), Number.isFinite(res.udp_kbps) ? `${round1(res.udp_kbps)}` : "—");
    setText($("activityNote"), state.snapshot?.session?.running ? "live" : "idle");
  }

  function drawPerf() {
    const canvas = $("perfCanvas");
    if (!canvas) return;
    const prepared = prepareCanvas(canvas);
    if (!prepared) return;
    const { ctx, width, height } = prepared;
    const samples = state.perf;
    const laneHeight = height / 3;
    const lanes = [
      { key: "cpu", series: [["mpv", "#e08c82"], ["wiz", "#9fcf9f"]], floor: 0.5 },
      { key: "ram", series: [["ram", "#fcbe11"]], floor: 1 },
      { key: "udp", series: [["udp", "#b9a0d8"]], floor: 0.1 },
    ];
    lanes.forEach((lane, laneIndex) => {
      const top = laneIndex * laneHeight;
      ctx.strokeStyle = "#1f1f22";
      ctx.beginPath();
      ctx.moveTo(0, top);
      ctx.lineTo(width, top);
      ctx.stroke();
      if (!samples.length) return;
      for (const [key, color] of lane.series) {
        const values = samples.map((sample) => Number.isFinite(sample[key]) ? sample[key] : null);
        const max = Math.max(lane.floor, ...values.filter((value) => value !== null)) * 1.15;
        ctx.beginPath();
        let started = false;
        values.forEach((value, index) => {
          if (value === null) return;
          const x = (index / Math.max(1, samples.length - 1)) * width;
          const y = top + laneHeight - clamp(value / max, 0, 1) * (laneHeight - 6) - 3;
          if (!started) {
            ctx.moveTo(x, y);
            started = true;
          } else {
            ctx.lineTo(x, y);
          }
        });
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.2;
        ctx.stroke();
        ctx.lineWidth = 1;
      }
    });
  }

  // ------------------------------------------------------------- bindings

  function on(id, event, handler, options) {
    const node = $(id);
    if (node) node.addEventListener(event, handler, options);
  }

  function patchConfig(patch, message) {
    return action("/api/config", patch, message || null);
  }

  function selectIp(ip) {
    const light = lightByIp(ip);
    if (!light) return;
    state.selectedIp = light.ip;
    state.control.target = light.ip;
    renderBrowserLights();
    renderControl();
    renderTrackPopover();
    renderChannels();
    renderSessionBoard();
    renderShaper();
    if (shellTab === "rooms") renderStageSummary();
  }

  function openTrackPopover(ip) {
    const light = lightByIp(ip);
    if (!light) return;
    const active = document.activeElement;
    popoverReturnFocus = active?.closest?.("[data-track-menu]")?.dataset.trackMenu === light.ip ? active : null;
    state.popoverIp = light.ip;
    state.selectedIp = light.ip;
    state.control.target = light.ip;
    renderBrowserLights();
    renderTrackPopover();
    renderChannels();
    renderSessionBoard();
    renderShaper();
    if (shellTab === "rooms") renderStageSummary();
    $("trackPopoverClose").focus();
  }

  function closeTrackPopover(restoreFocus = true) {
    if (!state.popoverIp) return;
    const ip = state.popoverIp;
    state.popoverIp = null;
    $("trackPopover").classList.add("hidden");
    renderBrowserLights();
    const stored = popoverReturnFocus;
    popoverReturnFocus = null;
    if (!restoreFocus) return;
    const back = stored && stored.dataset?.trackMenu === ip && document.contains(stored)
      ? stored
      : document.querySelector(`[data-track-menu="${CSS.escape(ip)}"]`);
    if (back) back.focus({ preventScroll: true });
    else document.querySelector('.shell-tabs button[aria-selected="true"]')?.focus();
  }

  function openBrowserTab(tab, focus) {
    document.querySelectorAll(".browser-tabs button").forEach((button) => {
      const active = button.dataset.tab === tab;
      button.classList.toggle("active", active);
      setAttr(button, "aria-selected", String(active));
      button.tabIndex = active ? 0 : -1;
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.dataset.panel === tab);
    });
    const browser = $("browser");
    if (focus) {
      const active = browser.querySelector('.browser-tabs button[aria-selected="true"]');
      if (active) active.focus();
    }
  }

  function toggleGroupCollapsed(name) {
    const ui = groupUi(name);
    ui.collapsed = !ui.collapsed;
    saveJson(GROUP_UI_KEY, state.groupUi);
    renderBrowserLights();
    renderGroupList();
    renderChannels();
    renderSessionBoard();
    renderGroupBus();
  }

  function toggleGroupFlag(name, key) {
    const current = mix();
    if (!current) return null;
    const buses = current.groups || (current.groups = {});
    const bus = buses[name] || (buses[name] = {});
    // Flip the local snapshot first so a second click in the same tick reads
    // the new value; the POST is queued, not dropped.
    bus[key] = !Boolean(bus[key]);
    renderChannels();
    renderSessionBoard();
    return updateMix({ groups: { [name]: { [key]: bus[key] } } }, null);
  }

  function toggleTrackFlag(ip, key) {
    const track = trackByIp(ip);
    if (!track) return null;
    track[key] = !Boolean(track[key]);
    renderChannels();
    renderSessionBoard();
    return updateMix({ tracks: { [ip]: { [key]: track[key] } } }, null);
  }

  async function setAllEnabled(enabled) {
    const map = {};
    for (const light of lights()) map[light.ip] = { enabled };
    if (!Object.keys(map).length) return;
    await action("/api/config", { lights: map }, enabled ? "All bulbs included" : "No bulbs included");
  }

  function bindBrowser() {
    on("search", "input", filterLights);
    on("controlTargetSelect", "change", () => {
      state.control.target = $("controlTargetSelect").value || "all";
      renderControl();
    });
    on("whiteTemp", "input", () => {
      state.control.temp = Number($("whiteTemp").value);
      setText($("whiteTempOut"), `${Math.round(state.control.temp)} K`);
    });
    on("whiteTemp", "change", () => {
      const temp = clamp(Math.round(Number($("whiteTemp").value) || 3000), 2200, 6500);
      state.control.temp = temp;
      sendControl(controlTarget(), { temp }, `White ${temp} K`);
    });
    on("manualColor", "input", () => setText($("manualHex"), $("manualColor").value));
    on("manualColor", "change", () => {
      const value = $("manualColor").value;
      setText($("manualHex"), value);
      sendControl(controlTarget(), { hex: value }, `Color ${value}`);
    });
    on("manualPower", "click", () => {
      const on = !controlTargetLights().some((light) => light.state);
      sendControl(controlTarget(), { power: on }, `${controlTargetName()} ${on ? "on" : "off"}`);
    });
    on("wizScene", "change", renderControl);
    on("wizSpeed", "input", () => {
      state.control.speed = Number($("wizSpeed").value);
      setText($("wizSpeedOut"), String(state.control.speed));
    });
    on("applyWizBtn", "click", () => {
      const scene = Number($("wizScene").value);
      if (!scene) return;
      const speed = clamp(Math.round(Number($("wizSpeed").value) || 100), 20, 200);
      const label = $("wizScene").selectedOptions[0]?.textContent || `scene ${scene}`;
      sendControl(controlTarget(), { scene, speed }, `${label} · speed ${speed}`, $("applyWizBtn"));
    });
    on("enableAllBtn", "click", () => setAllEnabled(true));
    on("enableNoneBtn", "click", () => setAllEnabled(false));
    const tabs = [...document.querySelectorAll(".browser-tabs button")];
    tabs.forEach((button, index) => {
      button.addEventListener("click", () => openBrowserTab(button.dataset.tab));
      button.addEventListener("keydown", (event) => {
        let next = null;
        if (event.key === "ArrowRight") next = (index + 1) % tabs.length;
        else if (event.key === "ArrowLeft") next = (index - 1 + tabs.length) % tabs.length;
        else if (event.key === "Home") next = 0;
        else if (event.key === "End") next = tabs.length - 1;
        else return;
        event.preventDefault();
        openBrowserTab(tabs[next].dataset.tab, true);
      });
    });
    on("lightList", "click", (event) => {
      const rangeMove = event.target.closest("[data-range-move]");
      if (rangeMove) {
        event.stopPropagation();
        return moveRangeLight(
          rangeMove.dataset.rangeMove,
          Number(rangeMove.dataset.rangeDirection),
        );
      }
      const menu = event.target.closest("[data-track-menu]");
      if (menu) {
        event.stopPropagation();
        openTrackPopover(menu.dataset.trackMenu);
        return;
      }
      const power = event.target.closest("[data-power-ip]");
      if (power) {
        event.stopPropagation();
        toggleBulbPower(power.dataset.powerIp);
        return;
      }
      const fold = event.target.closest("[data-group-fold]");
      if (fold) {
        toggleGroupCollapsed(fold.dataset.groupFold);
        return;
      }
      const groupPick = event.target.closest("[data-group-select]");
      if (groupPick) {
        setSelectedGroup(groupPick.dataset.groupSelect);
        renderGroupBus();
        if (shellTab === "rooms") renderStageSummary();
        return;
      }
      const pick = event.target.closest("[data-select-ip]");
      if (pick) {
        selectIp(pick.dataset.selectIp);
        return;
      }
      const row = event.target.closest(".light-row");
      if (row) selectIp(row.dataset.ip);
    });
    document.querySelectorAll("[data-light-filter]").forEach((button) => {
      button.addEventListener("click", () => {
        state.lightFilter = button.dataset.lightFilter || "all";
        filterLights();
      });
    });
    on("groupList", "click", (event) => {
      const fold = event.target.closest("[data-group-fold]");
      if (fold) return toggleGroupCollapsed(fold.dataset.groupFold);
      const edit = event.target.closest("[data-group-edit]");
      if (edit && edit.tagName === "BUTTON") return groupEdit(edit.dataset.groupEdit);
      const power = event.target.closest("[data-group-power]");
      if (power) return setGroupPower(power.dataset.groupPower, !groupUi(power.dataset.groupPower).on);
      const solo = event.target.closest("[data-group-solo]");
      if (solo) return toggleGroupFlag(solo.dataset.groupSolo, "solo");
      const mute = event.target.closest("[data-group-mute]");
      if (mute) return toggleGroupFlag(mute.dataset.groupMute, "mute");
      const bulb = event.target.closest("[data-select-ip]");
      if (bulb) return selectIp(bulb.dataset.selectIp);
      const card = event.target.closest("[data-group-select]");
      if (card) {
        setSelectedGroup(card.dataset.groupSelect);
        renderGroupList();
        renderGroupBus();
        if (shellTab === "rooms") renderStageSummary();
      }
    });
    on("deviceList", "click", (event) => {
      const jump = event.target.closest("[data-device-jump]");
      if (!jump) return;
      const index = chainDevices().indexOf(jump.dataset.deviceJump);
      if (index >= 0) jumpDevice(index);
    });
    on("hardwareList", "click", (event) => {
      const row = event.target.closest("[data-track-menu]");
      if (row) openTrackPopover(row.dataset.trackMenu);
    });
    on("newGroupBtn", "click", () => groupEdit(null));
    on("groupColors", "click", (event) => {
      const button = event.target.closest("[data-group-color]");
      if (!button || !state.dialogs.group) return;
      state.dialogs.group.color = button.dataset.groupColor;
      $("groupColors").querySelectorAll("button").forEach((item) => item.classList.toggle("on", item === button));
    });
    on("groupSave", "click", saveGroupEditor);
    on("groupCancel", "click", closeGroupEditor);
    on("groupDelete", "click", () => {
      if (state.dialogs.group?.previous) deleteGroup(state.dialogs.group.previous);
    });
    on("groupName", "keydown", (event) => {
      if (event.key === "Enter") saveGroupEditor();
    });
    on("scanBtn", "click", async () => {
      const button = $("scanBtn");
      button.disabled = true;
      button.textContent = "…";
      const data = await action("/api/scan", {}, null);
      button.disabled = false;
      button.textContent = "Scan";
      if (data) {
        const found = data.lights.filter((light) => light.online).length;
        toast(`Scan finished · ${found} ${found === 1 ? "bulb" : "bulbs"} reachable`);
      }
    });
  }

  function bindScenes() {
    on("captureSceneBtn", "click", sceneEditor);
    on("sceneCancel", "click", () => hideDialog("sceneEditor"));
    on("sceneSave", "click", saveScene);
    on("sceneName", "keydown", (event) => {
      if (event.key === "Enter") saveScene();
    });
    on("stopScenes", "click", () => stopClips("all"));
    on("sceneCards", "click", (event) => {
      const sceneStop = event.target.closest("[data-scene-stop]");
      if (sceneStop) {
        const name = sceneStop.dataset.sceneStop;
        tracks().filter((t) => t.hold && t.clip === name).forEach((t) => stopClips(t.ip));
        return undefined;
      }
      const remove = event.target.closest("[data-scene-delete]");
      if (remove) return deleteScene(remove.dataset.sceneDelete);
      const clip = event.target.closest("[data-scene-apply]");
      if (clip) return applyScene(clip.dataset.sceneApply, clip.dataset.sceneTarget || "all");
      return undefined;
    });
    on("sceneBoard", "click", (event) => {
      const stop = event.target.closest("[data-stop-target]");
      if (stop) return stopClips(stop.dataset.stopTarget);
      const remove = event.target.closest("[data-scene-delete]");
      if (remove) return deleteScene(remove.dataset.sceneDelete);
      const clip = event.target.closest("[data-scene-apply]");
      if (clip) return applyScene(clip.dataset.sceneApply, clip.dataset.sceneTarget || "all");
    });
  }

  function bindColors() {
    on("addColorBtn", "click", async () => {
      const value = window.prompt("Hex color to save, for example #ff8800");
      if (!value) return;
      await action("/api/color", { hex: value.trim() }, "Color saved");
    });
    on("manualColors", "click", async (event) => {
      const chip = event.target.closest("[data-manual-color]");
      if (!chip) return;
      await sendControl(controlTarget(), { hex: chip.dataset.manualColor }, `Color ${chip.dataset.manualColor}`);
    });
    on("palette", "click", (event) => {
      const chip = event.target.closest("[data-palette]");
      if (!chip) return;
      const key = event.altKey ? "react_color_b" : "react_color_a";
      patchConfig({ [key]: chip.dataset.palette }, `${event.altKey ? "B" : "A"} color ${chip.dataset.palette}`);
    });
    on("palette", "keydown", (event) => {
      if (!event.altKey || event.key !== "Enter") return;
      const chip = event.target.closest("[data-palette]");
      if (!chip) return;
      event.preventDefault();
      patchConfig({ react_color_b: chip.dataset.palette }, `B color ${chip.dataset.palette}`);
    });
    // Each gradient stop owns one index: editing stop 3 writes a copy of the
    // list with only that position replaced, so the other seven never move.
    on("palette", "change", (event) => {
      const stop = event.target.closest("[data-range-stop]");
      if (!stop) return;
      const index = Number(stop.dataset.rangeStop);
      const colors = rangeColors();
      colors[index] = String(stop.value || "").toLowerCase();
      patchConfig({ react_color_range: colors }, `Range stop ${index + 1}`);
    });
  }

  function bindTransport() {
    // T1: one orb toggle drives the same start/stop endpoints the old
    // pill buttons used. No button arg: action() would replace the
    // orb's inner markup while in flight.
    on("playBtn", "click", () => {
      const running = Boolean(state.snapshot?.session?.running);
      return action(running ? "/api/stop" : "/api/start", {}, running ? "Ambilight stopped" : "Ambilight started");
    });
    on("installBtn", "click", async () => {
      const data = await action("/api/install-script", {}, null, $("installBtn"));
      if (data) toast(data.message || "Lua script installed — restart mpv");
    });
    on("quitBtn", "click", async () => {
      if (!window.confirm("Close the panel and stop the sync?")) return;
      try {
        await api("/api/quit");
      } catch (_) {
        /* server may close before answering */
      }
      state.closed = true;
      $("offlineBanner").textContent = "Panel closed. You can close this tab.";
      $("offlineBanner").classList.remove("hidden");
    });
    on("identify", "click", async () => {
      const light = selectedLight();
      if (!light) return;
      await action("/api/identify", { ip: light.ip }, "Flashing the bulb…", $("identify"));
    });
  }

  function bindLook() {
    on("setupBtn", "click", setupEditor);
    on("setupCancel", "click", () => hideDialog("setupEditor"));
    on("setupSave", "click", saveSetup);
    on("setupTarget", "input", () => setText($("setupTargetOut"), $("setupTarget").value));
    on("setupFps", "input", () => setText($("setupFpsOut"), $("setupFps").value));
    on("modeSelect", "change", () => patchConfig({ mode: $("modeSelect").value }));
    on("pickMediaBtn", "click", async () => {
      try {
        const result = await api("/api/pick-file");
        if (!result.path) return;
        $("mediaInput").value = result.path;
        await patchConfig({ media: result.path, mode: "launch" }, "Video chosen");
      } catch (error) {
        toast(error.message, true);
      }
    });
    on("mediaInput", "change", () => patchConfig({ media: $("mediaInput").value.trim() }));
    on("reactionSelect", "change", () => patchConfig({ react: $("reactionSelect").value }));
    on("strength", "input", () => { $("strengthOut").textContent = $("strength").value; setFill($("strength"), Number($("strength").value) || 0); });
    on("strength", "change", () => patchConfig({ react_amount: Number($("strength").value) / 100 }));
    on("autoLux", "click", () => patchConfig({ auto_lux: !config().auto_lux }));
    on("colorMode", "change", () => patchConfig({ react_color_mode: $("colorMode").value }));
    on("whiteLeds", "click", () => patchConfig({ white_leds: !config().white_leds }));
    on("sampling", "change", () => patchConfig({ sampling: $("sampling").value }));
    on("styleSelect", "change", () => patchConfig({ style: $("styleSelect").value }));
    on("brightness", "input", () => { $("brightnessVal").textContent = $("brightness").value; setAttr($("brightness"), "aria-valuetext", `${$("brightness").value}%`); setFill($("brightness"), Number($("brightness").value) || 0); });
    on("brightness", "change", () => patchConfig({ brightness: Number($("brightness").value) }));
    on("vibrance", "input", () => { $("vibranceVal").textContent = `${(Number($("vibrance").value) / 10).toFixed(1)}×`; setAttr($("vibrance"), "aria-valuetext", `${(Number($("vibrance").value) / 10).toFixed(1)}×`); setFill($("vibrance"), ((Number($("vibrance").value) || 10) - 10) * (100 / 30)); });
    on("vibrance", "change", () => patchConfig({ vibrance: Number($("vibrance").value) / 10 }));
    on("dryRun", "click", () => patchConfig({ dry_run: !config().dry_run }));
    // S5b Director + sources: switches patch immediately, the range
    // commits on change (strength pattern), selects on change, and the
    // monitor text commits on change/blur (trimmed, never per keystroke).
    on("directorEnabled", "click", () => patchConfig({ director_enabled: !config().director_enabled }));
    on("directorSensitivity", "input", () => { setText($("directorSensitivityOut"), Number($("directorSensitivity").value).toFixed(1)); setAttr($("directorSensitivity"), "aria-valuetext", Number($("directorSensitivity").value).toFixed(1)); setFill($("directorSensitivity"), Number($("directorSensitivity").value) / 2 * 100); });
    on("directorSensitivity", "change", () => patchConfig({ director_sensitivity: Number($("directorSensitivity").value) }));
    on("directorRate", "change", () => patchConfig({ director_rate_hz: Number($("directorRate").value) }));
    on("directorEffects", "click", () => patchConfig({ director_effects: !(config().director_effects !== false) }));
    on("directorEffectBreathing", "click", () => patchConfig({ director_effect_breathing: !(config().director_effect_breathing !== false) }));
    on("directorEffectCandle", "click", () => patchConfig({ director_effect_candle: !(config().director_effect_candle !== false) }));
    on("directorEffectHeartbeat", "click", () => patchConfig({ director_effect_heartbeat: !(config().director_effect_heartbeat !== false) }));
    on("directorEffectSuspense", "click", () => patchConfig({ director_effect_suspense: !(config().director_effect_suspense !== false) }));
    on("directorEffectBeat", "click", () => patchConfig({ director_effect_beat: !(config().director_effect_beat !== false) }));
    on("directorEffectFlash", "click", () => patchConfig({ director_effect_flash: !(config().director_effect_flash !== false) }));
    on("videoSource", "change", () => patchConfig({ video_source: $("videoSource").value }));
    let lastMonitorSent = null;
    const commitScreenMonitor = () => {
      const value = $("screenMonitor").value.trim();
      if (value === lastMonitorSent) return;
      lastMonitorSent = value;
      patchConfig({ screen_monitor: value });
    };
    on("screenMonitor", "change", commitScreenMonitor);
    on("screenMonitor", "blur", commitScreenMonitor);
    on("screenFps", "change", () => patchConfig({ screen_fps: Number($("screenFps").value) }));
    on("audioSource", "change", () => patchConfig({ audio_source: $("audioSource").value }));
  }

  function bindTrackPopover() {
    on("trackPopoverClose", "click", () => closeTrackPopover());
    on("bulbDim", "input", () => { $("bulbDimOut").value = $("bulbDim").value; });
    on("bulbDim", "change", () => {
      if (!state.popoverIp) return;
      setDirectDim(state.popoverIp, Number($("bulbDim").value));
    });
    on("bulbZone", "change", () => {
      if (!state.popoverIp) return;
      action("/api/light", { ip: state.popoverIp, zone: $("bulbZone").value === "auto" ? "" : $("bulbZone").value }, "Zone saved");
    });
    on("bulbEnabled", "change", () => {
      if (!state.popoverIp) return;
      action("/api/light", { ip: state.popoverIp, enabled: $("bulbEnabled").checked }, $("bulbEnabled").checked ? "Bulb included" : "Bulb excluded");
    });
    on("bulbForget", "click", async () => {
      const light = lightByIp(state.popoverIp);
      if (!light) return;
      if (!window.confirm(`Forget ${light.name || light.ip}? The bulb keeps its current color.`)) return;
      closeTrackPopover();
      await action("/api/light/delete", { ip: light.ip }, `Forgot ${light.name || light.ip}`);
    });
    on("bulbGroupSelect", "change", () => {
      if (!state.popoverIp) return;
      const value = $("bulbGroupSelect").value;
      if (value === "__new__") {
        $("bulbGroupSelect").value = groupOfIp(state.popoverIp)?.name || "";
        groupEdit(null, [state.popoverIp]);
        return;
      }
      assignGroup(state.popoverIp, value);
    });
    on("groupJump", "click", () => openBrowserTab("groups"));
  }

  function bindGroupBus() {
    const group = () => groupByName(state.selectedGroup);
    on("groupBusGain", "input", () => {
      setText($("groupBusGainOut"), $("groupBusGain").value);
      setAttr($("groupBusGain"), "aria-valuetext", `${$("groupBusGain").value}%`);
      setFill($("groupBusGain"), (Number($("groupBusGain").value) || 0) / 2);
    });
    on("groupBusGain", "change", () => {
      const target = group();
      if (!target) return;
      const value = clamp(Math.round(Number($("groupBusGain").value) || 0), 0, 200);
      updateMix({ groups: { [target.name]: { gain: value / 100 } } }, `${target.name} trim ${value}`);
    });
    on("groupBusTint", "input", () => {
      const value = Math.round(Number($("groupBusTint").value) || 0);
      setText($("groupBusTintOut"), `${value > 0 ? "+" : ""}${value}°`);
      setAttr($("groupBusTint"), "aria-valuetext", `${value > 0 ? "+" : ""}${value}°`);
      setFill($("groupBusTint"), ((value + 180) / 360) * 100);
    });
    on("groupBusPower", "click", () => {
      const target = group();
      if (target) setGroupPower(target.name, !groupUi(target.name).on);
    });
    on("groupBusTint", "change", () => {
      const target = group();
      if (!target) return;
      const value = clamp(Math.round(Number($("groupBusTint").value) || 0), -180, 180);
      updateMix({ groups: { [target.name]: { hue: value } } }, `${target.name} tint ${value > 0 ? "+" : ""}${value}°`);
    });
    on("groupBusMute", "click", () => {
      const target = group();
      if (target) toggleGroupFlag(target.name, "mute");
    });
    on("groupBusSolo", "click", () => {
      const target = group();
      if (target) toggleGroupFlag(target.name, "solo");
    });
    on("groupBusEdit", "click", () => {
      const target = group();
      if (target) groupEdit(target.name);
    });
    on("groupBusMembers", "click", (event) => {
      const button = event.target.closest("[data-select-ip]");
      if (button) selectIp(button.dataset.selectIp);
    });
  }

  function holdMessage(light) {
    const running = Boolean(state.snapshot?.session?.running);
    return running
      ? `Holding ${light.name || light.ip}`
      : `Hold saved for ${light.name || light.ip} — it applies when the sync runs`;
  }

  async function holdTrack(ip, hex, dim) {
    const light = lightByIp(ip);
    if (!light) return null;
    return updateMix({
      tracks: { [ip]: { hold: { rgb: hexToRgb(hex), dim: clamp(Math.round(dim), 10, 100) } } },
    }, holdMessage(light));
  }

  async function releaseTrack(ip, message) {
    return updateMix({ tracks: { [ip]: { hold: null } } }, message || "Hold released");
  }

  function bindShaper() {
    const light = () => selectedLight();
    document.querySelectorAll("#shaperMode [data-shaper-mode]").forEach((button) => {
      button.addEventListener("click", async () => {
        const lamp = light();
        if (!lamp) return;
        const mode = button.dataset.shaperMode;
        state.shaperMode = mode;
        if (mode === "follow") {
          if (held(lamp.ip)) await releaseTrack(lamp.ip, `${lamp.name || lamp.ip} follows the source`);
          else renderShaper();
          return;
        }
        if (!held(lamp.ip)) {
          await holdTrack(lamp.ip, colorOf(lamp), Number(lamp.dimming) || 100);
        } else {
          renderShaper();
        }
      });
    });
    const preview = (id, out, format, textFormat = format) => {
      on(id, "input", () => {
        setText($(out), format(Number($(id).value) || 0));
        setAttr($(id), "aria-valuetext", textFormat(Number($(id).value) || 0));
      });
    };
    preview("shaperHue", "shaperHueOut", (value) => `${value > 0 ? "+" : ""}${Math.round(value)}°`);
    preview("shaperSat", "shaperSatOut", (value) => `${(clamp(value, 0, 300) / 100).toFixed(2)}×`, (value) => `${Math.round(clamp(value, 0, 300))}%`);
    preview("shaperLevel", "shaperLevelOut", (value) => `${Math.round(clamp(value, 0, 200))}%`);
    on("shaperHue", "change", () => {
      const lamp = light();
      if (!lamp) return;
      const value = clamp(Math.round(Number($("shaperHue").value) || 0), -180, 180);
      updateMix({ tracks: { [lamp.ip]: { hue: value } } }, `Hue ${value > 0 ? "+" : ""}${value}°`);
    });
    on("shaperSat", "change", () => {
      const lamp = light();
      if (!lamp) return;
      const value = clamp(Number($("shaperSat").value) || 0, 0, 300) / 100;
      updateMix({ tracks: { [lamp.ip]: { sat: value } } }, `Saturation ${value.toFixed(2)}×`);
    });
    on("shaperLevel", "change", () => {
      const lamp = light();
      if (!lamp) return;
      const value = clamp(Number($("shaperLevel").value) || 0, 0, 200) / 100;
      updateMix({ tracks: { [lamp.ip]: { gain: value } } }, `Level ${Math.round(value * 100)}%`);
    });
    on("shaperCapture", "click", () => {
      const lamp = light();
      if (!lamp) return;
      holdTrack(lamp.ip, colorOf(lamp), Number(lamp.dimming) || 100);
    });
    on("shaperRelease", "click", () => {
      const lamp = light();
      if (lamp) releaseTrack(lamp.ip);
    });
    on("shaperPalette", "click", async (event) => {
      const swatch = event.target.closest("[data-shaper-color]");
      if (!swatch) return;
      const hexValue = swatch.dataset.shaperColor;
      if (event.altKey) {
        await action("/api/color", { hex: hexValue, remove: true }, `Removed ${hexValue}`);
        return;
      }
      const lamp = light();
      if (!lamp) return;
      const saved = savedColors().find((item) => item.hex.toLowerCase() === hexValue.toLowerCase());
      holdTrack(lamp.ip, hexValue, Number(saved?.brightness) || Number(lamp.dimming) || 100);
    });
  }

  function bindMixer() {
    const previewGroupDim = (name, value) => {
      document.querySelectorAll(`[data-group-val="${CSS.escape(name)}"]`).forEach((node) => { node.textContent = String(value); });
      document.querySelectorAll(`[data-group-dim="${CSS.escape(name)}"]`).forEach((node) => {
        if (node !== document.activeElement && node.type === "range") node.value = String(value);
        if (node.type === "range") {
          node.setAttribute("aria-valuetext", `${value}%`);
          const fill = `${value}%`;
          if (node.style.getPropertyValue("--fill") !== fill) node.style.setProperty("--fill", fill);
        }
      });
    };
    const onRange = (event) => {
      const input = event.target.closest("[data-group-dim]");
      if (!input) return;
      previewGroupDim(input.dataset.groupDim, Number(input.value));
    };
    document.addEventListener("input", onRange);
    document.addEventListener("change", (event) => {
      const input = event.target.closest("[data-group-dim]");
      if (!input) return;
      setGroupDim(input.dataset.groupDim, Number(input.value));
    });
    document.addEventListener("pointerdown", (event) => {
      if (event.target.closest("[data-group-dim]")) state.rangeDrag = true;
    });
    window.addEventListener("pointerup", () => { state.rangeDrag = false; });

    on("channelList", "click", (event) => {
      const power = event.target.closest("[data-power-ip]");
      if (power) return toggleBulbPower(power.dataset.powerIp);
      const fold = event.target.closest("[data-group-fold]");
      if (fold) return toggleGroupCollapsed(fold.dataset.groupFold);
      const groupPower = event.target.closest("[data-group-power]");
      if (groupPower) {
        const name = groupPower.dataset.groupPower;
        return setGroupPower(name, !groupUi(name).on);
      }
      const solo = event.target.closest("[data-group-solo]");
      if (solo) return toggleGroupFlag(solo.dataset.groupSolo, "solo");
      const mute = event.target.closest("[data-group-mute]");
      if (mute) return toggleGroupFlag(mute.dataset.groupMute, "mute");
      const edit = event.target.closest("[data-group-edit]");
      if (edit) return groupEdit(edit.dataset.groupEdit);
      const bulbSolo = event.target.closest("[data-bulb-solo]");
      if (bulbSolo) {
        return toggleTrackFlag(bulbSolo.dataset.bulbSolo, "solo");
      }
      const bulbMute = event.target.closest("[data-bulb-mute]");
      if (bulbMute) {
        return toggleTrackFlag(bulbMute.dataset.bulbMute, "mute");
      }
      const swatch = event.target.closest("[data-bulb-color]");
      if (swatch) {
        selectIp(swatch.dataset.bulbColor);
        $("manualColor").click();
        return;
      }
      const pick = event.target.closest("[data-select-ip]");
      if (pick) return selectIp(pick.dataset.selectIp);
      const groupPick = event.target.closest("[data-group-select]");
      if (groupPick) {
        setSelectedGroup(groupPick.dataset.groupSelect);
        renderGroupList();
        renderGroupBus();
        renderChannels();
        return undefined;
      }
      const channel = event.target.closest(".channel.child");
      if (channel) selectIp(channel.dataset.ip);
      return undefined;
    });
    // T5 native ranges: input quantizes/mirrors immediately through
    // vfSet (same equality guard + paint as the old vf path). Commits:
    // pointer-origin changes land on release with no debounce (the old
    // vf pointerup timing); keyboard changes keep the 260ms debounce.
    // The shelf trim range also carries data-group-dim, whose
    // preview/commit are the shared document handlers above — hence
    // excluded from the bulb/master delegates below.
    document.addEventListener("pointerdown", (event) => {
      const range = event.target.closest?.(".mixer-range");
      if (!range) return;
      mixerRangeDrag = range;
      range._pointerOrigin = true;
    });
    const clearRangeDrag = () => { mixerRangeDrag = null; };
    window.addEventListener("pointerup", clearRangeDrag);
    window.addEventListener("pointercancel", clearRangeDrag);
    // Shift+arrows were the old vf coarse gesture (x10 step); native
    // ranges have no Shift modifier, so restore it here, clamped.
    const coarseRangeStep = (event) => {
      if (!event.shiftKey) return;
      const range = event.target.closest?.(".mixer-range");
      if (!range) return;
      let dir = 0;
      if (event.key === "ArrowRight" || event.key === "ArrowUp") dir = 1;
      else if (event.key === "ArrowLeft" || event.key === "ArrowDown") dir = -1;
      else return;
      event.preventDefault();
      const step = Number(range.dataset.step) || Number(range.step) || 1;
      const next = clamp(Number(range.value) + dir * step * 10, Number(range.min), Number(range.max));
      vfSet(range, next);
      window.clearTimeout(range.keyTimer);
      range.keyTimer = window.setTimeout(() => commitVf(range), 260);
    };
    on("channelList", "keydown", coarseRangeStep);
    on("masterFader", "keydown", coarseRangeStep);
    on("channelList", "input", (event) => {
      const range = event.target.closest(".mixer-range");
      if (!range || range.dataset.faderGroup) return;
      vfSet(range, Number(range.value), false);
    });
    on("channelList", "change", (event) => {
      const range = event.target.closest(".mixer-range[data-fader-ip]");
      if (!range) return;
      window.clearTimeout(range.keyTimer);
      if (range._pointerOrigin) {
        range._pointerOrigin = false;
        commitVf(range);
        return;
      }
      range.keyTimer = window.setTimeout(() => commitVf(range), 260);
    });
    on("masterFader", "input", (event) => {
      const range = event.target.closest(".mixer-range");
      if (range) vfSet(range, Number(range.value), false);
    });
    on("masterFader", "change", (event) => {
      const range = event.target.closest(".mixer-range");
      if (!range) return;
      window.clearTimeout(range.keyTimer);
      if (range._pointerOrigin) {
        range._pointerOrigin = false;
        commitVf(range);
        return;
      }
      range.keyTimer = window.setTimeout(() => commitVf(range), 260);
    });
    on("masterPower", "click", toggleMasterPower);
    on("masterAll", "click", async () => {
      const data = await updateMix({ master: { gain: 1 } }, "Master reset");
      // The snapshot-diff may skip the next render (the reset restores
      // the snapshot's default master), so repaint the range right away
      // with the value just written — syncFader resyncs valuetext/fill.
      if (data) {
        syncFader($("masterFader"), 100, true);
        setText($("masterVal"), "100");
        setText($("spinePreviewMixer"), "Master 100%");
        setText($("mixerSentence"), mixerSentenceText(100));
      }
    });
  }

  function bindDevices() {
    document.querySelectorAll("[data-edit-global]").forEach((button) => {
      button.addEventListener("click", setupEditor);
    });
    on("eqScopeGlobal", "click", () => setEqScope("global"));
    on("eqScopeGroup", "click", () => setEqScope("group"));
    on("eqPower", "click", () => {
      if (eqLocked()) return;
      patchConfig({ react_eq_enabled: config().react_eq_enabled === false }, null);
      state.eq.pending = true;
      window.setTimeout(() => { state.eq.pending = false; }, 700);
    });
    on("compPower", "click", () => {
      if (state.compScope === "group" && compGroupName()) {
        saveGroupDyn({ enabled: !compEffective().enabled });
      } else {
        patchConfig({ react_comp_enabled: config().react_comp_enabled === false });
      }
    });
    document.querySelectorAll("[data-count]").forEach((button) => {
      button.addEventListener("click", () => setBandCount(Number(button.dataset.count)));
    });
    on("eqDetect", "change", () => {
      if (eqLocked()) return;
      patchConfig({ react_active_bands: $("eqDetect").checked });
    });
    on("eqScale", "input", () => {
      state.eq.scale = Number($("eqScale").value);
      setText($("eqScaleOut"), `${Math.round(state.eq.scale)}%`);
      drawEq();
    });
    on("eqScale", "change", () => {
      state.eq.scale = Number($("eqScale").value);
      scheduleEqSave(60);
    });
    on("eqAdaptive", "click", () => {
      if (eqLocked()) return;
      state.eq.adaptive = !state.eq.adaptive;
      renderEqControls();
      drawEq();
      scheduleEqSave(60);
    });
    on("eqSolo", "click", () => {
      if (eqLocked()) return;
      const band = currentBand();
      if (!band) return;
      band.solo = !band.solo;
      renderEqControls();
      drawEq();
      scheduleEqSave(60);
    });
    document.querySelectorAll("[data-ab]").forEach((button) => {
      button.addEventListener("click", (event) => {
        const slot = button.dataset.ab;
        if (event.shiftKey) storeEqMemory(slot);
        else recallEqMemory(slot);
      });
      button.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" || !event.shiftKey) return;
        event.preventDefault();
        storeEqMemory(button.dataset.ab);
      });
    });

    on("eqBands", "focusin", (event) => {
      const column = event.target.closest(".eq-band");
      if (column) selectBand(Number(column.dataset.bandIndex));
    });
    on("eqBands", "click", (event) => {
      const power = event.target.closest("[data-band-power]");
      if (power) {
        const index = Number(power.dataset.bandPower);
        setBandEnabled(index, eqBands()[index].enabled === false);
        return;
      }
      const type = event.target.closest("[data-band-type]");
      if (type) return cycleBandType(Number(type.dataset.bandType));
      const slope = event.target.closest("[data-band-slope]");
      if (slope) return cycleBandSlope(Number(slope.dataset.bandSlope));
      const column = event.target.closest(".eq-band");
      if (column) selectBand(Number(column.dataset.bandIndex));
    });
    on("eqBands", "keydown", (event) => {
      const column = event.target.closest(".eq-band");
      if (!column) return;
      const index = Number(column.dataset.bandIndex);
      const band = eqBands()[index];
      if (!band) return;
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        selectBand(index);
        return;
      }
      if (event.key.toLowerCase() === "p") {
        event.preventDefault();
        setBandEnabled(index, band.enabled === false);
        return;
      }
      const fine = event.shiftKey ? 0.2 : 1;
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        // Frequency is global geometry: inert in GROUP scope.
        if (eqLocked()) return;
        event.preventDefault();
        band.freq = clamp(band.freq * Math.pow(2, (event.key === "ArrowRight" ? 0.12 : -0.12) * fine), F_MIN, F_MAX);
      } else if ((event.key === "ArrowUp" || event.key === "ArrowDown") && bandAllowsGain(band)) {
        event.preventDefault();
        band.gain = clamp(round1((Number(band.gain) || 0) + (event.key === "ArrowUp" ? 0.5 : -0.5) * fine), -18, 18);
      } else {
        return;
      }
      syncBandDom(index);
      renderEqControls();
      drawEq();
      noteGroupEqGainEdit(index);
      scheduleEqSave();
    });

    on("eqBands", "pointerdown", (event) => {
      const column = event.target.closest(".eq-band");
      if (!column || event.target.closest("button")) return;
      const index = Number(column.dataset.bandIndex);
      selectBand(index);
      const band = eqBands()[index];
      state.eq.rowDrag = { index, startX: event.clientX, startY: event.clientY, freq: band.freq, gain: Number(band.gain) || 0 };
      event.preventDefault();
    });
    const applyRowDrag = () => {
      const rowDrag = state.eq.rowDrag;
      const saved = state.eq.rowEvent;
      if (!rowDrag || !saved) return;
      const band = eqBands()[rowDrag.index];
      if (!band) return;
      const fine = saved.shiftKey ? 0.2 : 1;
      if (!eqLocked()) {
        band.freq = clamp(rowDrag.freq * Math.pow(2, ((saved.clientX - rowDrag.startX) / 100) * fine), F_MIN, F_MAX);
      }
      if (bandAllowsGain(band)) {
        band.gain = clamp(round1(rowDrag.gain + ((rowDrag.startY - saved.clientY) / 12) * fine), -18, 18);
      }
      syncBandDom(rowDrag.index);
      renderEqControls();
      drawEq();
    };
    window.addEventListener("pointermove", (event) => {
      if (!state.eq.rowDrag) return;
      state.eq.rowEvent = { clientX: event.clientX, clientY: event.clientY, shiftKey: Boolean(event.shiftKey) };
      if (typeof requestAnimationFrame !== "function") {
        applyRowDrag();
        return;
      }
      if (state.eq.rowFrame) return;
      state.eq.rowFrame = requestAnimationFrame(() => {
        state.eq.rowFrame = null;
        applyRowDrag();
      });
    });
    window.addEventListener("pointerup", () => {
      if (state.eq.rowFrame) {
        if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(state.eq.rowFrame);
        state.eq.rowFrame = null;
        applyRowDrag();
      }
      const rowDrag = state.eq.rowDrag;
      if (!rowDrag) return;
      state.eq.rowDrag = null;
      const band = eqBands()[rowDrag.index];
      if (!band) return;
      const gainChanged = (Number(band.gain) || 0) !== (Number(rowDrag.gain) || 0);
      const freqChanged = Number(band.freq) !== Number(rowDrag.freq);
      if (!gainChanged && !freqChanged) return;
      if (gainChanged) noteGroupEqGainEdit(rowDrag.index);
      scheduleEqSave();
    });

    // EQ graph direct manipulation
    on("eqCanvas", "pointerdown", (event) => {
      if (event.button === 1) return;
      startEqDrag(event);
    });
    window.addEventListener("pointermove", moveEqDrag);
    window.addEventListener("pointerup", endEqDrag);
    on("eqCanvas", "contextmenu", (event) => event.preventDefault());
    on("eqCanvas", "dblclick", (event) => {
      const point = eqPoint(event);
      const index = eqHitNode(point.x, point.y);
      if (index >= 0) {
        setBandEnabled(index, eqBands()[index].enabled === false);
        return;
      }
      addBand(freqFromX(point.x, point.width));
    });
    on("eqCanvas", "wheel", eqWheel, { passive: false });

    // EQ contextual knobs. One step source for wheel and keyboard:
    // freq/Q are multiplicative (per-step exponent), gain is additive.
    const EQ_KNOB_STEPS = { freq: 0.08, gain: 0.5, q: 0.1 };
    const eqKnobStep = (key, fine = 1) => (EQ_KNOB_STEPS[key] || 0) * fine;
    document.querySelectorAll(".eq-knob").forEach((knob) => {
      knob.addEventListener("pointerdown", (event) => {
        if (event.target.closest("output")) return;
        const band = currentBand();
        if (!band) return;
        const key = knob.dataset.eqknob;
        // GROUP scope: only the gain knob is live.
        if (eqLocked() && key !== "gain") return;
        state.eq.knobDrag = { key, startY: event.clientY, value: Number(band[key]) || 0 };
        event.preventDefault();
      });
      knob.addEventListener("dblclick", (event) => {
        if (eqLocked() && knob.dataset.eqknob !== "gain") return;
        if (event.target.closest("output")) {
          eqNumericEntry(knob.dataset.eqknob, knob);
          return;
        }
        const band = currentBand();
        if (!band) return;
        const key = knob.dataset.eqknob;
        band[key] = key === "freq" ? 1000 : key === "gain" ? 0 : 1.4;
        syncBandDom(state.eq.selected);
        renderEqControls();
        drawEq();
        if (key === "gain") noteGroupEqGainEdit(state.eq.selected);
        scheduleEqSave();
      });
      knob.addEventListener("wheel", (event) => {
        const band = currentBand();
        if (!band) return;
        const key = knob.dataset.eqknob;
        if (eqLocked() && key !== "gain") return;
        event.preventDefault();
        const dir = event.deltaY < 0 ? 1 : -1;
        const step = eqKnobStep(key);
        if (key === "freq") band.freq = clamp(band.freq * Math.pow(2, dir * step), F_MIN, F_MAX);
        if (key === "gain") band.gain = clamp(round1(band.gain + dir * step), -18, 18);
        if (key === "q") band.q = clamp(round1(band.q * Math.pow(2, dir * step)), 0.1, 18);
        syncBandDom(state.eq.selected);
        renderEqControls();
        drawEq();
        if (key === "gain") noteGroupEqGainEdit(state.eq.selected);
        scheduleEqSave(260);
      }, { passive: false });
      // Keyboard mirror of the wheel/drag steps (Dynamics knob map):
      // arrows one step, Shift fine (x0.2), PageUp/PageDown ten steps,
      // Home/End to the knob range ends.
      knob.addEventListener("keydown", (event) => {
        const key = knob.dataset.eqknob;
        if (eqLocked() && key !== "gain") return;
        const band = currentBand();
        if (!band) return;
        const min = Number(knob.dataset.min);
        const max = Number(knob.dataset.max);
        let steps = 0;
        if (event.key === "ArrowUp" || event.key === "ArrowRight") steps = 1;
        else if (event.key === "ArrowDown" || event.key === "ArrowLeft") steps = -1;
        else if (event.key === "PageUp") steps = 10;
        else if (event.key === "PageDown") steps = -10;
        else if (event.key === "Home" || event.key === "End") {
          event.preventDefault();
          if (key === "freq") band.freq = event.key === "Home" ? min : max;
          else if (key === "gain") band.gain = event.key === "Home" ? min : max;
          else band.q = event.key === "Home" ? min : max;
          syncBandDom(state.eq.selected);
          renderEqControls();
          drawEq();
          if (key === "gain") noteGroupEqGainEdit(state.eq.selected);
          scheduleEqSave();
          return;
        } else return;
        event.preventDefault();
        const fine = event.shiftKey ? 0.2 : 1;
        const step = eqKnobStep(key, fine) * steps;
        if (key === "freq") band.freq = clamp(band.freq * Math.pow(2, step), min, max);
        else if (key === "gain") band.gain = clamp(round1(band.gain + step), min, max);
        else band.q = clamp(band.q * Math.pow(2, step), min, max);
        syncBandDom(state.eq.selected);
        renderEqControls();
        drawEq();
        if (key === "gain") noteGroupEqGainEdit(state.eq.selected);
        scheduleEqSave();
      });
    });
    const applyKnobDrag = () => {
      const drag = state.eq.knobDrag;
      const saved = state.eq.knobEvent;
      if (!drag || !saved) return;
      if (eqLocked() && drag.key !== "gain") return;
      const band = currentBand();
      if (!band) return;
      const fine = saved.shiftKey ? 0.2 : 1;
      const delta = (drag.startY - saved.clientY) * fine;
      if (drag.key === "freq") band.freq = clamp(drag.value * Math.pow(2, delta / 90), F_MIN, F_MAX);
      if (drag.key === "gain") band.gain = clamp(round1(drag.value + (delta / 140) * 36), -18, 18);
      if (drag.key === "q") band.q = clamp(round1(drag.value * Math.pow(2, delta / 110)), 0.1, 18);
      syncBandDom(state.eq.selected);
      renderEqControls();
      drawEq();
    };
    window.addEventListener("pointermove", (event) => {
      if (!state.eq.knobDrag) return;
      state.eq.knobEvent = { clientY: event.clientY, shiftKey: Boolean(event.shiftKey) };
      if (typeof requestAnimationFrame !== "function") {
        applyKnobDrag();
        return;
      }
      if (state.eq.knobFrame) return;
      state.eq.knobFrame = requestAnimationFrame(() => {
        state.eq.knobFrame = null;
        applyKnobDrag();
      });
    });
    window.addEventListener("pointerup", () => {
      if (state.eq.knobFrame) {
        if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(state.eq.knobFrame);
        state.eq.knobFrame = null;
        applyKnobDrag();
      }
      const drag = state.eq.knobDrag;
      if (!drag) return;
      state.eq.knobDrag = null;
      const band = currentBand();
      if (!band) return;
      if ((Number(band[drag.key]) || 0) === (Number(drag.value) || 0)) return;
      if (drag.key === "gain") noteGroupEqGainEdit(state.eq.selected);
      scheduleEqSave();
    });

    // Compressor controls
    on("compPreset", "change", () => {
      const preset = (state.snapshot?.dynamics || []).find((item) => item.id === $("compPreset").value);
      if (!preset) return;
      for (const key of ["threshold", "attack", "release", "punch"]) state.comp[key] = Number(preset[key]);
      syncKnobs();
      saveComp();
    });
    on("compAuto", "change", () => {
      if (state.compScope === "group" && compGroupName()) {
        saveGroupDyn({ auto: $("compAuto").value });
      } else {
        patchConfig({ react_auto: $("compAuto").value });
      }
    });
    on("compScopeGlobal", "click", () => {
      state.compScope = "global";
      syncCompFromSnapshot();
    });
    on("compScopeGroup", "click", () => {
      if (!compGroupName()) return;
      state.compScope = "group";
      syncCompFromSnapshot();
    });
    on("compInherit", "click", () => {
      const name = compGroupName();
      if (!name) return;
      cancelPendingCompSave(name);
      action("/api/mix", { groups: { [name]: { dyn: null } } }, null);
    });
    document.querySelectorAll(".knob[data-knob]").forEach((knob) => {
      knob.addEventListener("pointerdown", (event) => startKnob(event, knob.dataset.knob, knob));
      knob.addEventListener("dblclick", () => {
        state.comp[knob.dataset.knob] = COMP_DEFAULTS[knob.dataset.knob];
        syncKnobs();
        saveComp();
      });
      knob.addEventListener("wheel", (event) => {
        event.preventDefault();
        const key = knob.dataset.knob;
        const step = key === "punch" ? 0.1 : key === "threshold" ? 0.5 : 1;
        setCompValue(key, Number(state.comp[key]) + (event.deltaY < 0 ? step : -step));
        saveComp();
      }, { passive: false });
      knob.addEventListener("keydown", (event) => {
        const key = knob.dataset.knob;
        const min = Number(knob.dataset.min);
        const max = Number(knob.dataset.max);
        const step = (max - min) / 100;
        let next = null;
        if (event.key === "ArrowUp" || event.key === "ArrowRight") next = Number(state.comp[key]) + step;
        else if (event.key === "ArrowDown" || event.key === "ArrowLeft") next = Number(state.comp[key]) - step;
        else if (event.key === "PageUp") next = Number(state.comp[key]) + (max - min) / 10;
        else if (event.key === "PageDown") next = Number(state.comp[key]) - (max - min) / 10;
        else if (event.key === "Home") next = min;
        else if (event.key === "End") next = max;
        else return;
        event.preventDefault();
        setCompValue(key, clamp(next, min, max));
        saveComp();
      });
      knob.tabIndex = 0;
    });
    window.addEventListener("pointermove", moveKnob);
    window.addEventListener("pointerup", () => {
      if (!knobDrag) return;
      knobDrag = null;
      saveComp();
    });
  }

  function eqNumericEntry(key, anchor) {
    // GROUP scope: numeric entry stays live for gain only.
    if (eqLocked() && key !== "gain") return;
    const band = currentBand();
    if (!band) return;
    const input = document.createElement("input");
    input.className = "eq-num-input";
    input.setAttribute?.("aria-label", `${{ freq: "Frequency", gain: "Gain", q: "Q" }[key] || key} for band ${state.eq.selected + 1}`);
    input.value = key === "freq" ? String(Math.round(band.freq)) : String(Number(band[key]).toFixed(2));
    anchor.append(input);
    input.focus();
    input.select();
    const finish = (commit) => {
      if (!input.isConnected) return;
      if (commit) {
        const text = input.value.trim().toLowerCase();
        let value = parseFloat(text);
        if (Number.isFinite(value)) {
          if (text.endsWith("k")) value *= 1000;
          if (key === "freq") band.freq = clamp(value, F_MIN, F_MAX);
          if (key === "gain") band.gain = clamp(round1(value), -18, 18);
          if (key === "q") band.q = clamp(round1(value), 0.1, 18);
          syncBandDom(state.eq.selected);
          renderEqControls();
          drawEq();
          if (key === "gain") noteGroupEqGainEdit(state.eq.selected);
          scheduleEqSave();
        }
      }
      input.remove();
    };
    input.addEventListener("keydown", (event) => {
      event.stopPropagation();
      if (event.key === "Enter") finish(true);
      if (event.key === "Escape") finish(false);
    });
    input.addEventListener("blur", () => finish(true));
  }

  // ------------------------------------------------------------- keyboard

  document.addEventListener("keydown", (event) => {
    const dialog = activeDialog();
    if (dialog) {
      if (event.key === "Escape") {
        event.preventDefault();
        if (dialog.id === "groupEditor") closeGroupEditor();
        else hideDialog(dialog.id);
        return;
      }
      if (event.key === "Tab") {
        trapDialogFocus(event, dialog);
        return;
      }
      return;
    }

    if (event.key === "Escape") {
      closeTrackPopover();
      closeActivityDrawer();
      closeGroupEditor();
      hideDialog("sceneEditor");
      return;
    }
    if (event.target.closest?.("input, select, textarea, [contenteditable]")) return;
    if (event.target.closest?.("button, a, [role='button'], [role='switch'], [role='tab'], [role='slider'], .eq-knob")) return;
    const running = Boolean(state.snapshot?.session?.running);
    if (event.code === "Space") {
      event.preventDefault();
      action(running ? "/api/stop" : "/api/start", {}, running ? "Ambilight stopped" : "Ambilight started");
      return;
    }
    if (event.altKey && !event.ctrlKey && !event.metaKey && event.code && /^(Digit|Numpad)[0-5]$/.test(event.code)) {
      event.preventDefault();
      jumpDevice(Number(event.code.slice(-1)));
      return;
    }
    if (event.code && /^(Digit|Numpad)[1-9]$/.test(event.code)) {
      const light = lights()[Number(event.code.slice(-1)) - 1];
      if (light) selectIp(light.ip);
      return;
    }
    if (event.code === "KeyS" && !event.ctrlKey && !event.metaKey) {
      if (eqLocked()) return;
      const band = currentBand();
      if (!band) return;
      event.preventDefault();
      band.solo = !band.solo;
      renderEqControls();
      drawEq();
      scheduleEqSave(60);
    }
  });

  // ------------------------------------------------------------- lifecycle

  function setOnline(online) {
    if (state.online === online) return;
    state.online = online;
    if (state.closed) return;
    const banner = $("offlineBanner");
    banner.textContent = "Connection to the panel lost — retrying…";
    banner.classList.toggle("hidden", online);
  }

  async function refresh() {
    if (state.closed) return;
    try {
      const response = await fetch("/api/state", { cache: "no-store" });
      if (!response.ok) throw new Error("offline");
      const data = await response.json();
      applySnapshot(data);
      const before = state.perfAt;
      pushPerf();
      if (state.perfAt !== before && !document.hidden) drawPerf();
      setOnline(true);
    } catch (_) {
      setOnline(false);
    }
  }

  async function meterTick() {
    if (state.closed || document.hidden) return;
    try {
      const response = await fetch("/api/meter", { cache: "no-store" });
      if (!response.ok) return;
      const data = await response.json();
      state.meter = {
        at: Number(data.at) || Date.now() / 1000,
        active: Boolean(data.active),
        db: Number.isFinite(data.db) ? data.db : null,
        rms: Number.isFinite(data.rms) ? data.rms : null,
        peak: Number.isFinite(data.peak) ? data.peak : null,
        ceiling: Number.isFinite(data.ceiling) ? data.ceiling : -6,
        bands: Array.isArray(data.bands) ? data.bands : [],
      };
      if (shellTab === "rooms" || shellTab === "mixer") updateMeters();
      if (shellTab === "devices") {
        updateDynamicsReadout();
        updateMapper();
        drawScope();
      }
      updateSpec();
    } catch (_) {
      /* the next tick retries */
    }
  }

  let resizeTimer = 0;
  function scheduleCanvasRedraw() {
    canvasCache.clear();
    eqDrawKey = "";
    window.clearTimeout(resizeTimer);
    resizeTimer = window.setTimeout(() => {
      drawEq();
      drawScope();
      drawPerf();
    }, 140);
  }

  function chainDevices() {
    return ["sourceDevice", "eqDevice", "compDevice", "mapperDevice", "groupDevice", "shaperDevice"];
  }

  // Null means "derive it from the scroll position"; a click pins the chip
  // until the chain scrolls again. The pin must survive the smooth scroll
  // the jump itself starts: scroll events during that animation used to
  // clear it mid-flight and leave aria-current derived (stale) on landing.
  let chainActive = null;
  let chainJumpTimer = null;

  function jumpDevice(index) {
    const id = chainDevices()[index];
    const device = id ? document.getElementById(id) : null;
    if (!device) return;
    if (shellTab !== "devices") openShellTab("devices");
    chainActive = index;
    syncChainArrows();
    const behavior = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
    device.scrollIntoView({ block: "start", behavior });
    const title = device.querySelector(".dev-title");
    if (title) title.focus();
    window.clearTimeout(chainJumpTimer);
    chainJumpTimer = window.setTimeout(() => { chainJumpTimer = null; }, 800);
  }

  function syncChainArrows() {
    const center = $("devicesCenter");
    let active = chainActive;
    if ((active === null || active === undefined) && center) {
      // The module at the top of the centre scroller is the current one;
      // Source is the default landing terrace.
      const top = center.scrollTop + 24;
      active = 0;
      chainDevices().forEach((id, index) => {
        const device = document.getElementById(id);
        if (device && device.offsetTop <= top) active = index;
      });
    }
    document.querySelectorAll("#chainJump [data-chain-jump]").forEach((button) => {
      const on = active !== null && active !== undefined && button.dataset.chainJump === chainDevices()[active];
      button.classList.toggle("active", on);
      setAttr(button, "aria-current", on ? "true" : "false");
    });
  }

  function bindChain() {
    document.querySelectorAll(".dev-title").forEach((title) => {
      title.tabIndex = -1;
    });
    on("chainJump", "click", (event) => {
      const button = event.target.closest("[data-chain-jump]");
      if (button) jumpDevice(chainDevices().indexOf(button.dataset.chainJump));
    });
    const center = $("devicesCenter");
    if (!center) return;
    // A wheel or touch gesture during the jump pin means the user takes
    // the chain back: drop pin and timer so scroll derivation resumes.
    const clearJumpPin = () => {
      if (!chainJumpTimer && chainActive === null) return;
      window.clearTimeout(chainJumpTimer);
      chainJumpTimer = null;
      chainActive = null;
      syncChainArrows();
    };
    center.addEventListener("wheel", clearJumpPin, { passive: true });
    center.addEventListener("touchstart", clearJumpPin, { passive: true });
    let chainScrollFrame = null;
    const handleChainScroll = () => {
      if (chainJumpTimer) {
        // Programmatic jump still travelling: keep the pinned chip.
        syncChainArrows();
        return;
      }
      chainActive = null;
      syncChainArrows();
    };
    center.addEventListener("scroll", () => {
      if (typeof requestAnimationFrame !== "function") {
        handleChainScroll();
        return;
      }
      if (chainScrollFrame) return;
      chainScrollFrame = requestAnimationFrame(() => {
        chainScrollFrame = null;
        handleChainScroll();
      });
    }, { passive: true });
    syncChainArrows();
  }

  function openActivityDrawer() {
    $("activityDrawer").classList.remove("hidden");
    setAttr($("activityBtn"), "aria-expanded", "true");
    drawPerf();
    $("activityClose").focus();
  }

  function closeActivityDrawer() {
    const drawer = $("activityDrawer");
    if (!drawer || drawer.classList.contains("hidden")) return;
    drawer.classList.add("hidden");
    setAttr($("activityBtn"), "aria-expanded", "false");
    $("activityBtn").focus({ preventScroll: true });
  }

  function bindGlobal() {
    bindBrowser();
    bindScenes();
    bindColors();
    bindTransport();
    bindLook();
    bindTrackPopover();
    bindGroupBus();
    bindShaper();
    bindMixer();
    bindDevices();
    bindChain();
    bindShellTabs();
    on("logBtn", "click", logEditor);
    on("logClose", "click", () => hideDialog("logEditor"));
    on("activityBtn", "click", () => {
      if ($("activityDrawer").classList.contains("hidden")) openActivityDrawer();
      else closeActivityDrawer();
    });
    on("activityClose", "click", closeActivityDrawer);
    document.addEventListener("pointerdown", (event) => {
      if (!state.popoverIp) return;
      if (event.target.closest("#trackPopover, [data-track-menu]")) return;
      closeTrackPopover(false);
    });

    // The status square keeps the old hidden crazy trigger: three taps inside
    // three seconds. It is intentionally undocumented in the panel copy.
    let dotClicks = [];
    const CRAZY_WINDOW = 3000;
    const tapDot = () => {
      const dot = $("statusDot");
      dot.classList.remove("tap");
      void dot.offsetWidth;
      dot.classList.add("tap");
    };
    const crazyEasterEgg = () => {
      if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
      const now = Date.now();
      dotClicks = dotClicks.filter((stamp) => now - stamp < CRAZY_WINDOW);
      dotClicks.push(now);
      tapDot();
      if (dotClicks.length < 3) return;
      dotClicks = [];
      const active = Boolean(state.snapshot?.crazy?.active);
      const wasRunning = Boolean(state.snapshot?.session?.running);
      const message = active
        ? "Crazy mode stopped"
        : wasRunning
          ? "Crazy for 5 s — Ambilight resumes after"
          : "Crazy for 5 s";
      action("/api/crazy", { target: "all" }, message, $("statusDot"));
    };
    on("statusDot", "click", crazyEasterEgg);
  }

  function boot() {
    bindGlobal();
    paintColors();
    renderSource();
    refresh();
    window.setInterval(refresh, 1400);
    window.setInterval(meterTick, 180);
    window.addEventListener("resize", scheduleCanvasRedraw);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) refresh();
    });
    window.addEventListener("online", refresh);
  }

  boot();
})();
