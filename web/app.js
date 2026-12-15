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
    online: true,
    groupUi: loadJson(GROUP_UI_KEY, {}),
    scene: { playing: null, groups: {} },
    eq: {
      bands: [],
      selected: 0,
      scale: 100,
      adaptive: true,
      pending: false,
      pendingSave: null,
      scheduled: 0,
      dragging: null,
      signature: "",
      memories: loadJson(EQ_MEMORY_KEY, {}),
      memory: "",
    },
    comp: { ...COMP_DEFAULTS },
    control: { temp: 3000, speed: 100, target: "" },
    meter: { at: 0, active: false, db: null, rms: null, peak: null, bands: [] },
    bulbSolo: new Set(),
    bulbMute: new Set(),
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

  // Snapshot-diff: top-level payload paths excluded from the structural
  // hash because they change without invalidating any render —
  // `resources` (cpu/ram/udp/fps figures, refreshed by the directed perf
  // path in the skip branch below) and `lux` (its `age` ticks every poll;
  // the readout is refreshed by updateLuxReadout on the same path).
  // `crazy.remaining` (countdown) is dropped to active/target, and
  // lights[].power is quantized to display precision (0.1 W), matching the
  // bulb watts readout. Everything else — config, lights (dimming/hex
  // included: they drive board/mapper colours), bands, scenes, session/log,
  // static catalogues — stays in the hash, so any visible change still
  // re-renders with the same timing as before.
  const VOLATILE_SNAPSHOT_PATHS = ["resources", "lux"];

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
    syncEqFromSnapshot();
    syncCompFromSnapshot();
    const hash = snapshotHash(data);
    if (hash === lastSnapshotHash) {
      // Identical structure: skip the render pass and run only the
      // directed volatile updates (perf figures + lux readout).
      updateTransportPerf();
      updateLuxReadout();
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

  function selectedLight() {
    return lightByIp(state.selectedIp) || lights()[0] || null;
  }

  function groups() {
    const cfg = config();
    const colors = cfg.group_colors || {};
    const dims = cfg.group_dims || {};
    return Object.entries(cfg.groups || {}).map(([name, ips], index) => ({
      name,
      ips: Array.isArray(ips) ? ips : [],
      color: hex(colors[name], GROUP_COLORS[index % GROUP_COLORS.length]),
      dim: clamp(Number(dims[name] ?? 100), 0, 100),
    }));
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
    return groups().some((group) => groupUi(group.name).solo);
  }

  function groupAudible(name) {
    const flags = groupUi(name);
    if (!flags.on || flags.mute) return false;
    if (anySolo()) return flags.solo;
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

  function renderAll() {
    if (!state.snapshot) return;
    renderTransport();
    renderBrowserLights();
    renderGroupList();
    renderSceneList();
    renderColorList();
    renderControl();
    renderSessionBoard();
    renderInspector();
    renderLook();
    renderChannels();
    renderEqBands();
    renderEqControls();
    renderMapper();
    renderSpec();
    renderLog();
    updateTransportPerf();
    paintColors();
    if (!document.hidden) {
      drawEq();
      drawScope();
    }
  }

  function renderTransport() {
    const snapshot = state.snapshot;
    const running = Boolean(snapshot.session?.running);
    const cfg = config();
    setText($("subtitle"), `local control panel · v${snapshot.version || "—"}`);
    setText($("versionBadge"), `v${snapshot.version || "—"}`);
    $("demoBadge").classList.toggle("hidden", !snapshot.demo);
    $("syncState").classList.toggle("live", running);
    setText($("syncLabel"), running ? "SYNC LIVE" : "STOPPED");
    const enabled = lights().filter((light) => light.enabled).length;
    setText($("syncMeta"), `${cfg.mode || "attach"} · ${enabled} ${enabled === 1 ? "bulb" : "bulbs"}`);
    $("playBtn").classList.toggle("active", running);
    $("stopBtn").classList.toggle("active", !running);
    $("statusDot").classList.toggle("crazy", Boolean(snapshot.crazy?.active));
    const mode = String(cfg.mode || "attach").toUpperCase();
    const media = String(cfg.media || "").split("/").filter(Boolean).pop() || "";
    const scene = state.scene.playing !== null ? snapshot.scenes?.[state.scene.playing]?.name : null;
    let name;
    if (mode === "LAUNCH") {
      name = media || "Choose a video file";
    } else {
      name = media ? `attach · ${media}` : "attach · mpv is the source";
    }
    if (scene) name += ` · scene: ${scene}`;
    setText($("mediaName"), name);
    setText($("networkText"), (snapshot.network || []).join(" · ") || "no network");
  }

  function updateTransportPerf() {
    const res = state.snapshot?.resources || {};
    setText($("cpuVal"), Number.isFinite(res.cpu) ? `${round1(res.cpu)}%` : "—");
    setText($("ramVal"), Number.isFinite(res.ram_mb) ? `${Math.round(res.ram_mb)} MB` : "—");
    setText($("udpVal"), Number.isFinite(res.udp_kbps) ? `${round1(res.udp_kbps)} KB/s` : "—");
  }

  // --------------------------------------------------------------- browser

  function renderBrowserLights() {
    const root = $("lightList");
    const rows = [];
    const cfg = config();
    for (const group of uiGroups()) {
      const ui = group.ui;
      rows.push(
        `<button class="group-row" data-group="${esc(group.name)}" data-toggle-group="1" data-c="${group.color}" aria-expanded="${!ui.collapsed}" title="${esc(group.name)} group — click to ${ui.collapsed ? "expand" : "collapse"}">
          <span class="fold">${ui.collapsed ? "▸" : "▾"}</span>
          <span class="dot"></span>
          <span class="gname">${esc(group.name)}</span>
          <span class="gcount">${group.ips.length}</span>
          <span class="gval">${group.dim}</span>
        </button>`,
      );
      if (ui.collapsed) continue;
      for (const ip of group.ips) {
        const light = lightByIp(ip);
        if (!light) continue;
        rows.push(lightRow(light, true));
      }
    }
    for (const light of ungrouped()) rows.push(lightRow(light, false));
    const key = JSON.stringify({
      groups: uiGroups().map((group) => [group.name, group.color, group.ui.collapsed, group.ips, group.dim]),
      rest: ungrouped().map((light) => [light.ip, light.name || light.ip, light.zone || "auto", light.enabled, light.state, light.online]),
      selected: state.selectedIp,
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
    filterLights();
    paintColors(root);
  }

  function lightRow(light, nested) {
    const group = groupOfIp(light.ip);
    const suffix = group ? ` · ${group.name}` : "";
    const stateText = light.online ? (light.state ? "on" : "standby") : "offline";
    const current = light.ip === state.selectedIp ? ' aria-current="true"' : "";
    return `<div class="light-row${nested ? " nested" : ""}${light.ip === state.selectedIp ? " selected" : ""}" data-ip="${esc(light.ip)}">
      <button type="button" class="pick" data-select-ip="${esc(light.ip)}" aria-label="Select ${esc(light.name || light.ip)}"${current}>
        <span class="dot" data-c="${colorOf(light)}"></span>
        <span class="text"><span class="name">${esc(light.name || light.ip)}</span><span class="meta">${esc(light.ip)} · ${esc(light.zone || "auto")}${esc(suffix)} · ${stateText}</span></span>
      </button>
      <span class="mini-meter"><i data-meter-ip="${esc(light.ip)}"></i></span>
      <button class="power ${light.state ? "on" : ""}" data-power-ip="${esc(light.ip)}" aria-label="Power ${esc(light.name || light.ip)}" aria-pressed="${Boolean(light.state)}"><i></i></button>
    </div>`;
  }

  function filterLights() {
    const query = ($("search").value || "").trim().toLowerCase();
    document.querySelectorAll(".light-row").forEach((row) => {
      const light = lightByIp(row.dataset.ip);
      if (!light) return;
      const group = groupOfIp(light.ip);
      const hay = `${light.name} ${light.ip} ${light.zone} ${group ? group.name : ""}`.toLowerCase();
      row.classList.toggle("hidden", Boolean(query) && !hay.includes(query));
    });
    document.querySelectorAll(".group-row").forEach((row) => {
      const group = groupByName(row.dataset.group);
      if (!group) return;
      const match = !query || group.ips.some((ip) => {
        const light = lightByIp(ip);
        return light && `${light.name} ${light.ip} ${light.zone} ${group.name}`.toLowerCase().includes(query);
      });
      row.classList.toggle("hidden", !match);
    });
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
        return `<div class="group-card${ui.collapsed ? " collapsed" : ""}" data-group="${esc(group.name)}" data-c="${group.color}">
          <div class="gc-head">
            <button class="gc-fold" data-group-fold="${esc(group.name)}" aria-expanded="${!ui.collapsed}" title="Collapse group" aria-label="${ui.collapsed ? "Expand" : "Collapse"} ${esc(group.name)}">${ui.collapsed ? "▸" : "▾"}</button>
            <span class="dot"></span>
            <button class="gc-name" data-group-edit="${esc(group.name)}" title="Rename, recolour or edit members">${esc(group.name)}</button>
            <span class="sub">${members.length} ${members.length === 1 ? "bulb" : "bulbs"}</span>
            <span class="gc-val" data-group-val="${esc(group.name)}">${group.dim}</span>
            <button class="power ${ui.on ? "on" : ""}" data-group-power="${esc(group.name)}" aria-label="Power ${esc(group.name)}" aria-pressed="${ui.on}"><i></i></button>
          </div>
          <input class="slider gc-slider" type="range" min="0" max="100" value="${group.dim}" data-group-dim="${esc(group.name)}" aria-label="${esc(group.name)} group brightness">
          <div class="gc-members">
            ${members.map((light) => `<button data-select-ip="${esc(light.ip)}"><i data-c="${colorOf(light)}"></i>${esc(light.name || light.ip)}</button>`).join("") || '<span class="sub">empty group</span>'}
          </div>
          <div class="gc-btns">
            <button data-group-solo="${esc(group.name)}" class="${ui.solo ? "on" : ""}" aria-pressed="${ui.solo}">Solo</button>
            <button data-group-mute="${esc(group.name)}" class="${ui.mute ? "on" : ""}" aria-pressed="${ui.mute}">Mute</button>
            <button data-group-edit="${esc(group.name)}">Edit</button>
          </div>
        </div>`;
      }).join("");
      const key = JSON.stringify({
        groups: list.map((group) => [group.name, group.color, group.ui.collapsed, group.ips, group.dim, group.ui.on, group.ui.solo, group.ui.mute]),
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

  function sceneEntries() {
    return state.snapshot?.scenes || [];
  }

  function renderSceneList() {
    const root = $("sceneList");
    const scenes = sceneEntries();
    setText($("sceneCount"), String(scenes.length));
    if (!scenes.length) {
      mountHTML(root, '<div class="empty">No scenes stored. <b>Capture</b> what the bulbs show right now.</div>', "empty");
      paintColors(root);
      return;
    }
    const html = scenes.map((scene) => `<div class="scene-chip" data-scene-row="${esc(scene.name)}">
      <button class="ghost" data-scene-apply="${esc(scene.name)}" data-scene-target="all" class="scene-launch">▶ ${esc(scene.name)}</button>
      <span class="sub">${scene.count} ${scene.count === 1 ? "bulb" : "bulbs"}</span>
      <button class="ghost" data-scene-delete="${esc(scene.name)}" title="Delete scene">×</button>
    </div>`).join("");
    mountHTML(root, html, JSON.stringify(scenes.map((scene) => [scene.name, scene.count])));
    paintColors(root);
  }

  function renderColorList() {
    const root = $("colorList");
    const colors = (config().colors || []).map((item) => (typeof item === "string" ? { hex: item, brightness: 100 } : item));
    setText($("colorCount"), String(colors.length));
    const html = colors.map((item) => `<i data-color="${esc(item.hex)}" data-brightness="${Number(item.brightness) || 100}" class="color-chip-lg" data-c="${hex(item.hex, "#888")}" title="${esc(item.hex)} · ${Number(item.brightness) || 100}% — click to send, Alt-click to remove"></i>`).join("") ||
      '<span class="sub">No saved colors yet.</span>';
    mountHTML(root, html, JSON.stringify(colors.map((item) => [item.hex, item.brightness])));
    const manual = $("manualColors");
    if (manual) {
      const quick = colors.slice(0, 8).map((item) => `<button type="button" class="manual-swatch" data-manual-color="${esc(item.hex)}" data-c="${hex(item.hex, "#888")}" aria-label="Send ${esc(item.hex)} to the selected target" title="${esc(item.hex)}"></button>`).join("");
      if (mountHTML(manual, quick, JSON.stringify(colors.map((item) => item.hex)))) paintColors(manual);
      const swatchRow = $("manualSwatchRow");
      if (swatchRow) swatchRow.classList.toggle("hidden", colors.length === 0);
    }
    renderPalette();
    paintColors(root);
  }

  function renderPalette() {
    const cfg = config();
    const active = new Set([String(cfg.react_color_a || "").toLowerCase(), String(cfg.react_color_b || "").toLowerCase()]);
    const html = PALETTE.map((color) => `<i data-palette="${color}" class="${active.has(color) ? "active" : ""}" data-c="${color}" title="${color} — click for color A, Alt-click for color B"></i>`).join("");
    const key = `${PALETTE.join(",")}|${cfg.react_color_a || ""}|${cfg.react_color_b || ""}`;
    if (mountHTML($("palette"), html, key)) paintColors($("palette"));
  }

  function renderControl() {
    const target = controlTarget();
    state.control.target = target;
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
    setText($("includedCount"), `${lights().filter((item) => item.enabled).length} / ${lights().length} included`);
    // The Inspector's direct controls mirror the chosen target: its first lit
    // bulb supplies the swatch and the picker, while the power lamp follows the
    // whole target.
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
      $("sceneStatus").textContent = "no groups";
      return;
    }
    const columns = list.reduce((total, group) => total + 1 + group.ips.length, 0);
    const rows = Math.max(BOARD_MIN_ROWS, scenes.length);
    const cells = [];
    const corner = document.createElement("div");
    corner.className = "scene-cell corner";
    corner.style.gridRow = "span 2";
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
    scenes.forEach((scene) => {
      const label = document.createElement("button");
      label.className = "scene-cell name" + (state.scene.playing === scene.name ? " playing" : "");
      label.dataset.sceneApply = scene.name;
      label.dataset.sceneTarget = "all";
      label.textContent = `${state.scene.playing === scene.name ? "▶ " : ""}${scene.name}`;
      label.title = `Launch ${scene.name} on every group`;
      cells.push(label);
      for (const group of list) {
        const playing = state.scene.groups[group.name] === scene.name;
        const clip = document.createElement("button");
        clip.className = "clip group-clip" + (playing ? " playing" : "");
        clip.dataset.sceneApply = scene.name;
        clip.dataset.sceneTarget = group.pseudo ? `ip:${group.ips[0] || ""}` : `group:${group.name}`;
        clip.dataset.clipGroup = group.name;
        clip.style.setProperty("--c", group.color);
        clip.textContent = playing ? `▶ ${group.name}` : group.name;
        clip.title = `${scene.name} → ${group.name}`;
        if (group.pseudo) clip.disabled = group.ips.length === 0;
        cells.push(clip);
        for (const ip of group.ips) {
          const light = lightByIp(ip);
          if (!light) continue;
          const bulbClip = document.createElement("button");
          bulbClip.className = "clip" + (playing ? " playing" : "") + (!light.state ? " muted" : "");
          bulbClip.dataset.sceneApply = scene.name;
          bulbClip.dataset.sceneTarget = ip;
          bulbClip.dataset.clipIp = light.ip;
          bulbClip.style.setProperty("--c", colorOf(light));
          bulbClip.textContent = playing ? `▶ ${scene.name}` : scene.name;
          bulbClip.title = `${scene.name} → ${light.name || ip}`;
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
    const key = JSON.stringify({
      groups: list.map((group) => [group.name, Boolean(group.pseudo), group.ips]),
      bulbs: list.map((group) => group.ips.map((ip) => {
        const light = lightByIp(ip);
        return light ? [light.ip, light.name || light.ip] : null;
      })),
      scenes: scenes.map((scene) => scene.name),
      rows,
      playing: list.map((group) => state.scene.groups[group.name] || null),
      all: state.scene.playing,
    });
    if (mountNodes(board, cells, key)) {
      board.style.gridTemplateColumns = `86px repeat(${Math.max(1, columns)}, minmax(0, 1fr))`;
    }
    syncBoardColors(board);
    const active = list.map((group) => state.scene.groups[group.name]).filter(Boolean);
    const same = active.length > 0 && active.every((name) => name === active[0]);
    const status = !active.length
      ? "no scene playing"
      : same
        ? `${active[0]} · armed`
        : `${list.map((group) => `${group.name} ${state.scene.groups[group.name] || "—"}`).join(" · ")}`;
    if ($("sceneStatus").textContent !== status) $("sceneStatus").textContent = status;
    updateTransportMedia();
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
    if (target === "all") {
      state.scene.playing = name;
      for (const group of uiGroups()) state.scene.groups[group.name] = name;
    } else if (target.startsWith("group:")) {
      state.scene.groups[target.slice(6)] = name;
      const names = uiGroups().map((group) => state.scene.groups[group.name]);
      state.scene.playing = names.length && names.every((value) => value === names[0]) ? names[0] : null;
    } else {
      const group = groupOfIp(target);
      if (group) state.scene.groups[group.name] = name;
      state.scene.playing = null;
    }
    renderSessionBoard();
    renderSceneList();
  }

  function updateTransportMedia() {
    renderTransport();
  }

  // ------------------------------------------------------------- inspector

  function renderInspector() {
    const light = selectedLight();
    const root = $("bulbPanel");
    if (!light) {
      $("bulbName").textContent = "No bulb";
      $("bulbMeta").textContent = "scan the network to begin";
      $("bulbOnline").textContent = "offline";
      setColor($("bulbSwatch"), "#4a4a4d");
      $("bulbDim").value = "62";
      $("bulbDimOut").value = "62";
      $("bulbPowerState").textContent = "Off";
      $("bulbPowerState").classList.remove("on");
      $("bulbGroupSelect").innerHTML = '<option value="">No group</option>';
      $("bulbGroupSelect").dataset.sig = "";
      $("bulbGroupSelect").disabled = true;
      $("bulbEnabled").checked = false;
      $("bulbRssi").textContent = "RSSI —";
      $("bulbFw").textContent = "FW —";
      $("bulbWatts").textContent = "—";
      $("bulbModel").textContent = "—";
      $("bulbZone").innerHTML = '<option>auto</option>';
      $("bulbForget").disabled = true;
      paintColors();
      return;
    }
    $("bulbForget").disabled = false;
    const color = colorOf(light);
    const group = groupOfIp(light.ip);
    setText($("bulbName"), light.name || light.ip);
    setText($("bulbMeta"), `${light.ip} · ${light.zone || "auto"} · ${(light.model || "bulb").split("_")[0]}`);
    setColor($("bulbSwatch"), color);
    if (document.activeElement !== $("bulbDim")) {
      $("bulbDim").value = String(baseDim(light));
      $("bulbDimOut").value = String(baseDim(light));
    }
    $("bulbPowerState").textContent = light.state ? "On" : "Off";
    $("bulbPowerState").classList.toggle("on", Boolean(light.state));
    setText($("bulbOnline"), !light.online ? "offline" : light.state ? "online" : "standby");
    const groupName = group ? group.name : "";
    const groupSelect = $("bulbGroupSelect");
    const groupSig = `${groupName}|${groups().map((item) => item.name).join("|")}`;
    if (groupSelect.dataset.sig !== groupSig) {
      groupSelect.innerHTML = [
        '<option value="">No group</option>',
        ...groups().map((item) => `<option value="${esc(item.name)}">${esc(item.name)}</option>`),
        '<option value="__new__">+ New group…</option>',
      ].join("");
      groupSelect.dataset.sig = groupSig;
    }
    groupSelect.disabled = false;
    if (document.activeElement !== groupSelect) groupSelect.value = groupName;
    $("bulbEnabled").checked = Boolean(light.enabled);
    setText($("bulbRssi"), "RSSI —");
    setText($("bulbFw"), `FW ${light.firmware || "—"}`);
    const watts = Number(light.power);
    setText($("bulbWatts"), Number.isFinite(watts) ? `${round1(watts)} W` : "—");
    setText($("bulbModel"), light.model || "—");
    const zones = ["auto", ...(state.snapshot?.zones || [])];
    const zone = light.zone || "auto";
    if ($("bulbZone").dataset.zone !== zone || $("bulbZone").options.length !== zones.length) {
      $("bulbZone").innerHTML = zones.map((item) => `<option value="${esc(item)}"${item === zone ? " selected" : ""}>${esc(item === "auto" ? "Auto — from the layout" : item)}</option>`).join("");
      $("bulbZone").dataset.zone = zone;
    }
    paintColors();
  }

  // ------------------------------------------------------------------ look

  function fillSelect(select, options, value) {
    const signature = JSON.stringify(options);
    if (select.dataset.signature !== signature) {
      select.innerHTML = options.map(([id, label]) => `<option value="${esc(id)}">${esc(label)}</option>`).join("");
      select.dataset.signature = signature;
    }
    if (document.activeElement !== select) select.value = value;
  }

  // Directed lux readout: runs inside renderLook and on the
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

  function renderLook() {
    const snapshot = state.snapshot;
    if (!snapshot) return;
    const cfg = config();
    setText($("sourceModeTag"), String(cfg.mode || "attach").toUpperCase());
    if (document.activeElement !== $("modeSelect")) $("modeSelect").value = cfg.mode === "launch" ? "launch" : "attach";
    if (document.activeElement !== $("mediaInput")) $("mediaInput").value = cfg.media || "";
    fillSelect(
      $("reactionSelect"),
      (snapshot.reactions || []).map((reaction) => [reaction.id, `${reaction.group.toUpperCase()} · ${reaction.label}`]),
      cfg.react,
    );
    const reaction = (snapshot.reactions || []).find((item) => item.id === cfg.react);
    setText($("reactTag"), reaction ? reaction.group.toUpperCase() : "—");
    const profile = (reaction?.profiles || []).find((item) => item.id === cfg.react_profile);
    setText($("reactHintShort"), `${profile ? `${profile.label} · ` : ""}${reaction?.audio ? "audio" : "video"}`);
    if (document.activeElement !== $("strength")) $("strength").value = String(Math.round((Number(cfg.react_amount) || 0) * 100));
    setText($("strengthOut"), String(Math.round((Number(cfg.react_amount) || 0) * 100)));
    setSwitch($("autoLux"), Boolean(cfg.auto_lux));
    updateLuxReadout();
    fillSelect($("colorMode"), (snapshot.color_modes || []).map((mode) => [mode.id, mode.label]), cfg.react_color_mode);
    setText($("colorModeTag"), String(cfg.react_color_mode || "bands").toUpperCase());
    setSwitch($("whiteLeds"), Boolean(cfg.white_leds));
    fillSelect($("sampling"), SAMPLING_OPTIONS, cfg.sampling || "auto");
    setText($("samplingTag"), `${String(cfg.sampling || "auto").toUpperCase()} · ${String(cfg.layout || "auto").toUpperCase()}`);
    fillSelect($("styleSelect"), (snapshot.styles || []).map((style) => [style, style]), cfg.style);
    setText($("styleTag"), String(cfg.style || "").toUpperCase());
    if (document.activeElement !== $("brightness")) $("brightness").value = String(Math.round(Number(cfg.brightness ?? 100)));
    setText($("brightnessVal"), String(Math.round(Number(cfg.brightness ?? 100))));
    const vibrance = Number(cfg.vibrance ?? 1);
    if (document.activeElement !== $("vibrance")) $("vibrance").value = String(Math.round(clamp(vibrance, 0.1, 4) * 10));
    setText($("vibranceVal"), `${vibrance.toFixed(1)}×`);
    setSwitch($("dryRun"), Boolean(cfg.dry_run));
    const lua = snapshot.lua || {};
    setText($("luaTag"), lua.installed ? (lua.stale ? "stale" : "installed") : "missing");
    renderPalette();
  }

  function setSwitch(node, on) {
    node.classList.toggle("on", Boolean(on));
    setAttr(node, "aria-checked", String(Boolean(on)));
  }

  // ---------------------------------------------------------------- mixer

  function vfMarkup(options) {
    const { min, max, step, value, reset, label, mix = false, bipolar = false } = options;
    const attrs = [];
    if (options.ip) attrs.push(`data-fader-ip="${esc(options.ip)}"`);
    if (options.group) attrs.push(`data-fader-group="${esc(options.group)}"`);
    if (options.master) attrs.push(`data-fader-master="1"`);
    return `<div class="vf${mix ? " mix" : ""}${bipolar ? " bipolar" : ""}" role="slider" aria-orientation="vertical" tabindex="0" aria-label="${esc(label)}" data-min="${min}" data-max="${max}" data-step="${step}" data-value="${value}" data-reset="${reset}" ${attrs.join(" ")} aria-valuemin="${min}" aria-valuemax="${max}" aria-valuenow="${value}">
      <div class="vf-body"><div class="vf-track"></div><div class="vf-fill"></div><div class="vf-cap"></div></div>
    </div>`;
  }

  function vfPaint(vf) {
    const min = Number(vf.dataset.min);
    const max = Number(vf.dataset.max);
    const value = Number(vf.dataset.value);
    const pos = max === min ? 0 : clamp(((value - min) / (max - min)) * 100, 0, 100);
    vf.style.setProperty("--pos", `${pos.toFixed(3)}%`);
    setAttr(vf, "aria-valuenow", String(value));
    const fill = vf.querySelector(".vf-fill");
    if (!fill) return;
    if (vf.classList.contains("bipolar")) {
      fill.style.bottom = `${Math.min(pos, 50).toFixed(3)}%`;
      fill.style.height = `${Math.abs(pos - 50).toFixed(3)}%`;
    } else {
      fill.style.bottom = "0%";
      fill.style.height = `${pos.toFixed(3)}%`;
    }
  }

  function vfInit(root) {
    root.querySelectorAll(".vf").forEach((vf) => {
      vf.value = Number(vf.dataset.value);
      vfPaint(vf);
    });
  }

  function vfSet(vf, next, emit = true) {
    const min = Number(vf.dataset.min);
    const max = Number(vf.dataset.max);
    const step = Number(vf.dataset.step) || 1;
    let value = min + Math.round((Number(next) - min) / step) * step;
    value = clamp(Number(value.toFixed(6)), min, max);
    // Quantized value unchanged: no writes, no input event.
    if (Number(vf.dataset.value) === value) return value;
    vf.dataset.value = String(value);
    vf.value = value;
    vfPaint(vf);
    if (emit) vf.dispatchEvent(new Event("input", { bubbles: true }));
    return value;
  }

  function vfFromPointer(vf, clientY) {
    const body = vf.querySelector(".vf-body") || vf;
    const rect = body.getBoundingClientRect();
    if (!rect.height) return Number(vf.dataset.value);
    const min = Number(vf.dataset.min);
    const max = Number(vf.dataset.max);
    const ratio = 1 - (clientY - rect.top) / rect.height;
    return min + clamp(ratio, 0, 1) * (max - min);
  }

  function channelStrip(light) {
    const group = groupOfIp(light.ip);
    const base = baseDim(light);
    const channel = document.createElement("div");
    channel.className = "channel child" + (light.ip === state.selectedIp ? " selected" : "") + (light.enabled ? "" : " off");
    channel.dataset.ip = light.ip;
    channel.tabIndex = 0;
    channel.innerHTML = `
      <div class="ch-head">
        <span class="ch-dot" data-c="${colorOf(light)}"></span>
        <span class="ch-name">${esc(light.name || light.ip)}</span>
        <button class="power ${light.state ? "on" : ""}" data-power-ip="${esc(light.ip)}" aria-label="Power ${esc(light.name || light.ip)}" aria-pressed="${Boolean(light.state)}"><i></i></button>
      </div>
      <div class="ch-zone">${group ? `${esc(group.name)} · ` : ""}${esc(light.zone || "auto")} · ${esc(light.ip)}</div>
      <div class="fader-row">
        <div class="meter"><i data-meter-ip="${esc(light.ip)}"></i></div>
        ${vfMarkup({ min: 10, max: 100, step: 1, value: base, reset: 62, label: `${light.name || light.ip} dimming`, mix: true, ip: light.ip })}
      </div>
      <div class="ch-val" data-dim-val="${esc(light.ip)}">${base}</div>
      <div class="ch-btns">
        <button class="${state.bulbSolo.has(light.ip) ? "on" : ""}" data-bulb-solo="${esc(light.ip)}" aria-pressed="${state.bulbSolo.has(light.ip)}" title="Solo ${esc(light.name || light.ip)}" aria-label="Solo ${esc(light.name || light.ip)}">S</button>
        <button class="${state.bulbMute.has(light.ip) ? "on" : ""}" data-bulb-mute="${esc(light.ip)}" aria-pressed="${state.bulbMute.has(light.ip)}" title="Mute ${esc(light.name || light.ip)}" aria-label="Mute ${esc(light.name || light.ip)}">M</button>
        <button class="swatch" data-bulb-color="${esc(light.ip)}" data-c="${colorOf(light)}" title="Colour ${esc(light.name || light.ip)}" aria-label="Colour ${esc(light.name || light.ip)}"></button>
      </div>`;
    return channel;
  }

  function groupStrip(group) {
    const ui = group.ui;
    const strip = document.createElement("div");
    strip.className = "channel group" + (ui.collapsed ? " collapsed" : "") + (groupAudible(group.name) ? "" : " off");
    strip.dataset.group = group.name;
    strip.style.setProperty("--c", group.color);
    strip.innerHTML = `
      <div class="ch-head">
        <button class="collapse" data-group-fold="${esc(group.name)}" aria-expanded="${!ui.collapsed}" title="${ui.collapsed ? "Expand" : "Collapse"} ${esc(group.name)}" aria-label="${ui.collapsed ? "Expand" : "Collapse"} ${esc(group.name)}">${ui.collapsed ? "▸" : "▾"}</button>
        <span class="group-dot"></span>
        <span class="ch-name">${esc(group.name)}</span>
        <button class="power ${ui.on ? "on" : ""}" data-group-power="${esc(group.name)}" aria-label="Power ${esc(group.name)}" aria-pressed="${ui.on}"><i></i></button>
      </div>
      <div class="ch-zone">group · ${group.ips.length} ${group.ips.length === 1 ? "bulb" : "bulbs"}</div>
      <div class="fader-row">
        <div class="meter"><i data-group-meter="${esc(group.name)}"></i></div>
        ${vfMarkup({ min: 0, max: 100, step: 1, value: group.dim, reset: 100, label: `${group.name} group brightness`, mix: true, group: group.name })}
      </div>
      <div class="ch-val" data-group-val="${esc(group.name)}">${group.dim}</div>
      <div class="ch-btns">
        <button class="${ui.solo ? "on" : ""}" data-group-solo="${esc(group.name)}" aria-pressed="${ui.solo}">S</button>
        <button class="${ui.mute ? "on" : ""}" data-group-mute="${esc(group.name)}" aria-pressed="${ui.mute}">M</button>
        <button class="swatch" data-group-edit="${esc(group.name)}" data-c="${group.color}" title="Edit ${esc(group.name)}"></button>
      </div>`;
    return strip;
  }

  function syncFader(vf, value) {
    if (!vf) return;
    if (Number(vf.dataset.value) === Number(value)) return;
    vf.dataset.value = String(value);
    vfPaint(vf);
  }

  function syncChannelValues(root) {
    root.querySelectorAll(".channel.child[data-ip]").forEach((channel) => {
      const light = lightByIp(channel.dataset.ip);
      if (!light) return;
      const base = baseDim(light);
      channel.classList.toggle("selected", light.ip === state.selectedIp);
      channel.classList.toggle("off", !light.enabled);
      setColor(channel.querySelector(".ch-dot"), colorOf(light));
      const power = channel.querySelector("[data-power-ip]");
      if (power) {
        power.classList.toggle("on", Boolean(light.state));
        setAttr(power, "aria-pressed", String(Boolean(light.state)));
      }
      syncFader(channel.querySelector(".vf"), base);
      const val = channel.querySelector("[data-dim-val]");
      if (val && val.textContent !== String(base)) val.textContent = String(base);
      const solo = channel.querySelector("[data-bulb-solo]");
      if (solo) {
        const on = state.bulbSolo.has(light.ip);
        solo.classList.toggle("on", on);
        setAttr(solo, "aria-pressed", String(on));
      }
      const mute = channel.querySelector("[data-bulb-mute]");
      if (mute) {
        const on = state.bulbMute.has(light.ip);
        mute.classList.toggle("on", on);
        setAttr(mute, "aria-pressed", String(on));
      }
      const swatch = channel.querySelector("[data-bulb-color]");
      if (swatch) {
        setColor(swatch, colorOf(light));
        if (swatch.title !== colorOf(light)) swatch.title = colorOf(light);
      }
    });
    root.querySelectorAll(".channel.group[data-group]").forEach((strip) => {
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
      syncFader(strip.querySelector(".vf"), group.dim);
      const val = strip.querySelector("[data-group-val]");
      if (val && val.textContent !== String(group.dim)) val.textContent = String(group.dim);
      const solo = strip.querySelector("[data-group-solo]");
      if (solo) {
        solo.classList.toggle("on", Boolean(ui.solo));
        setAttr(solo, "aria-pressed", String(Boolean(ui.solo)));
      }
      const mute = strip.querySelector("[data-group-mute]");
      if (mute) {
        mute.classList.toggle("on", Boolean(ui.mute));
        setAttr(mute, "aria-pressed", String(Boolean(ui.mute)));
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
    if (vfDrag) return;
    const root = $("channelList");
    const list = uiGroups();
    const entries = [];
    for (const group of list) {
      entries.push(["group", group.name, group.color, group.ui.collapsed, group.ips]);
      if (group.ui.collapsed) continue;
      for (const ip of group.ips) {
        const light = lightByIp(ip);
        if (light) entries.push(["light", light.ip, light.name || light.ip, light.zone || "auto"]);
      }
    }
    for (const light of ungrouped()) entries.push(["light", light.ip, light.name || light.ip, light.zone || "auto"]);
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
    } else if (!sameRender(root, key)) {
      const nodes = [];
      for (const group of list) {
        nodes.push(groupStrip(group));
        if (group.ui.collapsed) continue;
        for (const ip of group.ips) {
          const light = lightByIp(ip);
          if (light) nodes.push(channelStrip(light));
        }
      }
      for (const light of ungrouped()) nodes.push(channelStrip(light));
      mountNodes(root, nodes, key);
      vfInit(root);
      paintColors(root);
    }
    syncChannelValues(root);
    const master = $("masterFader");
    const dims = lights().map((light) => baseDim(light));
    const average = dims.length ? Math.round(dims.reduce((sum, value) => sum + value, 0) / dims.length) : 100;
    if (!vfDrag || vfDrag.dataset.faderMaster !== "1") {
      syncFader(master, average);
      const out = $("masterVal");
      if (out.textContent !== String(average)) out.textContent = String(average);
    }
  }

  // -------------------------------------------------------------- actions

  function canSend(ip) {
    const group = groupOfIp(ip);
    if (group && !groupAudible(group.name)) return false;
    if (state.bulbMute.has(ip)) return false;
    if (state.bulbSolo.size && !state.bulbSolo.has(ip)) return false;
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

  async function setBulbDim(ip, base) {
    const light = lightByIp(ip);
    if (!light) return;
    const effective = effectiveDim(light, base);
    const node = document.querySelector(`[data-dim-val="${CSS.escape(ip)}"]`);
    if (node) node.textContent = String(base);
    await sendControl(ip, { brightness: effective });
  }

  async function setGroupDim(name, value) {
    const group = groupByName(name);
    if (!group) return;
    const dim = clamp(Math.round(Number(value) || 0), 0, 100);
    // Capture the untrimmed bulb dims before the new trim lands in the
    // snapshot, or baseDim would divide the old output by the new trim.
    const bases = new Map();
    for (const ip of group.ips) {
      const light = lightByIp(ip);
      if (light) bases.set(ip, baseDim(light));
    }
    const snapshot = state.snapshot;
    if (snapshot) {
      snapshot.config.group_dims = snapshot.config.group_dims || {};
      snapshot.config.group_dims[name] = dim;
    }
    document.querySelectorAll(`[data-group-val="${CSS.escape(name)}"]`).forEach((node) => { node.textContent = String(dim); });
    document.querySelectorAll(`[data-group-dim="${CSS.escape(name)}"]`).forEach((node) => {
      if (node !== document.activeElement) node.value = String(dim);
    });
    const fader = document.querySelector(`.channel.group[data-group="${CSS.escape(name)}"] .vf`);
    if (fader) {
      fader.dataset.value = String(dim);
      vfPaint(fader);
    }
    await action("/api/group", { name, dim }, null);
    for (const ip of group.ips) {
      const light = lightByIp(ip);
      if (!light || !canSend(ip)) continue;
      const base = bases.get(ip) ?? baseDim(light);
      const effective = clamp(Math.round(base * dim / 100), 10, 100);
      await api("/api/control", { target: ip, brightness: effective }).catch(() => {});
    }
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
    const on = !lights().some((light) => light.state);
    await action("/api/control", { target: "all", power: on }, `All bulbs ${on ? "on" : "off"}`, $("masterPower"));
  }

  let vfDrag = null;
  document.addEventListener("pointerdown", (event) => {
    const vf = event.target.closest?.(".vf");
    if (!vf || event.button !== 0) return;
    event.preventDefault();
    vf.focus({ preventScroll: true });
    vfSet(vf, vfFromPointer(vf, event.clientY));
    vfDrag = vf;
  });
  window.addEventListener("pointermove", (event) => {
    if (!vfDrag) return;
    vfSet(vfDrag, vfFromPointer(vfDrag, event.clientY));
  });
  const endVfDrag = () => {
    if (!vfDrag) return;
    const vf = vfDrag;
    vfDrag = null;
    commitVf(vf);
  };
  window.addEventListener("pointerup", endVfDrag);
  window.addEventListener("pointercancel", endVfDrag);

  function commitVf(vf) {
    const value = Number(vf.dataset.value);
    if (vf.dataset.faderIp) {
      setBulbDim(vf.dataset.faderIp, value);
      return;
    }
    if (vf.dataset.faderGroup) {
      setGroupDim(vf.dataset.faderGroup, value);
      return;
    }
    if (vf.dataset.faderMaster) {
      $("masterVal").textContent = String(value);
      sendControl("all", { brightness: value }, null);
    }
  }

  const FOCUSABLE = 'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
  let dialogReturnFocus = null;

  function activeDialog() {
    return ["groupEditor", "sceneEditor", "setupEditor", "logEditor"]
      .map((id) => $(id))
      .find((node) => node && !node.classList.contains("hidden")) || null;
  }

  function showDialog(id) {
    const dialog = $(id);
    if (!dialog) return;
    dialogReturnFocus = document.activeElement;
    const app = document.querySelector(".app");
    if (app) app.inert = true;
    dialog.classList.remove("hidden");
  }

  function hideDialog(id) {
    const dialog = $(id);
    if (!dialog || dialog.classList.contains("hidden")) return;
    dialog.classList.add("hidden");
    const app = document.querySelector(".app");
    const stillOpen = activeDialog();
    if (app) app.inert = Boolean(stillOpen);
    if (stillOpen) return;
    const back = dialogReturnFocus;
    dialogReturnFocus = null;
    if (back && back !== document.body && document.contains(back)) back.focus();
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
      toast("Give the group a name.", true);
      return;
    }
    const ips = [...document.querySelectorAll("#groupMembers input:checked")].map((input) => input.value);
    if (!ips.length) {
      toast("Pick at least one bulb.", true);
      return;
    }
    const data = await action("/api/group", {
      name,
      previous: dialog.previous || "",
      ips,
      color: dialog.color,
      dim: groupByName(dialog.previous || name)?.dim ?? 100,
    }, null, $("groupSave"));
    if (!data) return;
    if (dialog.previous && dialog.previous !== name) {
      delete state.groupUi[dialog.previous];
      saveJson(GROUP_UI_KEY, state.groupUi);
    }
    closeGroupEditor();
    toast(dialog.previous ? `Group “${name}” saved` : `Group “${name}” created`);
    renderAll();
  }

  async function deleteGroup(name) {
    if (!window.confirm(`Delete the group “${name}”? The bulbs stay paired.`)) return;
    const data = await action("/api/group", { name, delete: true }, `Deleted group “${name}”`);
    if (!data) return;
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
      toast("Give the scene a name.", true);
      return;
    }
    const data = await action("/api/scene/save", { name }, `Scene “${name}” captured`, $("sceneSave"));
    if (!data) return;
    hideDialog("sceneEditor");
    state.scene.playing = name;
    for (const group of uiGroups()) state.scene.groups[group.name] = name;
    renderAll();
  }

  async function deleteScene(name) {
    if (!window.confirm(`Delete the scene “${name}”?`)) return;
    const data = await action("/api/scene/delete", { name }, `Deleted scene “${name}”`);
    if (!data) return;
    if (state.scene.playing === name) state.scene.playing = null;
    for (const group of uiGroups()) if (state.scene.groups[group.name] === name) delete state.scene.groups[group.name];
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
    }, "Look setup saved", $("setupSave"));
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

  function syncEqFromSnapshot(force = false) {
    const cfg = config();
    if (!force && state.eq.pending) return;
    const server = (state.snapshot?.bands || []).map((band) => ({ ...band }));
    const signature = JSON.stringify(server.map((band) => [band.freq, band.type, band.gain, band.q, band.slope, band.enabled, band.solo, band.color]));
    if (force || !state.eq.bands.length || signature !== state.eq.signature) {
      state.eq.bands = server.map((band) => ({ ...band }));
      state.eq.signature = signature;
    }
    state.eq.scale = clamp(Number(cfg.react_eq_scale ?? 100), 0, 200);
    state.eq.adaptive = cfg.react_eq_adaptive !== false;
    state.eq.selected = clamp(state.eq.selected, 0, Math.max(0, state.eq.bands.length - 1));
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
      // Selection may have moved without a structural change (e.g. the
      // re-find after a save): keep the .selected class in step in place.
      host.querySelectorAll(".eq-band.selected").forEach((node) => node.classList.remove("selected"));
      host.querySelector(`.eq-band[data-band-index="${state.eq.selected}"]`)?.classList.add("selected");
      eqBands().forEach((_, index) => syncBandDom(index));
      return;
    }
    const html = eqBands().map((band, index) => {
      const cut = EQ_CUT_TYPES.has(band.type);
      const icon = EQ_ICONS[band.type] || EQ_ICONS.bell;
      return `<div class="eq-band${index === state.eq.selected ? " selected" : ""}${band.enabled === false ? " off" : ""}${cut ? " cut" : ""}" data-band-index="${index}" tabindex="0">
        <button class="band-power ${band.enabled === false ? "" : "on"}" data-band-power="${index}" title="Enable or mute band ${index + 1}" aria-label="Band ${index + 1} power" aria-pressed="${band.enabled !== false}">●</button>
        <button class="type-btn" data-band-type="${index}" title="${esc(TYPE_LABEL[band.type] || band.type)} — click to cycle the shape" aria-label="Band ${index + 1} shape ${esc(TYPE_LABEL[band.type] || band.type)}"><svg viewBox="0 0 24 14" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round">${icon}</svg></button>
        <span class="read"><span class="freq" data-band-freq="${index}">${esc(fmtFreq(band.freq))} Hz</span><span class="gain" data-band-gain="${index}">${eqBandGainText(band)}</span></span>
        <button class="slope-btn" data-band-slope="${index}" title="Slope — click to cycle" aria-label="Band ${index + 1} slope ${Number(band.slope) || 24} dB">${Number(band.slope) || 24}</button>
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
    if (freq) setText(freq, `${fmtFreq(band.freq)} Hz`);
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
      const isActive = Number(button.dataset.count) === bands.length;
      button.classList.toggle("on", isActive);
      setAttr(button, "aria-pressed", String(isActive));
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
      const disabled = false;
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

  // The EQ save payload is captured immutably at schedule time — complete
  // values — so a later selection change (which re-derives the working
  // copy) can never rewrite what a pending or in-flight save will POST.
  // There is a single scope here, so no live-state fallback is kept.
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

  function fireEqSave() {
    const captured = state.eq.pendingSave;
    if (!captured) return;
    state.eq.pendingSave = null;
    persistEq(captured);
  }

  function scheduleEqSave(delay = 380) {
    state.eq.pendingSave = captureGlobalEqPayload();
    window.clearTimeout(state.eq.scheduled);
    state.eq.pending = true;
    state.eq.scheduled = window.setTimeout(fireEqSave, delay);
  }

  async function persistEq(captured) {
    if (!captured) return;
    // The core keeps bands sorted by frequency, so a drag can change the
    // index of the selected band. Remember which frequency was selected and
    // re-find it once the saved snapshot comes back.
    const selectedFreq = captured.selectedFreq;
    const payload = {
      react_eq: captured.bands,
      react_eq_bands: captured.bands.length,
      react_eq_scale: captured.scale,
      react_eq_adaptive: captured.adaptive,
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
    // shapes the cut curves)/selection/size, drag state and meter
    // levels mean the previous frame is still on the canvas. Meter levels
    // are quantized to whole dB in the key: sub-dB wobble is invisible at
    // these heights, so this is a deliberate frame-equality approximation,
    // not an exact one.
    const drawKey = JSON.stringify([
      state.eq.signature, state.eq.selected,
      state.eq.scale, state.eq.adaptive, config().react_eq_enabled !== false,
      canvas.clientWidth, canvas.clientHeight,
      state.eq.dragging ? [state.eq.dragging.index, state.eq.dragging.mode] : null,
      eqBands().map((band) => [band.freq, band.gain, band.q, band.slope, band.enabled, band.type, band.color]),
      (state.meter.bands || []).map((value) => (Number.isFinite(Number(value)) ? Math.round(Number(value)) : null)),
    ]);
    if (drawKey === eqDrawKey && canvas.width) return;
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
    eqDrawKey = drawKey;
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
      mode: event.altKey || event.button === 2 ? "q" : "xy",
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
      band.q = clamp(drag.startQ * Math.pow(2, (-(point.y - drag.startY) / 90) * fine), 0.1, 18);
    } else {
      const targetFreq = freqFromX(point.x, drag.width);
      const ratio = targetFreq / clamp(drag.startFreq, F_MIN, F_MAX);
      band.freq = clamp(drag.startFreq * Math.pow(ratio, fine), F_MIN, F_MAX);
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
    const changed =
      (Number(band.gain) || 0) !== (Number(drag.startGain) || 0) ||
      Number(band.freq) !== Number(drag.startFreq) ||
      Number(band.q) !== Number(drag.startQ);
    if (!changed) return;
    scheduleEqSave();
  }

  function eqWheel(event) {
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

  function syncCompFromSnapshot() {
    const cfg = config();
    if (!knobDrag) {
      for (const key of Object.keys(COMP_DEFAULTS)) {
        const value = Number(cfg[`react_${key}`]);
        if (Number.isFinite(value)) state.comp[key] = value;
      }
    }
    const compOn = cfg.react_comp_enabled !== false;
    $("compDevice").classList.toggle("off", !compOn);
    $("compPower").classList.toggle("on", compOn);
    setAttr($("compPower"), "aria-pressed", String(compOn));
    const dynamics = state.snapshot?.dynamics || [];
    fillSelect($("compPreset"), [["custom", "Custom"], ...dynamics.map((preset) => [preset.id, preset.label])], presetForDynamics(dynamics));
    fillSelect($("compAuto"), [["off", "Off"], ...(state.snapshot?.auto_modes || []).map((mode) => [mode.id, mode.label])], cfg.react_auto || "off");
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

  // A debounced save captures the complete values at schedule time; the
  // timer writes exactly those, never whatever state.comp later holds.
  let compTimer = 0;
  let compPending = null;

  function captureCompSave() {
    return {
      react_threshold: state.comp.threshold,
      react_attack: state.comp.attack,
      react_release: state.comp.release,
      react_punch: state.comp.punch,
    };
  }

  function flushCompPending() {
    window.clearTimeout(compTimer);
    const pending = compPending;
    compPending = null;
    if (!pending) return;
    action("/api/config", pending, null);
  }

  function saveComp() {
    compPending = captureCompSave();
    window.clearTimeout(compTimer);
    compTimer = window.setTimeout(flushCompPending, 320);
  }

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
    const on = config().react_comp_enabled !== false;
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
    const cells = [];
    const corner = document.createElement("div");
    corner.className = "map-cell corner";
    corner.title = "Filled dot: band assigned to the bulb · outline: unused band";
    corner.innerHTML = '<span class="corner-title">BAND → BULB</span><span class="map-legend"><i class="dot solid"></i>assigned</span><span class="map-legend"><i class="dot empty"></i>unused</span>';
    cells.push(corner);
    bands.forEach((band, index) => {
      const cell = document.createElement("div");
      cell.className = "map-cell freq";
      cell.innerHTML = `<small>${index + 1}</small>${esc(fmtFreq(band.freq))}`;
      cells.push(cell);
    });
    const total = lamps.length;
    lamps.forEach((lamp, lampIndex) => {
      const label = lamp.name || lamp.ip;
      const name = document.createElement("div");
      name.className = "map-cell name";
      name.dataset.mapLamp = String(lampIndex);
      name.style.setProperty("--c", "#2dd4bf");
      name.innerHTML = `<span class="dot" data-c="${colorOf(lightByIp(lamp.ip))}"></span>${esc(label)}`;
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
        cells.push(cell);
      });
    });
    const key = JSON.stringify({
      bands: bands.map((band) => band.freq),
      lamps: lamps.map((lamp) => [lamp.ip, lamp.name || lamp.ip]),
      active: Boolean(config().react_active_bands),
    });
    if (mountNodes(grid, cells, key)) {
      grid.style.gridTemplateColumns = `150px repeat(${Math.max(1, bands.length)}, minmax(0, 1fr))`;
      paintColors(grid);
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
    specNodeCache.spec.forEach((bar, index) => {
      if (!bar) return;
      const level = Number(levels[index]);
      const height = Number.isFinite(level) ? clamp((level + 60) / 60, 0.02, 1) * 100 : 2;
      const next = `${height.toFixed(1)}%`;
      if (bar.style.height !== next) bar.style.height = next;
    });
    specNodeCache.tband.forEach((bar, index) => {
      if (!bar) return;
      const level = Number(levels[index]);
      const height = Number.isFinite(level) ? clamp((level + 60) / 60, 0.05, 1) * 100 : 4;
      const next = `${height.toFixed(0)}%`;
      if (bar.style.height !== next) bar.style.height = next;
    });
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
    renderInspector();
    renderChannels();
    renderSessionBoard();
  }

  const drawerQuery = window.matchMedia("(max-width: 1180px)");
  let drawerReturnFocus = null;

  function setDrawer(open) {
    const browser = $("browser");
    if (!browser) return;
    if (!drawerQuery.matches) {
      browser.classList.remove("open");
      browser.inert = false;
      browser.removeAttribute("aria-hidden");
      drawerReturnFocus = null;
      return;
    }
    browser.classList.toggle("open", open);
    if (open) {
      if (!drawerReturnFocus) drawerReturnFocus = document.activeElement;
      browser.inert = false;
      browser.removeAttribute("aria-hidden");
      const target = browser.querySelector('[role="tab"][aria-selected="true"]') || browser.querySelector("input, button, select");
      if (target) target.focus();
    } else {
      browser.inert = true;
      browser.setAttribute("aria-hidden", "true");
      const back = drawerReturnFocus;
      drawerReturnFocus = null;
      if (back && back !== document.body && document.contains(back)) back.focus();
    }
  }

  function syncDrawerMode() {
    const browser = $("browser");
    if (!browser) return;
    if (drawerQuery.matches) {
      setDrawer(browser.classList.contains("open"));
    } else {
      browser.classList.remove("open");
      browser.inert = false;
      browser.removeAttribute("aria-hidden");
      drawerReturnFocus = null;
    }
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
    if (drawerQuery.matches && !browser.classList.contains("open")) {
      setDrawer(true);
    } else if (focus) {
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
  }

  function toggleGroupFlag(name, key) {
    const ui = groupUi(name);
    ui[key] = !ui[key];
    saveJson(GROUP_UI_KEY, state.groupUi);
    renderBrowserLights();
    renderGroupList();
    renderChannels();
    renderSessionBoard();
  }

  async function setAllEnabled(enabled) {
    const map = {};
    for (const light of lights()) map[light.ip] = { enabled };
    if (!Object.keys(map).length) return;
    await action("/api/config", { lights: map }, enabled ? "All bulbs included" : "No bulbs included");
  }

  function bindBrowser() {
    on("search", "input", filterLights);
    on("browseBtn", "click", () => setDrawer(!$("browser").classList.contains("open")));
    on("browserClose", "click", () => setDrawer(false));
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
      const power = event.target.closest("[data-power-ip]");
      if (power) {
        event.stopPropagation();
        toggleBulbPower(power.dataset.powerIp);
        return;
      }
      const head = event.target.closest(".group-row");
      if (head) {
        toggleGroupCollapsed(head.dataset.group);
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
    on("groupList", "click", (event) => {
      const fold = event.target.closest("[data-group-fold]");
      if (fold) return toggleGroupCollapsed(fold.dataset.groupFold);
      const edit = event.target.closest("[data-group-edit]");
      if (edit) return groupEdit(edit.dataset.groupEdit);
      const power = event.target.closest("[data-group-power]");
      if (power) return setGroupPower(power.dataset.groupPower, !groupUi(power.dataset.groupPower).on);
      const solo = event.target.closest("[data-group-solo]");
      if (solo) return toggleGroupFlag(solo.dataset.groupSolo, "solo");
      const mute = event.target.closest("[data-group-mute]");
      if (mute) return toggleGroupFlag(mute.dataset.groupMute, "mute");
      const bulb = event.target.closest("[data-select-ip]");
      if (bulb) return selectIp(bulb.dataset.selectIp);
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
    on("saveSceneBtn", "click", sceneEditor);
    on("sceneCancel", "click", () => hideDialog("sceneEditor"));
    on("sceneSave", "click", saveScene);
    on("sceneName", "keydown", (event) => {
      if (event.key === "Enter") saveScene();
    });
    on("stopScenes", "click", () => {
      state.scene.playing = null;
      state.scene.groups = {};
      renderSessionBoard();
      renderSceneList();
      toast("Scene state cleared");
    });
    on("sceneBoard", "click", (event) => {
      const clip = event.target.closest("[data-scene-apply]");
      if (!clip) return;
      applyScene(clip.dataset.sceneApply, clip.dataset.sceneTarget || "all");
    });
    on("sceneList", "click", (event) => {
      const apply = event.target.closest("[data-scene-apply]");
      if (apply) return applyScene(apply.dataset.sceneApply, "all");
      const remove = event.target.closest("[data-scene-delete]");
      if (remove) return deleteScene(remove.dataset.sceneDelete);
    });
  }

  function bindColors() {
    on("addColorBtn", "click", async () => {
      const value = window.prompt("Hex color to save, for example #ff8800");
      if (!value) return;
      await action("/api/color", { hex: value.trim() }, "Color saved");
    });
    on("colorList", "click", async (event) => {
      const chip = event.target.closest("[data-color]");
      if (!chip) return;
      if (event.altKey) {
        await action("/api/color", { hex: chip.dataset.color, remove: true }, `Removed ${chip.dataset.color}`);
        return;
      }
      const target = state.selectedIp || "all";
      await sendControl(target, { hex: chip.dataset.color, brightness: Number(chip.dataset.brightness) || 100 }, `Color ${chip.dataset.color}`);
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
  }

  function bindTransport() {
    on("playBtn", "click", () => action("/api/start", {}, "Ambilight started", $("playBtn")));
    on("stopBtn", "click", () => action("/api/stop", {}, "Ambilight stopped", $("stopBtn")));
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
    on("strength", "input", () => { $("strengthOut").textContent = $("strength").value; });
    on("strength", "change", () => patchConfig({ react_amount: Number($("strength").value) / 100 }));
    on("autoLux", "click", () => patchConfig({ auto_lux: !config().auto_lux }));
    on("colorMode", "change", () => patchConfig({ react_color_mode: $("colorMode").value }));
    on("whiteLeds", "click", () => patchConfig({ white_leds: !config().white_leds }));
    on("sampling", "change", () => patchConfig({ sampling: $("sampling").value }));
    on("styleSelect", "change", () => patchConfig({ style: $("styleSelect").value }));
    on("brightness", "input", () => { $("brightnessVal").textContent = $("brightness").value; });
    on("brightness", "change", () => patchConfig({ brightness: Number($("brightness").value) }));
    on("vibrance", "input", () => { $("vibranceVal").textContent = `${(Number($("vibrance").value) / 10).toFixed(1)}×`; });
    on("vibrance", "change", () => patchConfig({ vibrance: Number($("vibrance").value) / 10 }));
    on("dryRun", "click", () => patchConfig({ dry_run: !config().dry_run }));
  }

  function bindInspector() {
    on("bulbDim", "input", () => { $("bulbDimOut").value = $("bulbDim").value; });
    on("bulbDim", "change", () => {
      if (!state.selectedIp) return;
      setBulbDim(state.selectedIp, Number($("bulbDim").value));
    });
    on("bulbZone", "change", () => {
      if (!state.selectedIp) return;
      action("/api/light", { ip: state.selectedIp, zone: $("bulbZone").value === "auto" ? "" : $("bulbZone").value }, "Zone saved");
    });
    on("bulbEnabled", "change", () => {
      if (!state.selectedIp) return;
      action("/api/light", { ip: state.selectedIp, enabled: $("bulbEnabled").checked }, $("bulbEnabled").checked ? "Bulb included" : "Bulb excluded");
    });
    on("bulbForget", "click", async () => {
      const light = selectedLight();
      if (!light) return;
      if (!window.confirm(`Forget ${light.name || light.ip}? The bulb keeps its current color.`)) return;
      await action("/api/light/delete", { ip: light.ip }, `Forgot ${light.name || light.ip}`);
    });
    on("bulbGroupSelect", "change", () => {
      if (!state.selectedIp) return;
      const value = $("bulbGroupSelect").value;
      if (value === "__new__") {
        $("bulbGroupSelect").value = groupOfIp(state.selectedIp)?.name || "";
        groupEdit(null, [state.selectedIp]);
        return;
      }
      assignGroup(state.selectedIp, value);
    });
    on("groupJump", "click", () => openBrowserTab("groups"));
  }

  function bindMixer() {
    const previewGroupDim = (name, value) => {
      document.querySelectorAll(`[data-group-val="${CSS.escape(name)}"]`).forEach((node) => { node.textContent = String(value); });
      document.querySelectorAll(`[data-group-dim="${CSS.escape(name)}"]`).forEach((node) => {
        if (node !== document.activeElement && node.type === "range") node.value = String(value);
      });
      const fader = document.querySelector(`.channel.group[data-group="${CSS.escape(name)}"] .vf`);
      if (fader && fader !== vfDrag) {
        fader.dataset.value = String(value);
        vfPaint(fader);
      }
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
        const ip = bulbSolo.dataset.bulbSolo;
        if (state.bulbSolo.has(ip)) state.bulbSolo.delete(ip);
        else state.bulbSolo.add(ip);
        renderChannels();
        return;
      }
      const bulbMute = event.target.closest("[data-bulb-mute]");
      if (bulbMute) {
        const ip = bulbMute.dataset.bulbMute;
        if (state.bulbMute.has(ip)) state.bulbMute.delete(ip);
        else state.bulbMute.add(ip);
        renderChannels();
        return;
      }
      const swatch = event.target.closest("[data-bulb-color]");
      if (swatch) {
        selectIp(swatch.dataset.bulbColor);
        $("manualColor").click();
        return;
      }
      const channel = event.target.closest(".channel.child");
      if (channel) selectIp(channel.dataset.ip);
    });
    on("masterPower", "click", toggleMasterPower);
    on("masterAll", "click", () => sendControl("all", { brightness: Number($("masterFader").dataset.value) }, "All bulbs set"));
  }

  function bindDevices() {
    on("eqPower", "click", () => {
      patchConfig({ react_eq_enabled: config().react_eq_enabled === false }, null);
      state.eq.pending = true;
      window.setTimeout(() => { state.eq.pending = false; }, 700);
    });
    on("compPower", "click", () => patchConfig({ react_comp_enabled: config().react_comp_enabled === false }));
    document.querySelectorAll("[data-count]").forEach((button) => {
      button.addEventListener("click", () => setBandCount(Number(button.dataset.count)));
    });
    on("eqDetect", "change", () => patchConfig({ react_active_bands: $("eqDetect").checked }));
    on("eqScale", "input", () => {
      state.eq.scale = Number($("eqScale").value);
      setText($("eqScaleOut"), `${Math.round(state.eq.scale)}%`);
      drawEq();
    });
    on("eqScale", "change", () => { state.eq.scale = Number($("eqScale").value); scheduleEqSave(60); });
    on("eqAdaptive", "click", () => {
      state.eq.adaptive = !state.eq.adaptive;
      renderEqControls();
      drawEq();
      scheduleEqSave(60);
    });
    on("eqSolo", "click", () => {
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
      band.freq = clamp(rowDrag.freq * Math.pow(2, ((saved.clientX - rowDrag.startX) / 100) * fine), F_MIN, F_MAX);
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
    const endRowDrag = () => {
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
      scheduleEqSave();
    };
    window.addEventListener("pointerup", endRowDrag);
    window.addEventListener("pointercancel", endRowDrag);

    // EQ graph direct manipulation
    on("eqCanvas", "pointerdown", (event) => {
      if (event.button === 1) return;
      startEqDrag(event);
    });
    window.addEventListener("pointermove", moveEqDrag);
    window.addEventListener("pointerup", endEqDrag);
    window.addEventListener("pointercancel", endEqDrag);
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
        state.eq.knobDrag = { key, startY: event.clientY, value: Number(band[key]) || 0 };
        event.preventDefault();
      });
      knob.addEventListener("dblclick", (event) => {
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
        scheduleEqSave();
      });
      knob.addEventListener("wheel", (event) => {
        const band = currentBand();
        if (!band) return;
        const key = knob.dataset.eqknob;
        event.preventDefault();
        const dir = event.deltaY < 0 ? 1 : -1;
        const step = eqKnobStep(key);
        if (key === "freq") band.freq = clamp(band.freq * Math.pow(2, dir * step), F_MIN, F_MAX);
        if (key === "gain") band.gain = clamp(round1(band.gain + dir * step), -18, 18);
        if (key === "q") band.q = clamp(round1(band.q * Math.pow(2, dir * step)), 0.1, 18);
        syncBandDom(state.eq.selected);
        renderEqControls();
        drawEq();
        scheduleEqSave(260);
      }, { passive: false });
      // Keyboard mirror of the wheel/drag steps (Dynamics knob map):
      // arrows one step, Shift fine (x0.2), PageUp/PageDown ten steps,
      // Home/End to the knob range ends.
      knob.addEventListener("keydown", (event) => {
        const key = knob.dataset.eqknob;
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
        scheduleEqSave();
      });
    });
    const applyKnobDrag = () => {
      const drag = state.eq.knobDrag;
      const saved = state.eq.knobEvent;
      if (!drag || !saved) return;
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
    const endKnobDrag = () => {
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
      scheduleEqSave();
    };
    window.addEventListener("pointerup", endKnobDrag);
    window.addEventListener("pointercancel", endKnobDrag);

    // Compressor controls
    on("compPreset", "change", () => {
      const preset = (state.snapshot?.dynamics || []).find((item) => item.id === $("compPreset").value);
      if (!preset) return;
      for (const key of ["threshold", "attack", "release", "punch"]) state.comp[key] = Number(preset[key]);
      syncKnobs();
      saveComp();
    });
    on("compAuto", "change", () => patchConfig({ react_auto: $("compAuto").value }));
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

    const vf = event.target.closest?.(".vf");
    if (vf) {
      const min = Number(vf.dataset.min);
      const max = Number(vf.dataset.max);
      const step = Number(vf.dataset.step) || 1;
      const current = Number(vf.dataset.value);
      const span = max - min;
      let next = null;
      if (event.key === "ArrowUp" || event.key === "ArrowRight") next = current + step * (event.shiftKey ? 10 : 1);
      else if (event.key === "ArrowDown" || event.key === "ArrowLeft") next = current - step * (event.shiftKey ? 10 : 1);
      else if (event.key === "Home") next = min;
      else if (event.key === "End") next = max;
      else if (event.key === "PageUp") next = current + span / 10;
      else if (event.key === "PageDown") next = current - span / 10;
      else return;
      event.preventDefault();
      vfSet(vf, next);
      window.clearTimeout(vf.keyTimer);
      vf.keyTimer = window.setTimeout(() => commitVf(vf), 260);
      return;
    }
    if (event.key === "Escape") {
      if (drawerQuery.matches && $("browser").classList.contains("open")) setDrawer(false);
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
    if (event.code && /^(Digit|Numpad)[1-9]$/.test(event.code)) {
      const light = lights()[Number(event.code.slice(-1)) - 1];
      if (light) selectIp(light.ip);
      return;
    }
    if (event.code === "KeyS" && !event.ctrlKey && !event.metaKey) {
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
      updateMeters();
      updateDynamicsReadout();
      updateMapper();
      updateSpec();
      drawScope();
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

  function bindGlobal() {
    bindBrowser();
    bindScenes();
    bindColors();
    bindTransport();
    bindLook();
    bindInspector();
    bindMixer();
    bindDevices();
    on("logBtn", "click", logEditor);
    on("logClose", "click", () => hideDialog("logEditor"));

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
    on("statusDot", "keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        crazyEasterEgg();
      }
    });
  }

  function boot() {
    bindGlobal();
    syncDrawerMode();
    if (drawerQuery.addEventListener) drawerQuery.addEventListener("change", syncDrawerMode);
    else drawerQuery.addListener(syncDrawerMode);
    paintColors();
    renderLook();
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
