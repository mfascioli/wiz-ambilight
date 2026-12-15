"""The panel must keep the Ableton-inspired control-surface language.

The shell follows the reviewed DAW restructure: a dark neutral rack with an
amber value colour and a teal signal path. Groups replaced rooms; the permanent
inspector is gone, so direct control lives in the track popover, the look
controls live in the Source module, and EQ, Dynamics, Mapper, the group bus and
the Color Shaper form one horizontal chain above the mixer. The browser,
session board, chain, mixer and status bar all stay on one screen.

These tests are the contract. They allow a restyle, but not a return to a
generic card dashboard, a Rooms workflow, or an EQ that only pretends to be
draggable.
"""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
CSS = (WEB / "style.css").read_text(encoding="utf-8")
HTML = (WEB / "index.html").read_text(encoding="utf-8")
JS = (WEB / "app.js").read_text(encoding="utf-8")
WEBUI = (ROOT / "webui.py").read_text(encoding="utf-8")
CORE = (ROOT / "mpv_ambilight.py").read_text(encoding="utf-8")
LUA = (ROOT / "lua" / "wiz_ambilight.lua").read_text(encoding="utf-8")


def root_tokens():
    tokens = {}
    for block in re.findall(r":root\s*\{(.*?)\}", CSS, re.S):
        for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", block):
            tokens[name] = value.strip()
    if not tokens:
        raise AssertionError("style.css has no :root token block")
    return tokens


TOKENS = root_tokens()


class PaletteTests(unittest.TestCase):
    def test_amber_is_the_value_colour(self):
        self.assertEqual(TOKENS["--amber"].lower(), "#fcbe11")

    def test_teal_marks_the_signal_path(self):
        self.assertEqual(TOKENS["--teal"].lower(), "#2dd4bf")

    def test_neutrals_are_ableton_dark(self):
        # R1b Apple mockup tokens: #08080A page, frost fills.
        for name, value in (
            ("--bg", "#08080a"),
            ("--app", "#08080a"),
            ("--panel", "rgba(255,255,255,.065)"),
            ("--panel-2", "rgba(255,255,255,.10)"),
            ("--well", "rgba(255,255,255,.08)"),
        ):
            with self.subTest(token=name):
                self.assertEqual(TOKENS[name].lower(), value)

    def test_outline_and_shadow_keep_the_mpv_config_roots(self):
        self.assertEqual(TOKENS["--line"].lower(), "rgba(255,255,255,.09)")
        self.assertIn("33000000", TOKENS["--shadow"].lower())

    def test_radii_are_graded_for_cards_panels_and_pills(self):
        self.assertEqual(TOKENS["--radius-card"].lower(), "24px")
        self.assertEqual(TOKENS["--radius-panel"].lower(), "12px")
        self.assertEqual(TOKENS["--radius-pill"].lower(), "999px")
        self.assertIn("border-radius: var(--radius-pill)", CSS)

    def test_old_purple_theme_is_gone(self):
        legacy = (
            "#ffb44d",
            "#ff7a59",
            "#0e0d12",
            "#1a1822",
            "#211f2b",
            "#2e2b3a",
            "#a39db4",
            "#6ee7a8",
            "#ff6b81",
        )
        for color in legacy:
            with self.subTest(color=color):
                self.assertNotIn(color, CSS.lower())

    def test_every_css_variable_is_defined(self):
        # A few custom properties are written per element by the panel at
        # runtime (colours, knob turn, fader position); everything else must
        # live in :root.
        dynamic = {"--c", "--c1", "--c2", "--turn", "--pos", "--live-angle", "--a", "--lvl"}
        defined = set(TOKENS)
        used = set(re.findall(r"var\((--[\w-]+)", CSS))
        self.assertEqual(used - defined - dynamic, set())


class TypographyTests(unittest.TestCase):
    def test_display_type_is_inter(self):
        self.assertIn("Inter", TOKENS["--display"])
        self.assertIn("Inter", TOKENS["--ui"])
        self.assertNotIn("Merriweather", CSS)

    def test_font_is_declared_and_served_from_the_panel(self):
        self.assertIn('font-family: "Inter"', CSS)
        self.assertIn('url("fonts/Inter-Variable.woff2")', CSS)
        self.assertIn("font-weight: 100 900", CSS)
        self.assertIn("/fonts/", WEBUI)
        self.assertIn("font-src 'self'", WEBUI)

    def test_font_file_is_bundled_with_its_ofl_licence(self):
        font = WEB / "fonts" / "Inter-Variable.woff2"
        licence = WEB / "fonts" / "Inter-OFL.txt"
        self.assertTrue(font.is_file(), "Inter-Variable.woff2 is not bundled")
        self.assertTrue(licence.is_file(), "the SIL OFL licence is missing")
        self.assertGreater(font.stat().st_size, 50_000)
        self.assertEqual(font.read_bytes()[:4], b"wOF2")
        self.assertFalse((WEB / "fonts" / "Merriweather-Bold.ttf").exists())

    def test_ui_labels_use_tracked_uppercase(self):
        self.assertIn("text-transform: uppercase", CSS)
        self.assertIn("letter-spacing: .14em", CSS)
        self.assertIn("--mono", TOKENS)
        self.assertIn("--ui", TOKENS)


class ShellTests(unittest.TestCase):
    def test_app_is_a_spine_tab_views_shell(self):
        # T1: left spine index + five tab views, full height, no topbar
        # or status footer surfaces.
        app_rule = CSS[CSS.index(".app {"):CSS.index("}", CSS.index(".app {"))]
        self.assertIn("grid-template-columns: 232px minmax(0, 1fr)", app_rule)
        self.assertIn("height: 100dvh", app_rule)
        for node in (
            'class="spine"',
            'class="shell-tabs spine-tabs"',
            'id="view-now"',
            'id="view-rooms"',
            'id="view-scenes"',
            'id="view-devices"',
            'id="view-mixer"',
            'class="devices-center"',
            'class="mixer panel"',
            'id="statusBar"',
        ):
            with self.subTest(node=node):
                self.assertIn(node, HTML)
        self.assertNotIn('class="transport"', HTML)
        self.assertNotIn('class="status"', HTML)
        # T1: the orb is the only transport toggle; views reserve its
        # footprint and the perimeter lights while sync runs.
        self.assertIn('class="orb" id="playBtn"', HTML)
        self.assertIn("--orb-reserve", TOKENS)
        self.assertIn(".app.live { box-shadow: inset 0 0 0 2px var(--amber); }", CSS)
        self.assertIn("spinePreviewMixer", HTML)
        self.assertLess(HTML.index('class="spine"'), HTML.index('id="view-now"'))
        self.assertLess(HTML.index('id="view-now"'), HTML.index('id="browser"'))
        self.assertLess(HTML.index('id="browser"'), HTML.index('id="view-scenes"'))
        self.assertLess(HTML.index('id="view-scenes"'), HTML.index('class="devices-center"'))
        self.assertLess(HTML.index('class="devices-center"'), HTML.index('class="mixer panel"'))

    def test_shell_tabs_and_now_view_are_wired(self):
        for tab in ("now", "rooms", "scenes", "mixer", "devices"):
            with self.subTest(tab=tab):
                self.assertIn(f'id="tab-{tab}"', HTML)
                self.assertIn(f'data-shell-tab="{tab}"', HTML)
                self.assertIn(f'aria-controls="view-{tab}"', HTML)
                self.assertIn(f'id="view-{tab}"', HTML)
                self.assertIn(f'aria-labelledby="tab-{tab}"', HTML)
        self.assertIn('aria-label="Views"', HTML)
        # T1 spine order is the book order: Studio (Devices) before Mixer.
        self.assertLess(HTML.index('id="tab-devices"'), HTML.index('id="tab-mixer"'))
        # The orb is the only transport toggle; stopBtn is retired.
        self.assertIn('class="orb" id="playBtn"', HTML)
        self.assertNotIn('id="stopBtn"', HTML)
        self.assertIn("nowEqCurveSig", JS)
        # Only Now starts visible; the other views carry hidden.
        for view in ("rooms", "scenes", "devices", "mixer"):
            with self.subTest(view=view):
                self.assertIn(f'id="view-{view}" role="tabpanel" aria-labelledby="tab-{view}" tabindex="0" hidden', HTML)
        self.assertNotIn('id="view-now" role="tabpanel" aria-labelledby="tab-now" tabindex="0" hidden', HTML)
        # Now summary sections and their real controls.
        for node in ("nowState", "nowHeroSub", "nowScene", "nowHero", "nowHeroChipText", "nowHeroRate", "nowPlayPause", "nowStop", "nowOnline", "nowRooms", "nowRoomsCount", "nowScenes", "nowScenesNote", "nowBrightness", "nowVibrance", "nowLightFoot", "nowEqCurve", "nowEqScope", "nowEqScopeWord", "nowEqNote", "nowChain", "nowMixer", "roomsStageTitle", "modeSelect", "reactionSelect"):
            with self.subTest(node=node):
                self.assertIn(f'id="{node}"', HTML)
        for function in ("openShellTab", "bindShellTabs", "setEqScope", "renderNow", "renderNowRooms", "renderNowScenes", "renderNowEq", "drawNowEqCurve", "renderNowChain", "renderNowMixer", "renderStageSummary"):
            with self.subTest(function=function):
                self.assertIn(f"function {function}", JS)
        self.assertIn("bindShellTabs();", JS)
        self.assertIn("data-now-group", JS)
        self.assertIn("applyScene(play.dataset.nowScenePlay", JS)
        self.assertIn("stopClips(stop.dataset.nowSceneStop)", JS)
        self.assertIn('patchConfig({ brightness: Number($("nowBrightness").value) })', JS)
        self.assertIn('patchConfig({ vibrance: Number($("nowVibrance").value) / 10 })', JS)
        # S1 Living Field: the Light Levels bank writes through the same
        # group-trim wiring as Rooms/Mixer; scene words derive through
        # deriveSceneCardState; EQ scope is a readout, not a selector.
        now_rooms = JS[JS.index("function renderNowRooms"):JS.index("function renderNowScenes")]
        self.assertIn('data-group-dim="${esc(g.name)}"', now_rooms)
        self.assertIn('data-group-val="${esc(g.name)}"', now_rooms)
        now_scenes = JS[JS.index("function renderNowScenes"):JS.index("function renderNowSliders")]
        self.assertIn("deriveSceneCardState(scene, states, trackPlayingFor(scene))", now_scenes)
        self.assertNotIn('id="nowEqGlobal"', HTML)
        self.assertNotIn('id="nowEqGroup"', HTML)
        self.assertIn('id="nowEqScope" class="now-eqscope" data-now-goto="devices"', HTML)
        self.assertIn("--radius-field", TOKENS)
        self.assertIn("--radius-tile", TOKENS)
        self.assertIn("--space-2", TOKENS)
        self.assertIn(".shell-tabs", CSS)
        self.assertIn(".view[hidden]", CSS)
        self.assertIn("-apple-system", TOKENS["--ui"])

    def test_rooms_detail_panel_and_full_device_list(self):
        # R2/S2: Rooms is a plan of group territories with the selected
        # bulb's bench under it; the track popover is conserved intact.
        for node in ("roomsDetail", "roomsDetailBody"):
            with self.subTest(node=node):
                self.assertIn(f'id="{node}"', HTML)
        # S2: plan first, group cards under it, bench last.
        self.assertLess(HTML.index('id="roomsStageTiles"'), HTML.index('id="roomsStageGroups"'))
        self.assertLess(HTML.index('id="roomsStageGroups"'), HTML.index('id="roomsDetail"'))
        for function in ("bulbStateWord", "renderBulbDetail"):
            with self.subTest(function=function):
                self.assertIn(f"function {function}", JS)
        for word in ('"On"', '"Standby"', '"Muted"', '"Solo"', '"Held"', '"Offline"'):
            with self.subTest(word=word):
                self.assertIn(word, JS)
        # Hardware fields only when the light object carries them.
        self.assertIn('if (light.model) rows.push(["Model", light.model]);', JS)
        self.assertIn("light.rssi != null", JS)
        self.assertIn("`${light.rssi} dBm`", JS)
        self.assertIn("Open track controls", JS)
        self.assertIn('on("roomsDetail"', JS)
        # The trim is the existing group-dim preview/commit wiring.
        self.assertIn('data-group-dim="${esc(trimGroup.name)}"', JS)
        self.assertIn('data-group-val="${esc(trimGroup.name)}"', JS)
        self.assertIn("Group trim", JS)
        # Honest empty states with the Scan / New group way out.
        self.assertIn("No bulbs in this group yet.", JS)
        self.assertIn("No groups yet. Use <b>+ New group</b>", JS)
        self.assertIn("Use <b>Scan</b> in the browser to find them.", JS)
        # S2 bench: switches with words, swatches, membership, range order
        # — each routed to the setter that already owns it.
        bench = JS[JS.index("function renderBulbDetail"):JS.index("function renderStageSummary")]
        for needle in ('role="switch"', "data-bench-power", "data-bench-flag", "data-bench-color", "data-bench-group", "data-range-move", "Level is track gain only", "track?.level", "data-bench-picker", "data-bench-whitetemp", "data-bench-wizscene", "data-bench-wizspeed", "data-bench-zone", "data-bench-enabled", "data-bench-enable-all", "data-bench-identify", "data-bench-forget"):
            with self.subTest(bench=needle):
                self.assertIn(needle, bench)
        self.assertIn("toggleBulbPower(benchPower.dataset.benchPower)", JS)
        self.assertIn("toggleTrackFlag(benchFlag.dataset.benchFlagIp, benchFlag.dataset.benchFlag)", JS)
        self.assertIn("assignGroup(benchGroup.dataset.benchGroupIp, benchGroup.dataset.benchGroup)", JS)
        self.assertIn("moveRangeLight(rangeMove.dataset.rangeMove, Number(rangeMove.dataset.rangeDirection))", JS)
        # Bench swatches hold with the saved brightness (shaper pattern),
        # never a momentary sendControl.
        self.assertIn('aria-label="Hold ${esc(item.hex)} on ${esc(name)}', bench)
        self.assertIn("return holdTrack(lamp.ip, hexValue, Number(saved?.brightness) || Number(lamp.dimming) || 100);", JS)
        self.assertNotIn("sendControl(benchColor.dataset.benchColorIp", JS)
        self.assertIn('on("roomsDetail", "input"', JS)
        self.assertIn('on("roomsDetail", "change"', JS)
        # T2: the bench Forget is an inline two-step armed in place.
        self.assertIn('benchForget.dataset.armed !== "1"', JS)
        # S2 plan: zones flow in normal layout. T2: a tile click only
        # selects the bulb (the bench below shows it); the track popover
        # opens solely from the bench button, never from a tile. The
        # browser fold is gone.
        stage = JS[JS.index("function renderStageSummary"):JS.index("function renderTrackPopover")]
        self.assertIn('class="plan-zones"', stage)
        self.assertIn("data-stage-group", stage)
        # Zone pressed/ring state follows selectedGroup itself, and the
        # whole zone header row routes through the same delegation.
        self.assertIn("state.selectedGroup === zone.name", stage)
        self.assertIn('<header class="plan-zone-head" data-stage-group=', stage)
        browser = JS[JS.index("function renderBrowserLights"):JS.index("function lightRow")]
        self.assertNotIn("data-group-fold", browser)
        # The browser Devices list carries all six modules, and a click
        # jumps through the chain rail instead of scrolling in place.
        self.assertIn('["groupDevice", "04", "GROUP BUS"', JS)
        self.assertIn('["shaperDevice", "05", "COLOR SHAPER"', JS)
        self.assertIn("chainDevices().indexOf(jump.dataset.deviceJump)", JS)
        self.assertIn("jumpDevice(index)", JS)
        # S2: bench under the plan at full width; zones and tiles flow
        # in normal layout (flex-wrap inside the zone cell).
        self.assertIn(".rooms-detail { width: 100%;", CSS)
        self.assertIn(".rooms-detail-open {\n  min-height: 44px;", CSS)
        self.assertIn(".plan-zones { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));", CSS)
        self.assertIn(".plan-zone-tiles { display: flex; flex-wrap: wrap;", CSS)
        self.assertIn(".bench-grid { display: grid;", CSS)
        self.assertIn(".bench-grid { grid-template-columns: 1fr; }", CSS)
        # T2: the bench's absorbed direct section flows and stacks too.
        self.assertIn(".bench-direct-grid { display: grid;", CSS)
        self.assertIn(".bench-direct-grid { grid-template-columns: minmax(0, 1fr); }", CSS)
        self.assertIn('data-bulb-tile="${esc(ip)}"', stage)
        self.assertIn("selectIp(tile.dataset.bulbTile)", JS)
        # R2b: the detail signature is computed before any HTML is built,
        # the watts value ticks through a directed node update, and the
        # signature carries what the card shows (group on-flag included).
        detail = JS[JS.index("function renderBulbDetail"):JS.index("function renderStageSummary")]
        self.assertLess(detail.index("const sig ="), detail.index("const html ="))
        self.assertNotIn("light.power ?? null", detail)
        self.assertIn("groupUi(group.name).on", detail)
        self.assertIn("rooms-detail-power", JS)
        self.assertIn(".rooms-detail-power", JS)
        # The hardware list rounds watts to display precision in its key.
        self.assertIn("round1(Number(light.power))", JS)
        # The tiles signature carries the orb colour it paints.
        self.assertIn("colorOf(l)]", JS)
        # One word precedence: disabled reads Off before Muted everywhere.
        word_fn = JS[JS.index("function bulbStateWord"):JS.index("function renderBulbDetail")]
        self.assertLess(word_fn.index("light.enabled === false"), word_fn.index('"Muted"'))
        # R2b a11y: 44px trim hit height scoped to the detail, the exact
        # visible label as aria-label, and % valuetext from the preview.
        self.assertIn('.rooms-detail input[type="range"].gc-slider { height: 44px; min-height: 44px;', CSS)
        self.assertIn('aria-label="Group trim · ${esc(trimGroup.name)}"', JS)
        preview = JS[JS.index("const previewGroupDim"):JS.index("const onRange")]
        self.assertIn('setAttribute("aria-valuetext"', preview)
        # Browser Devices rows are legible without growing the row height.
        self.assertIn("font: 11px/1.2 var(--mono)", CSS)
        self.assertIn(".device-row .idx { color: var(--teal); font-size: 10px; }", CSS)
        self.assertIn(".device-row .scope-tag { margin-left: auto; color: var(--dim); font-size: 10px; }", CSS)

    def test_critical_ids_are_unique(self):
        ids = re.findall(r'id="([^"]+)"', HTML)
        self.assertEqual(len(ids), len(set(ids)))
        for critical in ("tab-devices", "tab-browser-devices", "view-devices", "devicesCenter", "browser", "sceneBoard", "channelList", "statusBar", "eqScopeGroup"):
            with self.subTest(critical=critical):
                self.assertEqual(ids.count(critical), 1)

    def test_devices_layout_is_the_signal_waterfall(self):
        # S4 studio layout: sticky chapter index over six full-width
        # terraces in signal order inside one scroller.
        self.assertIn('class="studio-index"', HTML)
        self.assertIn('id="devicesCenter"', HTML)
        self.assertNotIn('class="devices-rail"', HTML)
        self.assertNotIn('class="devices-bottom"', HTML)
        order = [HTML.index(f'id="{device}"') for device in ("sourceDevice", "eqDevice", "compDevice", "mapperDevice", "groupDevice", "shaperDevice")]
        self.assertEqual(order, sorted(order))
        center = CSS[CSS.index(".devices-center {"):CSS.index(".devices-center .device {")]
        self.assertIn("overflow-y: auto", center)
        self.assertIn(".flow-arrow {", CSS)
        self.assertIn(".devices-center .device {\n  flex: none;", CSS)
        for device in ("sourceDevice", "eqDevice", "compDevice", "mapperDevice", "groupDevice", "shaperDevice"):
            with self.subTest(device=device):
                self.assertIn(f'id="{device}"', HTML)

    def test_devices_interior_distributes_every_module_height(self):
        # R4: no module keeps a dead middle — every body distributes its
        # full height, and the rail targets/sync stay honest.
        # EQ: the band readout is a 24px strip (it used to inherit the
        # generic dev-body flex:1 and swallow the graph's height), the
        # strip labels are 11px on tiles wide enough to hold them.
        self.assertIn(".eq-device .band-detail {", CSS)
        self.assertIn("min-height: 24px", CSS)
        self.assertIn(".eq-band .freq { font: 11px/1.2", CSS)
        self.assertIn(".eq-band .gain { font: 11px/1.2", CSS)
        self.assertIn("flex: 1 1 96px; min-width: 96px;", CSS)
        # The read cell drops the Hz suffix (the unit lives in the knob
        # header); the full value with unit stays in the title.
        self.assertIn('title="${esc(fmtFreq(band.freq))} Hz"', JS)
        self.assertNotIn("setText(freq, `${fmtFreq(band.freq)} Hz`)", JS)
        self.assertIn('setText(freq, String(fmtFreq(band.freq)))', JS)
        # Dynamics: knob rows distribute, preset/auto anchored at the
        # bottom of the knobs column (ids unchanged, setters untouched).
        self.assertIn("grid-template-rows: repeat(2, minmax(0, 1fr)) auto auto", CSS)
        self.assertIn(".comp-tools {", CSS)
        self.assertLess(HTML.index('id="knobs"'), HTML.index('id="compPreset"'))
        self.assertLess(HTML.index('id="compPreset"'), HTML.index('class="comp-note"'))
        # Group members stretch over the middle but cap at 88px, and the
        # shaper rows distribute with space-evenly over the body height.
        self.assertIn(".gb-members button {", CSS)
        self.assertIn("flex: 1 0 auto; max-height: 88px;", CSS)
        self.assertIn(".shp-knobs { display: flex; flex-direction: column; justify-content: space-evenly;", CSS)
        # Dynamics preset/auto selects keep a 32px target in their scope.
        self.assertIn(".comp-tools select {\n  height: 32px; min-height: 32px;", CSS)
        # T4: the path nodes are 56px targets across the full bar width,
        # and the jump pin survives the smooth scroll it starts, so
        # aria-current lands correctly.
        jump_rule = CSS[CSS.index(".chain-jump button {"):CSS.index(".chain-jump button b")]
        self.assertIn("min-height: 56px;", jump_rule)
        self.assertIn('id="studioSentence"', HTML)
        self.assertIn('class="eq-scopebar"', HTML)
        self.assertIn('id="eqScopeConsequence"', HTML)
        self.assertNotIn('class="eq-scope"', HTML)
        self.assertIn("let chainJumpTimer = null;", JS)
        self.assertIn("if (chainJumpTimer) {", JS)
        self.assertIn('center.addEventListener("wheel", clearJumpPin', JS)
        self.assertIn('center.addEventListener("touchstart", clearJumpPin', JS)

    def test_chain_has_visible_navigation(self):
        # S4: the rail arrows are gone; the sticky chapter index (same
        # chainJump ids/wiring) plus Alt+0–5 carry the jump behaviour.
        for control in ("chain", "chainJump"):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', HTML)
        self.assertNotIn('id="chainPrev"', HTML)
        self.assertNotIn('id="chainNext"', HTML)
        for index, device in enumerate(
            ("sourceDevice", "eqDevice", "compDevice", "mapperDevice", "groupDevice", "shaperDevice")
        ):
            with self.subTest(device=device):
                self.assertIn(f'data-chain-jump="{device}"', HTML)
                self.assertIn(f"<b>{index:02d}</b>", HTML)
        self.assertIn(".studio-index {", CSS)
        self.assertIn("scrollIntoView", JS)
        self.assertIn('setAttr(button, "aria-current"', JS)
        self.assertIn("function jumpDevice", JS)
        self.assertIn("function syncChainArrows", JS)

    def test_transport_has_stop_play_media_and_perf(self):
        for control in (
            "statusDot",
            "syncLabel",
            "syncMeta",
            "playBtn",
            "mediaName",
            "cpuVal",
            "ramVal",
            "udpVal",
            "versionBadge",
            "demoBadge",
            "quitBtn",
        ):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', HTML)
        self.assertIn('aria-label="Play sync"', HTML)
        self.assertIn('id="orbLabel"', HTML)
        self.assertNotIn('id="stopBtn"', HTML)

    def test_browser_has_three_tabs_and_a_search_field(self):
        for tab in ("lights", "groups", "devices"):
            with self.subTest(tab=tab):
                self.assertIn(f'data-tab="{tab}"', HTML)
                self.assertIn(f'data-panel="{tab}"', HTML)
        for control in ("search", "scanBtn", "browserCount"):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', HTML)
        self.assertIn("Search lights, groups, devices", HTML)

    def test_session_board_is_scenes_by_groups_by_tracks(self):
        for control in ("sceneBoard", "sceneStatus", "captureSceneBtn", "stopScenes"):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', HTML)
        board = JS[JS.index("function renderSessionBoard"):JS.index("function applyScene")]
        for token in ("group-head", "group-clip", "scene-cell name", "GRP", "stop-clip"):
            with self.subTest(token=token):
                self.assertIn(token, board)
        self.assertIn("scenes × groups × tracks", HTML)

    def test_scene_horizons_sit_above_the_canonical_board(self):
        # S3/T3: one gradient poster per scene in a flowing grid above
        # the board, under a sentence title derived from the real holds;
        # the board keeps every granular launch/stop below it. Posters
        # launch, stop this scene and delete through the R3 setters.
        self.assertIn('id="sceneCards"', HTML)
        self.assertIn('id="scenesSentence"', HTML)
        self.assertLess(HTML.index('id="sceneCards"'), HTML.index('id="sceneBoard"'))
        self.assertIn("function renderSceneCards", JS)
        self.assertIn("renderSceneCards();", JS)
        cards = JS[JS.index("function renderSceneCards"):JS.index("function syncBoardColors")]
        # Key first, like renderChannels: signature before any HTML.
        self.assertLess(cards.index("const sig ="), cards.index("const html ="))
        self.assertIn("sameRender(host, sig)", cards)
        self.assertIn("groupClipState(group, scene)", cards)
        self.assertIn("deriveSceneCardState(scene, states, trackPlayingFor(scene))", cards)
        self.assertIn("clipName()", cards)
        derive = JS[JS.index("function deriveSceneCardState"):JS.index("function renderSceneCards")]
        for word in ('"Playing"', '"Partial"', '"Not playing"'):
            with self.subTest(word=word):
                self.assertIn(word, derive)
        self.assertIn('data-scene-apply="${esc(scene.name)}"', cards)
        self.assertIn('data-scene-target="all"', cards)
        self.assertIn('data-scene-delete="${esc(scene.name)}"', cards)
        self.assertIn('data-scene-stop="${esc(scene.name)}"', cards)
        self.assertIn("Play everywhere", cards)
        self.assertIn("Stop this scene", cards)
        self.assertIn('aria-pressed="${playing}"', cards)
        self.assertNotIn("data-stop-target", cards)
        self.assertNotIn("stopClips", cards)
        # Delegation reuses the board setters; no per-card listeners. The
        # horizon Stop releases this scene's holds bulb by bulb, the same
        # stopClips route Now's stop-all uses.
        self.assertIn('on("sceneCards", "click"', JS)
        bind = JS[JS.index('on("sceneCards", "click"'):JS.index('on("sceneBoard", "click"')]
        self.assertIn("deleteScene(remove.dataset.sceneDelete)", bind)
        self.assertIn("applyScene(clip.dataset.sceneApply", bind)
        self.assertIn("stopClips(t.ip)", bind)
        # Horizons scroll internally; every action keeps a >=44px target.
        self.assertIn(".scene-horizons {", CSS)
        horizons_rule = CSS[CSS.index(".scene-horizons {"):CSS.index(".scene-horizon {")]
        self.assertIn("overflow-y: auto", horizons_rule)
        self.assertIn("display: grid", horizons_rule)
        self.assertIn(".scene-horizons { grid-template-columns: minmax(0, 1fr); }", CSS)
        self.assertIn(".horizon-play {\n  min-height: 48px;", CSS)
        self.assertIn(".horizon-stop, .horizon-delete {\n  min-height: 48px;", CSS)
        # Full-width bands carry the scene gradient; Delete is a ghost
        # pill on scrim, always visible, never reveal-only.
        self.assertIn(".scene-horizon {", CSS)
        self.assertIn("linear-gradient(100deg, var(--c1", CSS)
        delete_rule = CSS[CSS.index(".horizon-stop, .horizon-delete {"):CSS.index(".horizon-stop:hover")]
        self.assertIn("background: transparent", delete_rule)
        self.assertIn("border: 1px solid rgba(255,255,255,.45)", delete_rule)

    def test_snapshot_hash_ignores_only_the_documented_volatiles(self):
        # Behavioural: run the real snapshotHash/stableStringify block
        # from app.js under Node. Identical snapshots (modulo the
        # documented volatile paths) hash equal; any structural change
        # (config, group, light, hold) changes the hash; key order is
        # irrelevant because the stringify sorts keys.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        start = JS.index("const VOLATILE_SNAPSHOT_PATHS")
        end = JS.index("function applySnapshot")
        block = JS[start:end]
        harness = block + """
const base = {
  version: "1", demo: true,
  config: { react: "color", groups: { Walls: ["192.0.2.11"] }, brightness: 100 },
  lights: [{ ip: "192.0.2.11", name: "Left wall", on: true, dimming: 62, hex: "#ffbe78", power: 4.24 }],
  tracks: [{ ip: "192.0.2.11", gain: 1, hold: null, clip: null }],
  mix: { groups: { Walls: { gain: 1 } } },
  lux: { value: 120.5, age: 3.2, fresh: true },
  crazy: { active: true, remaining: 4.9, target: "all" },
  resources: { cpu: 1.2, ram_mb: 120.4, udp_kbps: 3.1, at: 111 },
  session: { running: false, log: ["boot"] },
};
const clone = (v) => JSON.parse(JSON.stringify(v));
const out = {};
const h0 = snapshotHash(base);
const shuffled = { session: base.session, resources: base.resources, crazy: base.crazy,
  lux: base.lux, mix: base.mix, tracks: base.tracks, lights: base.lights,
  config: { brightness: 100, groups: { Walls: ["192.0.2.11"] }, react: "color" },
  demo: true, version: "1" };
out.keyOrderSame = snapshotHash(shuffled) === h0;
const volatile = clone(base);
volatile.resources = { cpu: 9.9, ram_mb: 999.9, udp_kbps: 0, at: 222 };
volatile.lux = { value: 55.5, age: 99.9, fresh: false };
volatile.crazy = { active: true, remaining: 0.4, target: "all" };
out.volatileSame = snapshotHash(volatile) === h0;
out.powerTickSame = snapshotHash((() => { const v = clone(base); v.lights[0].power = 4.21; return v; })()) === h0;
out.powerStepDiffers = snapshotHash((() => { const v = clone(base); v.lights[0].power = 4.26; return v; })()) !== h0;
const cfg = clone(base); cfg.config.brightness = 90;
out.configDiffers = snapshotHash(cfg) !== h0;
const grp = clone(base); grp.config.groups = { Hall: ["192.0.2.11"] };
out.groupDiffers = snapshotHash(grp) !== h0;
const hold = clone(base); hold.tracks[0].hold = "Focus"; hold.tracks[0].clip = "Focus";
out.holdDiffers = snapshotHash(hold) !== h0;
const dim = clone(base); dim.lights[0].dimming = 63;
out.dimmingDiffers = snapshotHash(dim) !== h0;
console.log(JSON.stringify(out));
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "snaphash.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True,
                encoding="utf-8", timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        for case in ("keyOrderSame", "volatileSame", "powerTickSame"):
            with self.subTest(case=case):
                self.assertTrue(out[case])
        for case in ("powerStepDiffers", "configDiffers", "groupDiffers", "holdDiffers", "dimmingDiffers"):
            with self.subTest(case=case):
                self.assertTrue(out[case])

    def test_director_surface_in_source_terrace(self):
        # S5b: every new control/readout id exists exactly once.
        for node in (
            "directorEnabled", "directorSensitivity", "directorRate",
            "directorEffects", "directorEffectBreathing",
            "directorEffectCandle", "directorEffectHeartbeat",
            "directorEffectSuspense", "directorEffectBeat",
            "directorEffectFlash", "videoSource", "screenMonitor",
            "screenFps", "audioSource", "directorMood", "directorMoodTag",
        ):
            with self.subTest(node=node):
                self.assertEqual(HTML.count(f'id="{node}"'), 1)
        # director_audio_analyzer stays config-only in this pass.
        self.assertNotIn("directorAudioAnalyzer", HTML)
        self.assertIn("director_audio_analyzer is config-only", HTML)
        # Mood readouts are quiet text: never an aria-live region.
        self.assertNotIn('id="directorMood" aria-live', HTML)
        self.assertNotIn('id="directorMoodTag" aria-live', HTML)
        # S5b fix pins: content-sized Source header assigns, hero-chip
        # containment at <=720px (all chips), 24px controls >=761px,
        # dim placeholder, sensitivity aria-valuetext mirrors.
        self.assertIn(".source-device .dev-tools .assign { flex: 0 0 auto; }", CSS)
        narrow = CSS[CSS.index("@media (max-width: 720px)"):CSS.index(".ghost.on")]
        self.assertIn(".now-hero-chip { min-width: 0; max-width: 100%; overflow: hidden; text-overflow: ellipsis; }", narrow)
        self.assertIn("#directorMood { flex-basis: 100%; }", narrow)
        self.assertIn('.src-row select, .src-row input[type="text"] { height: 24px; }', CSS)
        self.assertIn(".src-row input::placeholder { color: var(--dim); }", CSS)
        self.assertIn('setAttr($("directorSensitivity"), "aria-valuetext"', JS)
        # Source/Reaction selects remain only in Now.
        self.assertEqual(HTML.count('id="modeSelect"'), 1)
        self.assertEqual(HTML.count('id="reactionSelect"'), 1)
        mode_at = HTML.index('id="modeSelect"')
        self.assertLess(mode_at, HTML.index('id="view-devices"'))
        self.assertLess(HTML.index('id="reactionSelect"'), HTML.index('id="view-devices"'))
        # Director rows live after Dry Run inside the Source device.
        source = HTML[HTML.index('id="sourceDevice"'):HTML.index('id="compDevice"')]
        self.assertLess(source.index('id="dryRun"'), source.index('id="directorEnabled"'))
        # Volatile directed updates: director joins the snapshot paths
        # and the skip branch calls the directed readout.
        self.assertIn('["resources", "lux", "director"]', JS)
        skip = JS[JS.index("function applySnapshot"):JS.index("function config()")]
        self.assertIn("updateDirectorReadout()", skip.split("lastSnapshotHash = hash")[0])
        self.assertIn("function updateDirectorReadout()", JS)
        readout = JS[JS.index("function updateDirectorReadout()"):JS.index("function renderSource()")]
        self.assertIn('setText($("directorMood")', readout)
        self.assertIn('setText($("directorMoodTag")', readout)
        # renderSource fills every new control from the snapshot config.
        render = JS[JS.index("function renderSource()"):JS.index("function openShellTab")]
        for fragment in (
            'setSwitch($("directorEnabled")',
            'setSwitch($("directorEffects")',
            'fillSelect($("directorRate")',
            'fillSelect($("videoSource")',
            'fillSelect($("screenFps")',
            'fillSelect($("audioSource")',
            '$("screenMonitor")',
            '"director_effect_breathing"',
            '"director_effect_flash"',
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, render)
        # Patch payloads carry the exact S5a keys.
        for key in (
            "director_enabled", "director_sensitivity", "director_rate_hz",
            "director_effects", "director_effect_breathing",
            "director_effect_candle", "director_effect_heartbeat",
            "director_effect_suspense", "director_effect_beat",
            "director_effect_flash", "video_source", "screen_monitor",
            "screen_fps", "audio_source",
        ):
            with self.subTest(key=key):
                self.assertIn(key, JS)

    def test_renderall_gates_view_owned_renders(self):
        # R6c: view-owned sub-renders run only for their view; entering a
        # tab force-renders its owners so nothing reads stale.
        render_all = JS[JS.index("function renderAll()"):JS.index("function renderTransport()")]
        for snippet in (
            'if (shellTab === "scenes")',
            "renderSessionBoard();",
            "renderSceneCards();",
            'if (shellTab === "mixer") renderChannels();',
            'if (shellTab === "devices") {',
            "renderEqControls();",
            "renderSpec();",
        ):
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, render_all)
        entry = JS[JS.index("function openShellTab"):JS.index("function bindShellTabs")]
        for snippet in (
            'if (tab === "mixer") renderChannels();',
            "renderSessionBoard();",
            "renderSceneCards();",
            "renderBrowserLights();",
            "syncChainArrows();",
        ):
            with self.subTest(entry=snippet):
                self.assertIn(snippet, entry)
        tick = JS[JS.index("async function meterTick()"):JS.index("let resizeTimer")]
        self.assertIn('if (shellTab === "rooms" || shellTab === "mixer") updateMeters();', tick)
        self.assertIn('if (shellTab === "devices") {', tick)
        spec = JS[JS.index("function updateSpec()"):JS.index("function renderLog")]
        self.assertIn('const inMixer = shellTab === "mixer";', spec)
        self.assertIn("specNodeCache.tband", spec)

    def test_device_rack_is_eq_comp_mapper_in_order(self):
        order = [
            HTML.index('id="eqDevice"'),
            HTML.index('id="compDevice"'),
            HTML.index('id="mapperDevice"'),
        ]
        self.assertEqual(order, sorted(order))
        for title in ("EQ", "DYNAMICS", "MAPPER", ">01<", ">02<", ">03<"):
            with self.subTest(title=title):
                self.assertIn(title, HTML)
        # The browser must not repeat the chain as a second signal-path list.
        self.assertNotIn("SIGNAL PATH", HTML)
        self.assertNotIn("routeEq", HTML)
        for power in ("eqPower", "compPower"):
            with self.subTest(power=power):
                self.assertIn(f'id="{power}"', HTML)
        mapper = HTML[HTML.index('id="mapperDevice"'):HTML.index('</article>', HTML.index('id="mapperDevice"'))]
        self.assertIn("READ ONLY", mapper)
        self.assertIn("power static", mapper)
        eq = HTML[HTML.index('id="eqDevice"'):HTML.index('</article>', HTML.index('id="eqDevice"'))]
        self.assertLess(eq.index('id="bandDetail"'), eq.index('class="eq-main'))
        self.assertNotIn("dev-sub", eq)
        self.assertNotIn("eqModeTag", eq)

    def test_the_chain_is_not_repeated_in_the_mixer(self):
        mixer = HTML[HTML.index('class="mixer panel"'):]
        self.assertNotIn("05 Color Shaper", mixer)

    def test_track_popover_source_and_activity_own_the_controls(self):
        for control in (
            "trackPopover",
            "trackPopoverTitle",
            "sourceDevice",
            "mediaInput",
            "reactionSelect",
            "strength",
            "autoLux",
            "colorMode",
            "palette",
            "whiteLeds",
            "brightness",
            "vibrance",
            "dryRun",
            "installBtn",
            "perfCanvas",
            "perfMpv",
            "perfPanel",
            "perfRam",
            "perfUdp",
        ):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', HTML)
        # The permanent inspector is gone: the look controls live in Source
        # and the direct controls live in the per-track popover.
        self.assertNotIn('class="inspector"', HTML)
        self.assertNotIn('class="panel bulb-panel"', HTML)
        popover = HTML[HTML.index('id="trackPopover"'):HTML.index('class="offline-banner')]
        for control in ("controlTargetSelect", "manualColor", "manualPower", "enableAllBtn"):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', popover)
        source = HTML[HTML.index('id="sourceDevice"'):HTML.index('id="compDevice"')]
        for control in ("strength", "autoLux", "colorMode", "palette", "whiteLeds", "brightness", "vibrance", "dryRun"):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', source)

    def test_mixer_has_group_channels_and_a_master(self):
        for control in (
            "channelList",
            "masterFader",
            "masterPower",
            "masterAll",
        ):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', HTML)
        self.assertIn("group trim × track level × master", HTML)
        # The quick mix widgets duplicated the mixer and the session board.
        self.assertNotIn("quickGroups", HTML)
        self.assertNotIn("quickScenes", HTML)
        # The input analyser is a read-only view of the same meter the mapper
        # consumes, not a second audio analysis pass.
        self.assertIn("INPUT ANALYSER", HTML)
        self.assertIn('id="specBars"', HTML)
        self.assertIn('id="inRms"', HTML)
        self.assertIn('id="inPeak"', HTML)
        self.assertIn('id="inCrest"', HTML)
        spec = JS[JS.index("function updateSpec"):JS.index("function renderLog")]
        self.assertIn("state.meter.bands", spec)
        # S5: group strips are shelves; bulb strips keep their class.
        self.assertIn('"mixer-shelf"', JS)
        self.assertIn('"channel child"', JS)
        # Order: analyser shelf, then group shelves, then master shelf.
        self.assertLess(HTML.index('id="specBars"'), HTML.index('id="channelList"'))
        self.assertLess(HTML.index('id="channelList"'), HTML.index('id="masterFader"'))
        master = CSS[CSS.index(".mixer-master-shelf {"):CSS.index("}", CSS.index(".mixer-master-shelf {"))]
        self.assertIn("border: 1px solid var(--amber)", master)
        # R5: the head carries a display-only master/holds summary, and
        # the strips grow inside the Mixer view with a two-line zone.
        self.assertIn('id="mixerStatus"', HTML)
        self.assertIn('id="mixerSentence"', HTML)
        channels = JS[JS.index("function renderChannels()"):JS.index("async function updateMix")]
        self.assertIn('setText(\n      $("mixerStatus")', channels)
        self.assertIn("Master ${gain}%", channels)
        self.assertIn("clipName()", channels)
        for rule in (
            ".mixer-shelf {",
            ".channel {\n  padding: 6px 8px;",
            ".bulb-row { display: flex; align-items: center; gap: 10px; min-width: 0; }",
            "input[type=\"range\"].mixer-range { height: 46px; min-height: 46px;",
            "#view-mixer .ch-zone { font-size: 10px;",
            ".spec { height: 152px;",
            ".input-stats { margin-left: auto; display: flex; gap: 12px; font-size: 11px;",
            ".mixer-master-shelf {",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, CSS)
        self.assertIn('class="ch-zone-a"', JS)
        self.assertIn('class="ch-zone-b"', JS)
        # Now mixer rows announce mute/solo coherently with the render.
        now_mixer = JS[JS.index("function renderNowMixer"):JS.index("function bulbStateWord")]
        self.assertIn('g.solo ? ", solo"', now_mixer)
        self.assertIn("g.mute, g.solo,", now_mixer)

    def test_mixer_track_fader_writes_the_mix_gain(self):
        self.assertIn("function setTrackGain", JS)
        commit = JS[JS.index("function commitVf"):JS.index("const FOCUSABLE")]
        self.assertIn("setTrackGain(vf.dataset.faderIp, value)", commit)
        self.assertNotIn("setBulbDim(vf.dataset.faderIp, value)", commit)
        self.assertIn('tracks: { [ip]: { gain: gain / 100 } }', JS)
        self.assertIn('data-gain-val', JS)
        self.assertIn("function setDirectDim", JS)
        self.assertIn('setDirectDim(state.popoverIp', JS)

    def test_color_shaper_reads_and_writes_track_values(self):
        shaper = JS[JS.index("function renderShaper"):JS.index("function setSwitch")]
        self.assertIn("track?.hue", shaper)
        self.assertIn("track?.sat", shaper)
        self.assertIn("track?.gain", shaper)
        # S4 micro: derived snapshot tracks expose `level`, not mix-entry
        # `gain`, so Level reads the persisted derived value as fallback.
        self.assertIn("track?.level", shaper)
        binding = JS[JS.index('on("shaperHue"'):JS.index("function bindMixer")]
        self.assertIn("tracks: { [lamp.ip]: { hue: value } }", binding)
        self.assertIn("tracks: { [lamp.ip]: { sat: value } }", binding)
        self.assertIn("tracks: { [lamp.ip]: { gain: value } }", binding)

    def test_master_controls_write_the_mix_master(self):
        self.assertIn('{ master: { gain: clamp(value, 0, 200) / 100 } }', JS)
        self.assertIn('{ master: { mute: !muted } }', JS)
        self.assertIn('updateMix({ master: { gain: 1 } }, "Master reset")', JS)
        self.assertNotIn('sendControl("all", { brightness:', JS)
        self.assertIn('data-min="0" data-max="200"', HTML)
        self.assertIn('id="masterAll" title="Reset master gain">RESET', HTML)

    def test_palette_marks_only_the_colours_the_mode_reads(self):
        # `single` uses A, `level` blends A into B, and the generated modes
        # ignore both. `range` no longer uses A/B at all: it owns eight
        # independent stops, so it renders its own editor instead of two chips.
        self.assertIn("const PALETTE_SLOTS", JS)
        for mode, slot in (
            ('single: { a: "single color", b: null }', "single"),
            ('level: { a: "soft color", b: "loud color" }', "level"),
        ):
            with self.subTest(mode=slot):
                self.assertIn(mode, JS)
        self.assertNotIn('range: { a: "low end"', JS)
        palette = JS[JS.index("function renderPalette"):JS.index("function savedColors")]
        self.assertIn("react_color_mode", palette)
        self.assertIn('if (mode === "range")', palette)
        self.assertIn('row.classList.toggle("hidden", !slots)', palette)
        self.assertIn("Alt-click sets the ${slots.b}", palette)

    def test_range_editor_exposes_eight_independent_stops(self):
        block = JS[JS.index("const RANGE_STOPS"):JS.index("function renderPalette")]
        for name in (
            "Sub-bass",
            "Bass",
            "Low-mid",
            "Mid",
            "High-mid",
            "Presence",
            "Brilliance",
            "Air",
        ):
            with self.subTest(stop=name):
                self.assertIn(name, block)
        for frequency in (
            '"20–60"',
            '"60–250"',
            '"250–500"',
            '"500–2k"',
            '"2–4k"',
            '"4–6k"',
            '"6–12k"',
            '"12–20k"',
        ):
            with self.subTest(frequency=frequency):
                self.assertIn(frequency, block)
        self.assertIn("const RANGE_FALLBACK", block)
        for color in (
            "#e53935",
            "#fb8c00",
            "#fdd835",
            "#7cb342",
            "#00acc1",
            "#1e88e5",
            "#5e35b1",
            "#8e24aa",
        ):
            with self.subTest(color=color):
                self.assertIn(color, block)
        self.assertIn('data-range-stop="${index}"', JS)
        self.assertIn('type="color"', JS)
        self.assertIn("Range stop ${index + 1}", JS)
        self.assertIn('data-range-move="${esc(light.ip)}"', JS)
        self.assertIn('"/api/range-order"', JS)
        # One change writes one index; the other seven come from the snapshot.
        self.assertIn("colors[index] = String(stop.value", JS)
        self.assertIn("patchConfig({ react_color_range: colors }", JS)
        self.assertIn(".range-strip", CSS)
        self.assertIn(".range-stop", CSS)
        self.assertIn(".range-order", CSS)
        self.assertIn("grid-template-columns: repeat(8, minmax(0, 1fr))", CSS)
        self.assertIn('input[type="color"]', CSS)

    def test_mapper_text_truncates_instead_of_widening_cells(self):
        mapper = JS[JS.index("function renderMapper"):JS.index("function updateMapper")]
        self.assertIn('class="map-name"', mapper)
        self.assertIn('class="map-freq"', mapper)
        self.assertIn("minmax(56px, 4.3fr)", mapper)
        self.assertNotIn("150px repeat(", mapper)
        self.assertIn(".map-cell.name .map-name", CSS)
        self.assertIn(".map-cell.freq .map-freq", CSS)
        # A narrow column hides the index instead of shrinking it into an
        # illegible glyph; the number stays in the cell tooltip.
        self.assertIn("@container (max-width: 6px) { .map-cell.freq small { display: none; } }", CSS)


class RestoredControlTests(unittest.TestCase):
    def test_direct_control_targets_all_groups_or_one_bulb(self):
        for control in (
            "controlTargetSelect",
            "manualPower",
            "manualColor",
            "manualHex",
            "manualColors",
            "whiteTemp",
            "whiteTempOut",
            "wizScene",
            "wizSpeed",
            "wizSpeedOut",
            "applyWizBtn",
            "enableAllBtn",
            "enableNoneBtn",
        ):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', HTML)
        for function in ("renderControl", "controlTarget", "controlTargetName", "controlTargetLights"):
            with self.subTest(function=function):
                self.assertIn(f"function {function}", JS)
        control = JS[JS.index("function controlTarget()"):JS.index("function renderControl")]
        self.assertIn('value === "all"', control)
        self.assertIn("group:", control)
        self.assertIn("state.control.target", control)
        self.assertIn("sendControl(controlTarget()", JS)
        self.assertIn("function setAllEnabled", JS)
        self.assertIn("All bulbs included", JS)

    def test_track_popover_owns_direct_color_and_power(self):
        # The permanent inspector is gone: the selected track keeps its direct
        # controls in the popover, so nothing is repeated.
        self.assertNotIn('class="manual panel"', HTML)
        self.assertNotIn('id="bulbColorInput"', HTML)
        self.assertNotIn('id="bulbPower"', HTML)
        self.assertNotIn('id="bulbPowerState"', HTML)
        self.assertIn('id="manualColor"', HTML)
        self.assertIn('id="manualPower"', HTML)
        panel = HTML[HTML.index('id="trackPopover"'):HTML.index('class="offline-banner')]
        for control in ("controlTargetSelect", "manualColor", "whiteTemp", "wizScene", "enableAllBtn"):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', panel)

    def test_setup_dialog_owns_advanced_look_fields(self):
        for control in (
            "setupBtn",
            "setupEditor",
            "setupLayout",
            "setupProfile",
            "setupTarget",
            "setupTargetOut",
            "setupFps",
            "setupFpsOut",
            "setupGrid",
            "setupBlock",
            "setupCapture",
            "setupLux",
            "setupSave",
            "setupCancel",
        ):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', HTML)
        self.assertIn("function setupEditor", JS)
        self.assertIn("function saveSetup", JS)
        save = JS[JS.index("async function saveSetup"):JS.index("function logEditor")]
        for key in (
            "layout",
            "react_profile",
            "react_target",
            "lux_target",
            "sampling_fps",
            "sampling_grid",
            "sampling_block",
            "sampling_capture",
        ):
            with self.subTest(key=key):
                self.assertIn(f"{key}:", save)
        self.assertIn("snapshot?.layouts", JS)
        self.assertIn("profiles.map", JS)

    def test_profile_lux_and_sampling_are_read_back(self):
        self.assertIn("reactHintShort", HTML)
        self.assertIn("luxReadout", HTML)
        self.assertIn("samplingTag", HTML)
        self.assertIn("profile ? `${profile.label} · `", JS)
        self.assertIn("snapshot.lux", JS)
        self.assertIn("luxTarget", JS)
        self.assertIn("String(cfg.layout || \"auto\").toUpperCase()", JS)

    def test_session_log_is_readable(self):
        for control in ("logBtn", "logEditor", "logView", "logClose"):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', HTML)
        self.assertIn("function logEditor", JS)
        self.assertIn("function renderLog", JS)
        self.assertIn("session?.log", JS)

    def test_track_popover_reports_metered_watts(self):
        self.assertIn('id="bulbWatts"', HTML)
        self.assertIn("Number.isFinite(watts)", JS)
        self.assertIn("${round1(watts)} W", JS)


class SessionClipTests(unittest.TestCase):
    def test_clip_state_comes_from_the_mix_not_a_client_cache(self):
        self.assertNotIn("state.scene", JS)
        self.assertIn("function trackClip(ip)", JS)
        self.assertIn("track && track.hold ? track.clip || null : null", JS)
        self.assertIn("function clipNames()", JS)
        self.assertIn("names.length === 1", JS)

    def test_partial_group_state_is_scoped_to_the_scene(self):
        self.assertIn("function groupClipState(group, scene)", JS)
        self.assertIn("groupClipState(group, scene)", JS)
        self.assertIn("label === scene.name", JS)
        self.assertIn('clipState === "some"', JS)
        self.assertIn(".clip.group-clip.partial", CSS)

    def test_scene_card_state_derivation_matches_now_tiles(self):
        # Behavioural: run the real deriveSceneCardState from app.js under
        # Node. Playing follows the Now tiles (any group fully playing),
        # so a single-group hold can never read Not playing with an
        # "on: <group>" scope. The decoupled case (playingFor false with
        # a group "all") cannot arise live — groupClipState reads the
        # same trackClip holds trackPlayingFor sees — and reads
        # conservatively as Not playing because the function requires
        # both signals.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        start = JS.index("function deriveSceneCardState")
        end = JS.index("function renderSceneCards")
        block = JS[start:end]
        harness = block + """
const scene = { name: "X" };
const cases = {
  singleAll: deriveSceneCardState(scene, ["all", "none", "none"], true),
  allAll: deriveSceneCardState(scene, ["all", "all", "all"], true),
  someGroup: deriveSceneCardState(scene, ["some", "none"], true),
  none: deriveSceneCardState(scene, ["none", "none"], false),
  allNoTrack: deriveSceneCardState(scene, ["all", "none"], false),
  allPlusSome: deriveSceneCardState(scene, ["all", "some"], true),
  someNoTrack: deriveSceneCardState(scene, ["some"], false),
  empty: deriveSceneCardState(scene, [], false),
};
console.log(JSON.stringify(cases));
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "scenecard.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True,
                encoding="utf-8", timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(out["singleAll"], {"word": "Playing", "playing": True, "anyAll": True, "anySome": False})
        self.assertEqual(out["allAll"]["word"], "Playing")
        self.assertTrue(out["allAll"]["playing"])
        self.assertEqual(out["someGroup"], {"word": "Partial", "playing": False, "anyAll": False, "anySome": True})
        self.assertEqual(out["none"], {"word": "Not playing", "playing": False, "anyAll": False, "anySome": False})
        self.assertEqual(out["allNoTrack"]["word"], "Not playing")
        self.assertFalse(out["allNoTrack"]["playing"])
        self.assertTrue(out["allNoTrack"]["anyAll"])
        # Playing outranks Partial, as on the Now tiles.
        self.assertEqual(out["allPlusSome"]["word"], "Playing")
        self.assertEqual(out["someNoTrack"]["word"], "Partial")
        self.assertEqual(out["empty"]["word"], "Not playing")

    def test_actions_are_queued_and_optimistic(self):
        self.assertIn("let actionQueue = Promise.resolve()", JS)
        self.assertNotIn("state.busy", JS)
        self.assertIn("actionQueue.then(task, task)", JS)
        self.assertIn("function toggleGroupFlag(name, key)", JS)
        self.assertIn("function toggleTrackFlag(ip, key)", JS)
        self.assertIn("bus[key] = !Boolean(bus[key])", JS)
        self.assertIn("track[key] = !Boolean(track[key])", JS)


class GroupTests(unittest.TestCase):
    def test_room_features_are_gone_and_rooms_names_the_view(self):
        # R1: the shell view is named Rooms (the groups of bulbs), but
        # no room entity, editor or target remains anywhere.
        for gone in (
            "newRoomBtn",
            "roomList",
            "roomEditor",
            "roomMembers",
            "renderRooms",
            "openRoomEditor",
            "Target this room",
        ):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, HTML)
                self.assertNotIn(gone, JS)
        self.assertIn('id="tab-rooms"', HTML)
        self.assertIn('id="view-rooms"', HTML)

    def test_groups_are_created_named_and_filled_by_the_user(self):
        for control in (
            "newGroupBtn",
            "groupList",
            "groupEditor",
            "groupName",
            "groupColors",
            "groupMembers",
            "groupSave",
            "groupDelete",
            "groupCount",
        ):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', HTML)
        self.assertIn("Groups are yours to name and fill", HTML)
        self.assertIn("A bulb can belong to one group", HTML)
        for function in ("groupEdit", "saveGroupEditor", "deleteGroup"):
            with self.subTest(function=function):
                self.assertIn(f"function {function}", JS)

    def test_group_bus_multiplies_the_track_level(self):
        self.assertIn("function groupBus", JS)
        self.assertIn("function groupAudible", JS)
        self.assertIn("function baseDim", JS)
        self.assertIn("function effectiveDim", JS)
        self.assertIn("group_dims", JS)
        self.assertIn("group_colors", JS)
        self.assertIn('data-group-dim', JS)
        self.assertIn('data-group-val', JS)
        self.assertIn("setGroupDim", JS)
        # The group fader writes only the persistent bus.
        group_setter = JS[JS.index("async function setGroupDim"):JS.index("async function setGroupPower")]
        self.assertIn("updateMix(", group_setter)
        self.assertIn("gain: dim / 100", JS)
        self.assertNotIn("/api/group", group_setter)
        self.assertNotIn("/api/control", group_setter)
        self.assertIn("group bus multiplies the bulb level", HTML)

    def test_group_config_is_backward_compatible(self):
        self.assertIn("def set_group", WEBUI)
        self.assertIn('"group_colors"', WEBUI)
        self.assertIn('"group_dims"', WEBUI)
        self.assertIn('config["groups"]', WEBUI)
        self.assertIn("GROUP_COLOR_PALETTE", CORE)
        self.assertIn("delete_light", WEBUI)

    def test_scene_apply_can_target_one_group(self):
        self.assertIn('target.startswith("group:")', WEBUI)
        self.assertIn("members = set(self.config[\"groups\"].get(group_name, []))", WEBUI)
        self.assertIn('group:${group.name}', JS)
        self.assertIn("launch.dataset.sceneTarget", JS)
        self.assertIn("clip.dataset.sceneTarget", JS)


class EqTests(unittest.TestCase):
    def test_eight_style_zones_are_present(self):
        for control in (
            "eqDevice",
            "eqPower",
            "eqCanvas",
            "eqBands",
            "eqAdaptive",
            "eqSolo",
            "eqScale",
            "eqScaleOut",
            "eqFreqOut",
            "eqGainOut",
            "eqQOut",
            "detailIndex",
            "detailShape",
            "detailFreq",
            "detailQ",
            "detailSlope",
            "detailGain",
            "detailLamp",
            "eqDetect",
            "eqAssign",
        ):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', HTML)
        for count in ("2", "4", "8", "16"):
            with self.subTest(count=count):
                self.assertIn(f'data-count="{count}"', HTML)
        self.assertEqual(HTML.count('data-eqknob="'), 3)
        # T4: the EQ terrace flows — graph full width, knobs/global below,
        # no side rails and no fixed-height box clipping the graph.
        eq_main = CSS[CSS.index(".eq-device .eq-main {"):CSS.index(".eq-controls {")]
        self.assertIn('grid-template-areas: "graph graph graph" "knobs knobs global"', eq_main)
        self.assertNotIn("72px minmax(0, 1fr) 150px", eq_main)
        self.assertNotIn("height: 360px", eq_main)
        controls = CSS[CSS.index(".eq-controls {"):CSS.index(".eq-knob {")]
        self.assertIn("padding: 2px 1px", controls)
        knob = CSS[CSS.index(".eq-knob {"):CSS.index(".eq-knob:focus-visible")]
        self.assertIn("padding: 0", knob)
        self.assertIn("width: 32px; height: 32px", CSS)
        self.assertIn(".eq-knob", CSS)
        self.assertIn(".eq-global", CSS)
        self.assertIn(".eq-bands", CSS)
        self.assertIn(".band-detail", CSS)

    def test_nodes_are_numbered_and_directly_draggable(self):
        for function in (
            "function drawEq",
            "function eqHitNode",
            "function startEqDrag",
            "function moveEqDrag",
            "function endEqDrag",
            "function addBand",
            "function setBandEnabled",
        ):
            with self.subTest(function=function):
                self.assertIn(function, JS)
        self.assertIn("ctx.fillText(String(index + 1)", JS)
        self.assertIn('pointerdown", (event) =>', JS)
        self.assertIn("event.altKey", JS)
        self.assertIn('event.button === 2) ? "q" : "xy"', JS)
        self.assertIn("event.shiftKey ? 0.2 : 1", JS)
        self.assertIn("Drag node · wheel / Alt-drag = Q · Shift = fine", HTML)
        self.assertIn('title="Enable or mute band ${index + 1}"', JS)

    def test_empty_double_click_adds_and_node_double_click_mutes(self):
        block = JS[JS.index('on("eqCanvas", "dblclick"'):JS.index('on("eqCanvas", "wheel"')]
        self.assertIn("eqHitNode", block)
        self.assertIn("setBandEnabled", block)
        self.assertIn("addBand", block)
        self.assertIn("freqFromX", block)

    def test_band_power_and_solo_write_the_band_plan(self):
        self.assertIn("band.enabled", JS)
        self.assertIn("band.solo", JS)
        self.assertIn("solo: Boolean(band.solo)", JS)
        self.assertIn("enabled: band.enabled !== false", JS)
        self.assertIn('title="Solo the selected band"', HTML)

    def test_audio_only_eq_controls_are_gone(self):
        # Processing mode and output trim did nothing to the lights; they were
        # audio-console decoration.
        for gone in ("eqMode", "eqOutput", "eqOutOut"):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, HTML + JS)

    def test_ab_memory_recalls_the_light_relevant_eq(self):
        # A/B is a local snapshot of the band plan, scale and adaptive flag —
        # the same fields the panel already sends to the sync.
        self.assertIn('data-ab="A"', HTML)
        self.assertIn('data-ab="B"', HTML)
        self.assertIn("EQ_MEMORY_KEY", JS)
        self.assertIn("function storeEqMemory", JS)
        self.assertIn("function recallEqMemory", JS)
        self.assertIn("localStorage", JS)
        self.assertIn("EQ_MEMORY_KEY", JS)
        memory = JS[JS.index("function storeEqMemory"):JS.index("function recallEqMemory")]
        for field in ("bands:", "scale:", "adaptive:"):
            with self.subTest(field=field):
                self.assertIn(field, memory)
        self.assertIn("scheduleEqSave(0)", JS)

    def test_scale_and_adaptive_q_are_saved(self):
        self.assertIn("react_eq_scale", JS)
        self.assertIn("react_eq_adaptive", JS)
        self.assertIn("scheduleEqSave", JS)
        self.assertIn("state.eq.scale", JS)
        self.assertIn("state.eq.adaptive", JS)

    def test_eq_persists_only_light_relevant_fields(self):
        payload = JS[JS.index("async function persistEq"):JS.index("function addBand")]
        self.assertIn("react_eq_scale", payload)
        self.assertIn("react_eq_adaptive", payload)
        self.assertNotIn("eqOutput", payload)
        self.assertNotIn("eqMode", payload)

    def test_cut_ids_stay_backward_compatible(self):
        self.assertIn('"highpass"', JS)
        self.assertIn('"lowpass"', JS)
        self.assertIn("highpass: \"Low cut\"", JS)
        self.assertIn("lowpass: \"High cut\"", JS)
        self.assertIn('"highpass"', CORE)
        self.assertIn('"lowpass"', CORE)
        self.assertIn("anull", LUA)

    def test_eq_scope_selector_and_readonly_state(self):
        # Stage 6.2c.1 selector; since 6.2c.4 GROUP edits gains and
        # scale only (global-only controls stay inert — see the S29
        # entry-point test).
        for element_id in ("eqScopeGlobal", "eqScopeGroup", "eqScopeState"):
            with self.subTest(element=element_id):
                self.assertIn(f'id="{element_id}"', HTML)
        self.assertIn("GROUP · GAINS + SCALE", JS)
        self.assertIn("group-scope", JS)
        # 6.2c.6 visual QA: no blanket dim over the live EQ main area;
        # only the inert global-only controls dim in GROUP scope.
        self.assertNotIn(".eq-device.group-scope .eq-main", CSS)
        self.assertIn(".eq-device.group-scope .eq-band button:disabled", CSS)
        self.assertIn(".eq-device.group-scope #eqPower:disabled", CSS)
        self.assertIn(".eq-device.group-scope #eqDetect:disabled", CSS)
        self.assertIn(".eq-knob.disabled", CSS)
        # Scope changes never schedule a save by themselves; entering
        # GROUP only flushes an already-captured pending global save.
        handlers = JS[JS.index('on("eqScopeGlobal"'):JS.index('on("eqPower"')]
        self.assertNotIn("scheduleEqSave", handlers)
        self.assertNotIn("persistEq(", handlers)
        self.assertIn('setEqScope("group")', handlers)
        self.assertIn("function setEqScope", JS)

    def test_selected_group_assignment_is_centralized(self):
        # R7: exactly one assignment site (the setter) may write
        # state.selectedGroup; all four paths route through it.
        self.assertEqual(len(re.findall(r"state\.selectedGroup\s*=(?!=)", JS)), 1)
        self.assertIn("function setSelectedGroup", JS)
        for call in (
            "setSelectedGroup(null)",
            "setSelectedGroup(group.name)",
            "setSelectedGroup(groupPick.dataset.groupSelect)",
            "setSelectedGroup(card.dataset.groupSelect)",
        ):
            with self.subTest(call=call):
                self.assertIn(call, JS)

    def test_eq_gesture_cancellation_and_setter_behaviour(self):
        # Behavioural: run the actual eqLocked/cancel/setter/scope-UI
        # block from app.js under Node with DOM stubs.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        start = JS.index("function eqLocked")
        end = JS.index("function syncEqFromSnapshot")
        block = JS[start:end]
        harness = """
const elements = new Map();
function el(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      disabled: false, hidden: false, textContent: "", title: "", tabIndex: 0,
      classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    });
  }
  return elements.get(id);
}
function $(id) { return el(id); }
function setText(node, text) { if (node) node.textContent = text; }
function setAttr(node, key, value) { if (node) node[key] = value; }
let removedNumeric = false;
const document = {
  querySelector: () => ({ remove() { removedNumeric = true; } }),
  querySelectorAll: () => [],
};
function groupByName(name) { return name === "A" || name === "B" ? { name } : null; }
function persistEq() {}
function syncEqFromSnapshot() {}
const state = {
  selectedGroup: "A",
  eqScope: "group",
  eq: { dragging: { index: 1 }, knobDrag: { key: "gain" }, rowDrag: { index: 2 } },
};
""" + block + """
const out = {};
out.lockedInGroup = eqLocked();
cancelEqGesture();
out.afterCancel = [state.eq.dragging, state.eq.knobDrag, state.eq.rowDrag, removedNumeric];
// Re-selecting the same group must not cancel an active gesture.
state.eq.dragging = { index: 3 };
setSelectedGroup("A");
out.sameGroupKeepsGesture = state.eq.dragging !== null;
// Switching group cancels gestures and keeps GROUP scope.
setSelectedGroup("B");
out.afterSwitch = [state.selectedGroup, state.eq.dragging, state.eqScope, el("eqScopeState").textContent];
// Vanishing selection returns scope to GLOBAL.
state.eq.dragging = { index: 0 };
setSelectedGroup(null);
out.afterVanish = [state.selectedGroup, state.eqScope, state.eq.dragging, el("eqScopeState").textContent];
// Unknown names are invalid selections.
setSelectedGroup("nope");
out.afterUnknown = [state.selectedGroup, state.eqScope];
console.log(JSON.stringify(out));
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "eqscope.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True,
                encoding="utf-8", timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertTrue(out["lockedInGroup"])
        self.assertEqual(out["afterCancel"], [None, None, None, True])
        self.assertTrue(out["sameGroupKeepsGesture"])
        self.assertEqual(out["afterSwitch"], ["B", None, "group", "GROUP · GAINS + SCALE"])
        self.assertEqual(out["afterVanish"], [None, "global", None, "GLOBAL"])
        self.assertEqual(out["afterUnknown"], [None, "global"])

    def test_keys_shortcut_respects_group_readonly(self):
        # Behavioural: run the actual KeyS branch extracted from app.js
        # under Node. In GROUP scope it must not mutate band.solo (the
        # mutation would otherwise survive into a later GLOBAL save);
        # in GLOBAL scope it keeps toggling and scheduling as before.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        start = JS.index('if (event.code === "KeyS"')
        end = JS.index("scheduleEqSave(60);", start) + len("scheduleEqSave(60);")
        closes = JS.index("\n    }", end) + len("\n    }")
        branch = JS[start:closes]
        harness = """
let band = { solo: false };
let saves = 0;
let locked = true;
function eqLocked() { return locked; }
function currentBand() { return band; }
function renderEqControls() {}
function drawEq() {}
function scheduleEqSave() { saves += 1; }
function triggerKeyS(event) {
""" + branch + """
}
const event = { code: "KeyS", ctrlKey: false, metaKey: false, preventDefault() {} };
triggerKeyS(event);
const groupSolo = band.solo;
const groupSaves = saves;
locked = false;
triggerKeyS(event);
console.log(JSON.stringify({ groupSolo, groupSaves, globalSolo: band.solo, globalSaves: saves }));
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "keys.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True,
                encoding="utf-8", timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(out, {"groupSolo": False, "groupSaves": 0, "globalSolo": True, "globalSaves": 1})

    def test_eq_effective_plan_derives_group_gains_and_scale(self):
        # Behavioural (6.2c.2): run the actual eqLocked..syncEqFromSnapshot
        # block under Node with DOM/config stubs. The working copy must
        # derive effective gains/scale per scope from the normalized
        # snapshot plan, resync immediately on selection change, and
        # flush a pending GLOBAL save with the global values before any
        # derivation overwrites them. Also covers the S33 display half
        # (6.2c.6): a changed plan under GROUP — removed band gone,
        # newly added band inheriting global gain x group scale.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        start = JS.index("function eqLocked")
        end = JS.index("function bandGain")
        block = JS[start:end]
        harness = """
const elements = new Map();
function el(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      disabled: false, hidden: false, textContent: "", title: "", tabIndex: 0,
      classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    });
  }
  return elements.get(id);
}
function $(id) { return el(id); }
function setText(node, text) { if (node) node.textContent = text; }
function setAttr(node, key, value) { if (node) node[key] = value; }
const document = { querySelector: () => null, querySelectorAll: () => [] };
const window = { clearTimeout() {}, setTimeout: () => 7 };
function clamp(value, lo, hi) { return Math.min(hi, Math.max(lo, value)); }
let apiCalls = [];
function api(path, body) { apiCalls.push(body.react_eq.map((b) => b.gain)); return Promise.resolve({}); }
let actionQueue = Promise.resolve();
function action(path, body) {
  const run = actionQueue.then(async () => api(path, body));
  actionQueue = run.catch(() => {});
  return run;
}
function toast() {}
function renderEqBands() {}
function renderEqControls() {}
function drawEq() {}
function renderAll() {}
function eqBands() { return state.eq.bands; }
const EQ_GAIN_TYPES = new Set(["bell", "bandpass", "highpass", "lowpass", "notch", "flat"]);
function bandAllowsGain(band) { return EQ_GAIN_TYPES.has(band.type || "bell"); }
function effectiveQ(band) { return Number(band.q) || 1.4; }
const planBands = [
  { freq: 100, type: "bell", slope: 24, q: 1.4, gain: 3, enabled: true, solo: false, color: "#111111" },
  { freq: 1000, type: "bell", slope: 24, q: 1.4, gain: -2, enabled: true, solo: false, color: "#222222" },
];
let groupsData = { A: { eq: null }, B: { eq: null } };
function groupByName(name) { return groupsData[name] ? { name } : null; }
function groupBus(name) { return groupsData[name] || {}; }
const state = {
  selectedGroup: "A",
  eqScope: "global",
  snapshot: { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } },
  eq: { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null },
};
function config() { return state.snapshot.config; }
""" + block + JS[JS.index("function bandGain"):JS.index("function renderEqBands")] + JS[JS.index("function captureGlobalEqPayload"):JS.index("function storeEqMemory")] + """
function gains() { return state.eq.bands.map((b) => b.gain); }
const out = {};
// Global scope: snapshot plan verbatim.
syncEqFromSnapshot(true);
out.globalPlan = [gains(), state.eq.scale];
// Group without override: inherits the global curve exactly.
state.eqScope = "group";
syncEqFromSnapshot(true);
out.inheritPlan = [gains(), state.eq.scale];
// Sparse override on A: only band 1 replaced, scale is the group's.
groupsData.A.eq = { scale: 50, gains: { [eqBandKey(planBands[0])]: 6 } };
syncEqFromSnapshot(true);
out.sparsePlan = [gains(), state.eq.scale];
out.bandKey = eqBandKey(planBands[0]);
// Selection switch flushes the pending GLOBAL save with global values
// first, then derives B (no override) immediately.
state.eqScope = "global";
syncEqFromSnapshot(true);
scheduleEqSave(60);
apiCalls = [];
(async () => {
  setSelectedGroup("B");
  await new Promise((r) => setTimeout(r, 0));
  out.flushGains = apiCalls;
  out.afterSwitch = [state.selectedGroup, gains(), state.eq.scale];
  // Vanishing selection returns scope and working copy to global.
  state.eqScope = "group";
  syncEqFromSnapshot(true);
  setSelectedGroup(null);
  out.afterVanish = [state.selectedGroup, state.eqScope, gains(), state.eq.scale];
  // S33 display half: the plan changes under GROUP (band 2 removed, a
  // new 10 kHz band added). The new band's base gain is the global
  // gain (5); at its centre the real curve gain is 5 x scale/100 = 2.5.
  groupsData.A.eq = { scale: 50, gains: { [eqBandKey(planBands[0])]: 6, [eqBandKey(planBands[1])]: -3 } };
  state.selectedGroup = "A";
  state.eqScope = "group";
  state.snapshot = {
    bands: [
      { ...planBands[0] },
      { freq: 10000, type: "bell", slope: 24, q: 1.4, gain: 5, enabled: true, solo: false, color: "#333333" },
    ],
    config: { react_eq_scale: 100, react_eq_adaptive: true },
  };
  syncEqFromSnapshot(true);
  out.afterPlanChange = [state.eq.bands.map((b) => [b.freq, b.gain]), state.eq.scale];
  out.newBandEffective = bandGain(10000, state.eq.bands[1]);
  console.log(JSON.stringify(out));
})();
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "eqplan.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True,
                encoding="utf-8", timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(out["globalPlan"], [[3, -2], 100])
        self.assertEqual(out["inheritPlan"], [[3, -2], 100])
        self.assertEqual(out["sparsePlan"], [[6, -2], 50])
        self.assertEqual(out["bandKey"], "f100.00|bell|24|1.40")
        self.assertEqual(out["flushGains"], [[3, -2]])
        self.assertEqual(out["afterSwitch"], ["B", [3, -2], 100])
        self.assertEqual(out["afterVanish"], [None, "global", [3, -2], 100])
        # S33 display: removed band gone, new band base = global gain
        # under the group's 50% scale (effective 2.5 at centre).
        self.assertEqual(out["afterPlanChange"], [[[100, 6], [10000, 5]], 50])
        self.assertEqual(out["newBandEffective"], 2.5)

    def test_eq_zero_values_are_explicit_overrides(self):
        # Behavioural (6.2c.2 edge cases): 0 is a valid stored gain and
        # scale, and must never be confused with an absent override.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        start = JS.index("function eqLocked")
        end = JS.index("function bandGain")
        block = JS[start:end]
        harness = """
const elements = new Map();
function el(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      disabled: false, hidden: false, textContent: "", title: "", tabIndex: 0,
      classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    });
  }
  return elements.get(id);
}
function $(id) { return el(id); }
function setText(node, text) { if (node) node.textContent = text; }
function setAttr(node, key, value) { if (node) node[key] = value; }
const document = { querySelector: () => null, querySelectorAll: () => [] };
const window = { clearTimeout() {} };
function clamp(value, lo, hi) { return Math.min(hi, Math.max(lo, value)); }
function persistEq() {}
const planBands = [
  { freq: 100, type: "bell", slope: 24, q: 1.4, gain: 3, enabled: true, solo: false, color: "#111111" },
  { freq: 1000, type: "bell", slope: 24, q: 1.4, gain: -2, enabled: true, solo: false, color: "#222222" },
];
let groupsData = { A: { eq: null } };
function groupByName(name) { return groupsData[name] ? { name } : null; }
function groupBus(name) { return groupsData[name] || {}; }
const state = {
  selectedGroup: "A",
  eqScope: "group",
  snapshot: { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } },
  eq: { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null },
};
function config() { return state.snapshot.config; }
""" + block + """
function gains() { return state.eq.bands.map((b) => b.gain); }
const out = {};
const key0 = eqBandKey(planBands[0]);
// Explicit zero gain replaces the global +3; scale absent from eq object
// would be invalid, so the complete object carries an unchanged scale.
groupsData.A.eq = { scale: 100, gains: { [key0]: 0 } };
syncEqFromSnapshot(true);
out.zeroGain = [gains(), state.eq.scale];
// Explicit zero scale applies while gains stay inherited.
groupsData.A.eq = { scale: 0, gains: {} };
syncEqFromSnapshot(true);
out.zeroScale = [gains(), state.eq.scale];
// No override at all: both inherit the global values.
groupsData.A.eq = null;
syncEqFromSnapshot(true);
out.inherit = [gains(), state.eq.scale];
console.log(JSON.stringify(out));
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "eqzero.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True,
                encoding="utf-8", timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(out["zeroGain"], [[0, -2], 100])
        self.assertEqual(out["zeroScale"], [[3, -2], 0])
        self.assertEqual(out["inherit"], [[3, -2], 100])

    def test_delayed_global_save_response_rederives_group_view(self):
        # Behavioural (6.2c.2): a GLOBAL save flushed on entering GROUP
        # captures the global working copy; when its response arrives
        # after the switch, the snapshot update re-derives the GROUP
        # working copy from the new normalized plan instead of leaving
        # stale or global-only values on screen.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        block_a = JS[JS.index("function eqLocked"):JS.index("function bandGain")]
        block_b = JS[JS.index("function captureGlobalEqPayload"):JS.index("function storeEqMemory")]
        harness = """
const elements = new Map();
function el(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      disabled: false, hidden: false, textContent: "", title: "", tabIndex: 0,
      classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    });
  }
  return elements.get(id);
}
function $(id) { return el(id); }
function setText(node, text) { if (node) node.textContent = text; }
function setAttr(node, key, value) { if (node) node[key] = value; }
const document = { querySelector: () => null, querySelectorAll: () => [] };
const window = { clearTimeout() {}, setTimeout: () => 7 };
function clamp(value, lo, hi) { return Math.min(hi, Math.max(lo, value)); }
function eqBands() { return state.eq.bands; }
function renderEqBands() {}
function renderEqControls() {}
function drawEq() {}
function renderAll() {}
function toast() {}
let apiCalls = [];
let resolveApi = null;
function api(path, body) {
  apiCalls.push([path, body]);
  return new Promise((resolve) => { resolveApi = resolve; });
}
let actionQueue = Promise.resolve();
function action(path, body) {
  const run = actionQueue.then(async () => api(path, body));
  actionQueue = run.catch(() => {});
  return run;
}
const planBands = [
  { freq: 100, type: "bell", slope: 24, q: 1.4, gain: 3, enabled: true, solo: false, color: "#111111" },
  { freq: 1000, type: "bell", slope: 24, q: 1.4, gain: -2, enabled: true, solo: false, color: "#222222" },
];
const groupsData = { A: { eq: null }, B: { eq: null } };
function groupByName(name) { return groupsData[name] ? { name } : null; }
function groupBus(name) { return groupsData[name] || {}; }
const state = {
  selectedGroup: "B",
  eqScope: "global",
  snapshot: { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } },
  eq: { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null },
};
function config() { return state.snapshot.config; }
""" + block_a + block_b + """
groupsData.A.eq = { scale: 50, gains: { [eqBandKey(planBands[0])]: 6 } };
function gains() { return state.eq.bands.map((b) => b.gain); }
(async () => {
  syncEqFromSnapshot(true);
  // Global edit: band 1 gain 3 -> 8, save scheduled (payload captured now).
  state.eq.bands[0].gain = 8;
  scheduleEqSave(60);
  // Switch to A: setter flushes the global save (payload captured now),
  // then derives A's effective view from the still-old snapshot.
  state.eqScope = "group";
  setSelectedGroup("A");
  await new Promise((r) => setTimeout(r, 0));
  const flushed = apiCalls.map(([path, body]) => [path, body.react_eq.map((b) => b.gain)]);
  const afterSwitch = [gains(), state.eq.scale, state.eqScope];
  // The /api/config response lands afterwards with the new global plan.
  resolveApi({
    config: { react_eq_scale: 100, react_eq_adaptive: true },
    bands: [{ ...planBands[0], gain: 8 }, { ...planBands[1] }],
  });
  await new Promise((r) => setTimeout(r, 0));
  await Promise.resolve();
  await Promise.resolve();
  console.log(JSON.stringify({
    flushed,
    afterSwitch,
    afterResponse: [gains(), state.eq.scale, state.eqScope, state.eq.pending],
  }));
})();
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "eqdelayed.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True,
                encoding="utf-8", timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        # The flushed payload carries the GLOBAL edit (gain 8), captured
        # before derivation replaced the working copy for display.
        self.assertEqual(out["flushed"], [["/api/config", [8, -2]]])
        # Immediately after switching, A shows its effective view derived
        # from the pre-response snapshot (override 6 wins over global 3).
        self.assertEqual(out["afterSwitch"], [[6, -2], 50, "group"])
        # After the delayed response, the view re-derives from the NEW
        # normalized plan: band 1 stays at the group override 6 (not the
        # saved global 8, not the stale global 3), scope stays GROUP.
        self.assertEqual(out["afterResponse"], [[6, -2], 50, "group", False])

    def test_second_selection_change_cannot_reflush_inflight_global_save(self):
        # Regression (independent review): entering GROUP flushes the
        # pending GLOBAL save with its captured payload. A second
        # selection change while that request is still in flight must
        # not fire persistEq again — the working copy by then holds
        # group-derived values, which must never be POSTed as the
        # global plan. Exactly one /api/config call, with the original
        # global payload, may exist.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        block_a = JS[JS.index("function eqLocked"):JS.index("function bandGain")]
        block_b = JS[JS.index("function captureGlobalEqPayload"):JS.index("function storeEqMemory")]
        harness = """
const elements = new Map();
function el(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      disabled: false, hidden: false, textContent: "", title: "", tabIndex: 0,
      classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    });
  }
  return elements.get(id);
}
function $(id) { return el(id); }
function setText(node, text) { if (node) node.textContent = text; }
function setAttr(node, key, value) { if (node) node[key] = value; }
const document = { querySelector: () => null, querySelectorAll: () => [] };
const window = { clearTimeout() {}, setTimeout: () => 7 };
function clamp(value, lo, hi) { return Math.min(hi, Math.max(lo, value)); }
function eqBands() { return state.eq.bands; }
function renderEqBands() {}
function renderEqControls() {}
function drawEq() {}
function renderAll() {}
function toast() {}
let apiCalls = [];
let resolveApi = null;
function api(path, body) {
  apiCalls.push([path, body]);
  return new Promise((resolve) => { resolveApi = resolve; });
}
let actionQueue = Promise.resolve();
function action(path, body) {
  const run = actionQueue.then(async () => api(path, body));
  actionQueue = run.catch(() => {});
  return run;
}
const planBands = [
  { freq: 100, type: "bell", slope: 24, q: 1.4, gain: 3, enabled: true, solo: false, color: "#111111" },
  { freq: 1000, type: "bell", slope: 24, q: 1.4, gain: -2, enabled: true, solo: false, color: "#222222" },
];
const groupsData = { A: { eq: null }, B: { eq: null } };
function groupByName(name) { return groupsData[name] ? { name } : null; }
function groupBus(name) { return groupsData[name] || {}; }
const state = {
  selectedGroup: "B",
  eqScope: "global",
  snapshot: { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } },
  eq: { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null },
};
function config() { return state.snapshot.config; }
""" + block_a + block_b + """
groupsData.A.eq = { scale: 50, gains: { [eqBandKey(planBands[0])]: 6 } };
function gains() { return state.eq.bands.map((b) => b.gain); }
(async () => {
  syncEqFromSnapshot(true);
  state.eq.bands[0].gain = 8;
  scheduleEqSave(60);
  // Enter GROUP on A: setter flushes the captured global save (in
  // flight, unresolved) and derives A's effective view.
  state.eqScope = "group";
  setSelectedGroup("A");
  await new Promise((r) => setTimeout(r, 0));
  const afterFirst = [apiCalls.map(([, body]) => body.react_eq.map((b) => b.gain)), gains(), state.eq.scale];
  // Second selection change during the flight: must not re-fire.
  setSelectedGroup("B");
  const afterSecond = [apiCalls.length, gains(), state.eq.scale];
  resolveApi({
    config: { react_eq_scale: 100, react_eq_adaptive: true },
    bands: [{ ...planBands[0], gain: 8 }, { ...planBands[1] }],
  });
  await new Promise((r) => setTimeout(r, 0));
  await Promise.resolve();
  await Promise.resolve();
  console.log(JSON.stringify({
    afterFirst,
    afterSecond,
    afterResponse: [apiCalls.length, gains(), state.eq.scale, state.eqScope, state.eq.pending],
  }));
})();
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "eqdoubleflush.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True,
                encoding="utf-8", timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        # Exactly one global save, carrying the original global payload.
        self.assertEqual(out["afterFirst"][0], [[8, -2]])
        self.assertEqual(out["afterFirst"][1:], [[6, -2], 50])
        # The second selection derived B's view without re-firing.
        self.assertEqual(out["afterSecond"], [1, [3, -2], 100])
        # After the response, B (no override) shows the new global plan.
        self.assertEqual(out["afterResponse"], [1, [8, -2], 100, "group", False])

    def test_captured_eq_saves_keep_their_target(self):
        # Behavioural (6.2c.3): run the actual EQ scope/setter block and
        # the capture/schedule/persist block from app.js under Node with
        # fake timers. A scheduled save is captured with its scope,
        # group and complete values: selecting another group before
        # expiry still writes to the captured group (S26b), switching
        # GLOBAL<->GROUP preserves both writes in order (S27), and a
        # group-scoped cancel never touches a GLOBAL or other group's
        # pending save.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        block_a = JS[JS.index("function eqLocked"):JS.index("function bandGain")]
        block_b = JS[JS.index("function captureGlobalEqPayload"):JS.index("function storeEqMemory")]
        harness = """
const elements = new Map();
function el(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      disabled: false, hidden: false, textContent: "", title: "", tabIndex: 0,
      classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    });
  }
  return elements.get(id);
}
function $(id) { return el(id); }
function setText(node, text) { if (node) node.textContent = text; }
function setAttr(node, key, value) { if (node) node[key] = value; }
const document = { querySelector: () => null, querySelectorAll: () => [] };
let timers = new Map();
let nextTimer = 1;
const window = {
  setTimeout: (fn) => { const id = nextTimer++; timers.set(id, fn); return id; },
  clearTimeout: (id) => timers.delete(id),
};
function fireTimers() { const fns = [...timers.values()]; timers.clear(); fns.forEach((fn) => fn()); }
function clamp(value, lo, hi) { return Math.min(hi, Math.max(lo, value)); }
function eqBands() { return state.eq.bands; }
function renderEqBands() {}
function renderEqControls() {}
function drawEq() {}
function renderAll() {}
function toast() {}
let writes = [];
let actionQueue = Promise.resolve();
function action(path, body) {
  writes.push([path, JSON.parse(JSON.stringify(body))]);
  const run = actionQueue.then(() => ({}));
  actionQueue = run.catch(() => {});
  return run;
}
const planBands = [
  { freq: 100, type: "bell", slope: 24, q: 1.4, gain: 3, enabled: true, solo: false, color: "#111111" },
  { freq: 1000, type: "bell", slope: 24, q: 1.4, gain: -2, enabled: true, solo: false, color: "#222222" },
];
let groupsData = null;
function groupByName(name) { return groupsData && groupsData[name] ? { name } : null; }
function groupBus(name) { return (groupsData && groupsData[name]) || {}; }
function compGroupName() { return state.selectedGroup && groupByName(state.selectedGroup) ? state.selectedGroup : null; }
const state = {
  selectedGroup: "A",
  eqScope: "global",
  snapshot: { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } },
  eq: { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null },
};
function config() { return state.snapshot.config; }
""" + block_a + block_b + """
const K0 = eqBandKey(planBands[0]);
const K1 = eqBandKey(planBands[1]);
const tick = () => new Promise((r) => setTimeout(r, 0));
function reset(scope, selected) {
  writes = []; timers.clear(); nextTimer = 1;
  groupsData = { A: { eq: { scale: 50, gains: { [K0]: 6, [K1]: -3 } } }, B: { eq: null } };
  state.selectedGroup = selected;
  state.eqScope = scope;
  state.snapshot = { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } };
  state.eq = { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null };
  actionQueue = Promise.resolve();
  syncEqFromSnapshot(true);
}
const out = {};
(async () => {
  // S26b: pending GROUP edit for A, select B before expiry. The setter
  // flushes on selection change; the captured write still lands on A
  // with the values captured at schedule time, and B gets nothing.
  reset("group", "A");
  state.eq.bands[0].gain = 9;
  state.eq.scale = 75;
  scheduleEqSave(60);
  setSelectedGroup("B");
  await tick();
  fireTimers();
  await tick();
  out.s26b = writes;
  // S27 GLOBAL -> GROUP: the eqScopeGroup handler flushes the captured
  // global write first; the group edit then writes to A. Both survive.
  reset("global", "A");
  state.eq.bands[0].gain = 8;
  scheduleEqSave(60);
  cancelEqGesture();
  flushEqPending();
  state.eqScope = "group";
  syncEqFromSnapshot(true);
  await tick();
  state.eq.bands[1].gain = -7;
  scheduleEqSave(60);
  fireTimers();
  await tick();
  out.s27a = writes;
  // S27 GROUP -> GLOBAL: the eqScopeGlobal handler does not flush; the
  // captured A write survives the scope change and the later GLOBAL
  // schedule flushes it first, then the global write follows.
  reset("group", "A");
  state.eq.bands[0].gain = 11;
  scheduleEqSave(60);
  cancelEqGesture();
  state.eqScope = "global";
  syncEqFromSnapshot(true);
  state.eq.bands[0].gain = 4;
  scheduleEqSave(60);
  await tick();
  fireTimers();
  await tick();
  out.s27b = writes;
  // A cancel scoped to B leaves A's pending GROUP save alive.
  reset("group", "A");
  state.eq.bands[0].gain = 9;
  scheduleEqSave(60);
  cancelEqPending("B");
  fireTimers();
  await tick();
  out.cancelOther = writes;
  // A cancel scoped to A drops A's pending save: no write at all.
  reset("group", "A");
  state.eq.bands[0].gain = 9;
  scheduleEqSave(60);
  cancelEqPending("A");
  fireTimers();
  await tick();
  out.cancelOwn = writes;
  // A group-scoped cancel never touches a pending GLOBAL save.
  reset("global", "A");
  state.eq.bands[0].gain = 8;
  scheduleEqSave(60);
  cancelEqPending("A");
  fireTimers();
  await tick();
  out.cancelGlobal = writes;
  console.log(JSON.stringify(out));
})();
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "eqcapture.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True, timeout=30
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        k0 = "f100.00|bell|24|1.40"
        k1 = "f1000.00|bell|24|1.40"
        # S26b: exactly one write, to A, with the captured scale/gains.
        self.assertEqual(
            out["s26b"],
            [["/api/mix", {"groups": {"A": {"eq": {"scale": 75, "gains": {k0: 9, k1: -3}}}}}]],
        )
        # S27 GLOBAL -> GROUP: config write first (captured global
        # payload), then the group write with A's effective values.
        self.assertEqual([w[0] for w in out["s27a"]], ["/api/config", "/api/mix"])
        self.assertEqual([b["gain"] for b in out["s27a"][0][1]["react_eq"]], [8, -2])
        self.assertEqual(
            out["s27a"][1][1]["groups"]["A"]["eq"],
            {"scale": 50, "gains": {k0: 6, k1: -7}},
        )
        # S27 GROUP -> GLOBAL: mix write for A first, then the config.
        self.assertEqual([w[0] for w in out["s27b"]], ["/api/mix", "/api/config"])
        self.assertEqual(
            out["s27b"][0][1]["groups"]["A"]["eq"],
            {"scale": 50, "gains": {k0: 11, k1: -3}},
        )
        self.assertEqual([b["gain"] for b in out["s27b"][1][1]["react_eq"]], [4, -2])
        # Target-scoped cancel: B's cancel leaves A; A's cancel drops
        # only A; a group cancel leaves GLOBAL untouched.
        self.assertEqual([w[0] for w in out["cancelOther"]], ["/api/mix"])
        self.assertEqual(list(out["cancelOther"][0][1]["groups"]), ["A"])
        self.assertEqual(out["cancelOwn"], [])
        self.assertEqual([w[0] for w in out["cancelGlobal"]], ["/api/config"])

    def test_eq_global_and_group_writes_serialize(self):
        # Behavioural (6.2c.3, S30): run the production action() queue
        # plus the EQ capture/persist blocks under Node against a
        # deferred fake api. A GROUP save captured while a GLOBAL
        # geometry save is still in flight must not be sent (let alone
        # built) until the global write resolves; its keys then come
        # from the resulting normalized plan. A rejected GLOBAL write
        # resolves to null inside action() and must not poison the
        # queue: the captured GROUP write still lands afterwards.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        action_block = JS[JS.index("let actionQueue"):JS.index("function applySnapshot")]
        block_a = JS[JS.index("function eqLocked"):JS.index("function bandGain")]
        block_b = JS[JS.index("function captureGlobalEqPayload"):JS.index("function storeEqMemory")]
        harness = """
const elements = new Map();
function el(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      disabled: false, hidden: false, textContent: "", title: "", tabIndex: 0,
      classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    });
  }
  return elements.get(id);
}
function $(id) { return el(id); }
function setText(node, text) { if (node) node.textContent = text; }
function setAttr(node, key, value) { if (node) node[key] = value; }
const document = { querySelector: () => null, querySelectorAll: () => [] };
let timers = new Map();
let nextTimer = 1;
const window = {
  setTimeout: (fn) => { const id = nextTimer++; timers.set(id, fn); return id; },
  clearTimeout: (id) => timers.delete(id),
};
function fireTimers() { const fns = [...timers.values()]; timers.clear(); fns.forEach((fn) => fn()); }
function clamp(value, lo, hi) { return Math.min(hi, Math.max(lo, value)); }
function eqBands() { return state.eq.bands; }
function renderEqBands() {}
function renderEqControls() {}
function drawEq() {}
function renderAll() {}
function toast() {}
let attempts = [];
let deferreds = [];
function api(path, body) {
  attempts.push([path, JSON.parse(JSON.stringify(body))]);
  return new Promise((resolve, reject) => deferreds.push({ path, body, resolve, reject }));
}
function applySnapshot(data) {
  if (data && data.config) {
    state.snapshot = data;
    syncEqFromSnapshot();
  }
}
const planBands = [
  { freq: 100, type: "bell", slope: 24, q: 1.4, gain: 3, enabled: true, solo: false, color: "#111111" },
  { freq: 1000, type: "bell", slope: 24, q: 1.4, gain: -2, enabled: true, solo: false, color: "#222222" },
];
let groupsData = null;
function groupByName(name) { return groupsData && groupsData[name] ? { name } : null; }
function groupBus(name) { return (groupsData && groupsData[name]) || {}; }
function compGroupName() { return state.selectedGroup && groupByName(state.selectedGroup) ? state.selectedGroup : null; }
const state = {
  selectedGroup: "A",
  eqScope: "global",
  snapshot: { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } },
  eq: { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null },
};
function config() { return state.snapshot.config; }
""" + action_block + block_a + block_b + """
const K0 = "f100.00|bell|24|1.40";
const K1 = "f1000.00|bell|24|1.40";
const tick = () => new Promise((r) => setTimeout(r, 0));
function reset(scope, selected) {
  attempts = []; deferreds = []; timers.clear(); nextTimer = 1;
  groupsData = { A: { eq: { scale: 50, gains: { [K0]: 6, [K1]: -3 } } }, B: { eq: null } };
  state.selectedGroup = selected;
  state.eqScope = scope;
  state.snapshot = { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } };
  state.eq = { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null };
  actionQueue = Promise.resolve();
  syncEqFromSnapshot(true);
}
const out = {};
(async () => {
  // GLOBAL geometry edit (band 1: 1000 -> 1200 Hz) flushes on entering
  // GROUP; the GROUP edit is captured against the still-old plan and
  // its timer fires while the global request is still in flight.
  reset("global", "A");
  state.eq.bands[0].gain = 8;
  state.eq.bands[1].freq = 1200;
  scheduleEqSave(60);
  cancelEqGesture();
  flushEqPending();
  state.eqScope = "group";
  syncEqFromSnapshot(true);
  await tick();
  out.afterGlobalSent = attempts.map(([p]) => p);
  state.eq.bands[0].gain = 9;
  state.eq.bands[1].gain = -9;
  state.eq.scale = 75;
  scheduleEqSave(60);
  fireTimers();
  await tick();
  out.beforeGlobalResolve = attempts.map(([p]) => p);
  const newBands = [{ ...planBands[0], gain: 8 }, { ...planBands[1], freq: 1200 }];
  deferreds[0].resolve({ config: { react_eq_scale: 100, react_eq_adaptive: true }, bands: newBands });
  await tick();
  await tick();
  out.afterResolve = attempts;
  groupsData.A.eq = deferreds[1].body.groups.A.eq;
  deferreds[1].resolve({ config: { react_eq_scale: 100, react_eq_adaptive: true }, bands: newBands });
  await tick();
  await tick();
  out.finalA = groupsData.A.eq;
  out.finalPending = state.eq.pending;
  // Rejected GLOBAL write: the queue must not be poisoned; the
  // captured GROUP write still lands afterwards, unchanged.
  reset("global", "A");
  state.eq.bands[0].gain = 8;
  scheduleEqSave(60);
  cancelEqGesture();
  flushEqPending();
  state.eqScope = "group";
  syncEqFromSnapshot(true);
  await tick();
  state.eq.bands[0].gain = 9;
  state.eq.scale = 75;
  scheduleEqSave(60);
  fireTimers();
  await tick();
  out.rejectBefore = attempts.map(([p]) => p);
  deferreds[0].reject(new Error("boom"));
  await tick();
  await tick();
  out.rejectAfter = attempts;
  groupsData.A.eq = deferreds[1].body.groups.A.eq;
  deferreds[1].resolve({ config: { react_eq_scale: 100, react_eq_adaptive: true }, bands: planBands });
  await tick();
  await tick();
  out.rejectFinalA = groupsData.A.eq;
  out.rejectGlobalGain = state.snapshot.bands[0].gain;
  console.log(JSON.stringify(out));
})();
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "eqserialize.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True, timeout=30
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        k0 = "f100.00|bell|24|1.40"
        k1 = "f1000.00|bell|24|1.40"
        # Only the global write is sent while it is in flight; the
        # group write waits behind it in the same action queue.
        self.assertEqual(out["afterGlobalSent"], ["/api/config"])
        self.assertEqual(out["beforeGlobalResolve"], ["/api/config"])
        # After the global geometry resolves, the group payload is
        # built from the resulting plan: the renamed band's old key
        # (1000 Hz) is gone, the surviving override keeps its value.
        self.assertEqual([w[0] for w in out["afterResolve"]], ["/api/config", "/api/mix"])
        self.assertEqual(out["afterResolve"][0][1]["react_eq"][1]["freq"], 1200)
        self.assertEqual(
            out["afterResolve"][1][1]["groups"]["A"]["eq"],
            {"scale": 75, "gains": {k0: 9}},
        )
        self.assertEqual(out["finalA"], {"scale": 75, "gains": {k0: 9}})
        self.assertFalse(out["finalPending"])
        # Rejection: global attempted, group still sent afterwards
        # with its full captured payload; final group state correct
        # and the rejected global gain never reached the snapshot.
        self.assertEqual(out["rejectBefore"], ["/api/config"])
        self.assertEqual([w[0] for w in out["rejectAfter"]], ["/api/config", "/api/mix"])
        self.assertEqual(
            out["rejectAfter"][1][1]["groups"]["A"]["eq"],
            {"scale": 75, "gains": {k0: 9, k1: -3}},
        )
        self.assertEqual(out["rejectFinalA"], {"scale": 75, "gains": {k0: 9, k1: -3}})
        self.assertEqual(out["rejectGlobalGain"], 3)

    def test_group_gain_edit_materializes_sparse_override(self):
        # Behavioural (6.2c.4): run the actual scope/setter and
        # capture/schedule/persist blocks under Node. The first GROUP
        # gain edit materializes a complete {scale, gains} object
        # seeded with the effective global scale and containing only
        # the edited band (S24); a GROUP save changes only the
        # selected group's override (S23); a single explicit gain
        # keeps inheriting later global changes on every other band
        # and scale edits never materialize band entries (S34);
        # gain 0 and scale 0 are stored as present values.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        block_a = JS[JS.index("function eqLocked"):JS.index("function bandGain")]
        block_b = JS[JS.index("function captureGlobalEqPayload"):JS.index("function storeEqMemory")]
        harness = """
const elements = new Map();
function el(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      disabled: false, hidden: false, textContent: "", title: "", tabIndex: 0, value: "",
      classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    });
  }
  return elements.get(id);
}
function $(id) { return el(id); }
function setText(node, text) { if (node) node.textContent = text; }
function setAttr(node, key, value) { if (node) node[key] = value; }
const document = { querySelector: () => null, querySelectorAll: () => [] };
let timers = new Map();
let nextTimer = 1;
const window = {
  setTimeout: (fn) => { const id = nextTimer++; timers.set(id, fn); return id; },
  clearTimeout: (id) => timers.delete(id),
};
function fireTimers() { const fns = [...timers.values()]; timers.clear(); fns.forEach((fn) => fn()); }
function clamp(value, lo, hi) { return Math.min(hi, Math.max(lo, value)); }
function eqBands() { return state.eq.bands; }
function renderEqBands() {}
function renderEqControls() {}
function drawEq() {}
function renderAll() {}
function toast() {}
let writes = [];
let actionQueue = Promise.resolve();
function action(path, body) {
  writes.push([path, JSON.parse(JSON.stringify(body))]);
  const run = actionQueue.then(() => ({}));
  actionQueue = run.catch(() => {});
  return run;
}
const planBands = [
  { freq: 100, type: "bell", slope: 24, q: 1.4, gain: 3, enabled: true, solo: false, color: "#111111" },
  { freq: 1000, type: "bell", slope: 24, q: 1.4, gain: -2, enabled: true, solo: false, color: "#222222" },
];
let groupsData = null;
function groupByName(name) { return groupsData && groupsData[name] ? { name } : null; }
function groupBus(name) { return (groupsData && groupsData[name]) || {}; }
function compGroupName() { return state.selectedGroup && groupByName(state.selectedGroup) ? state.selectedGroup : null; }
const state = {
  selectedGroup: "A",
  eqScope: "group",
  snapshot: { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } },
  eq: { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, groupEdits: {}, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null },
};
function config() { return state.snapshot.config; }
""" + block_a + block_b + """
const K0 = eqBandKey(planBands[0]);
const K1 = eqBandKey(planBands[1]);
const tick = () => new Promise((r) => setTimeout(r, 0));
function reset(scope, selected, eqA, eqB) {
  writes = []; timers.clear(); nextTimer = 1;
  const clone = (v) => (v === null || v === undefined ? v : JSON.parse(JSON.stringify(v)));
  groupsData = { A: { eq: clone(eqA) }, B: { eq: clone(eqB) } };
  state.selectedGroup = selected;
  state.eqScope = scope;
  state.snapshot = { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } };
  state.eq = { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, groupEdits: {}, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null };
  actionQueue = Promise.resolve();
  syncEqFromSnapshot(true);
}
function editGain(index, value) {
  state.eq.bands[index].gain = value;
  noteGroupEqGainEdit(index);
  scheduleEqSave(60);
}
async function flush() { fireTimers(); await tick(); }
const out = {};
(async () => {
  // S24: no stored override; editing band 1 materializes exactly
  // {scale: effective global scale, gains: {edited band only}}.
  reset("group", "A", null, null);
  editGain(1, -5);
  await flush();
  out.s24 = writes;
  // S23: stored override on A; the save changes only A's eq object.
  reset("group", "A", { scale: 50, gains: { [K0]: 6 } }, { scale: 80, gains: { [K0]: 1 } });
  editGain(0, 7);
  await flush();
  out.s23 = writes;
  // S34 (scale side): scale-only edit on a group with no object
  // creates {scale: new, gains: {}} — scale 0 is a real value.
  reset("group", "A", null, null);
  state.eq.scale = 0;
  scheduleEqSave(60);
  await flush();
  out.scaleZero = writes;
  // S34 (inheritance side): one explicit gain; a later global gain
  // change still flows into every other band's working copy, and a
  // scale-only save afterwards still carries only the one key.
  reset("group", "A", { scale: 100, gains: {} }, null);
  editGain(0, 4);
  await flush();
  out.s34first = writes.slice();
  groupsData.A.eq = { scale: 100, gains: { [K0]: 4 } };
  state.snapshot = { bands: [{ ...planBands[0] }, { ...planBands[1], gain: 9 }], config: { react_eq_scale: 100, react_eq_adaptive: true } };
  syncEqFromSnapshot(true);
  out.s34working = state.eq.bands.map((b) => b.gain);
  state.eq.scale = 120;
  scheduleEqSave(60);
  await flush();
  out.s34second = writes;
  // Gain 0 on a first edit stores the key with value 0 (presence,
  // never truthiness).
  reset("group", "A", null, null);
  editGain(0, 0);
  await flush();
  out.zeroFirst = writes;
  console.log(JSON.stringify(out));
})();
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "eqmaterialize.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True, timeout=30
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        k0 = "f100.00|bell|24|1.40"
        k1 = "f1000.00|bell|24|1.40"
        # S24: complete outer object, seeded scale, one sparse key.
        self.assertEqual(
            out["s24"],
            [["/api/mix", {"groups": {"A": {"eq": {"scale": 100, "gains": {k1: -5}}}}}]],
        )
        # S23: exactly one write, to A only, with the new base gain.
        self.assertEqual(
            out["s23"],
            [["/api/mix", {"groups": {"A": {"eq": {"scale": 50, "gains": {k0: 7}}}}}]],
        )
        # Scale-only first materialization: {} gains, scale 0 kept.
        self.assertEqual(
            out["scaleZero"],
            [["/api/mix", {"groups": {"A": {"eq": {"scale": 0, "gains": {}}}}}]],
        )
        # S34: first save one key; after the global change the other
        # band shows the new global gain (inherited, not frozen).
        self.assertEqual(
            out["s34first"],
            [["/api/mix", {"groups": {"A": {"eq": {"scale": 100, "gains": {k0: 4}}}}}]],
        )
        self.assertEqual(out["s34working"], [4, 9])
        self.assertEqual(
            out["s34second"][-1][1]["groups"]["A"]["eq"],
            {"scale": 120, "gains": {k0: 4}},
        )
        # Gain 0 materializes as a present key with value 0.
        self.assertEqual(
            out["zeroFirst"],
            [["/api/mix", {"groups": {"A": {"eq": {"scale": 100, "gains": {k0: 0}}}}}]],
        )

    def test_group_save_prunes_orphans_and_global_save_preserves(self):
        # Behavioural (6.2c.4, S25/S33 orphan half): run the actual
        # capture/schedule/persist blocks under Node. Orphan pruning
        # happens only at the affected group's save (keys derived
        # from the resulting normalized plan); a global-only save
        # never touches stored group overrides, orphans included.
        # A band removed by a global geometry save leaves its key
        # orphaned until the next group save prunes it.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        block_a = JS[JS.index("function eqLocked"):JS.index("function bandGain")]
        block_b = JS[JS.index("function captureGlobalEqPayload"):JS.index("function storeEqMemory")]
        harness = """
const elements = new Map();
function el(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      disabled: false, hidden: false, textContent: "", title: "", tabIndex: 0, value: "",
      classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    });
  }
  return elements.get(id);
}
function $(id) { return el(id); }
function setText(node, text) { if (node) node.textContent = text; }
function setAttr(node, key, value) { if (node) node[key] = value; }
const document = { querySelector: () => null, querySelectorAll: () => [] };
let timers = new Map();
let nextTimer = 1;
const window = {
  setTimeout: (fn) => { const id = nextTimer++; timers.set(id, fn); return id; },
  clearTimeout: (id) => timers.delete(id),
};
function fireTimers() { const fns = [...timers.values()]; timers.clear(); fns.forEach((fn) => fn()); }
function clamp(value, lo, hi) { return Math.min(hi, Math.max(lo, value)); }
function eqBands() { return state.eq.bands; }
function renderEqBands() {}
function renderEqControls() {}
function drawEq() {}
function renderAll() {}
function toast() {}
let writes = [];
let actionQueue = Promise.resolve();
function action(path, body) {
  writes.push([path, JSON.parse(JSON.stringify(body))]);
  const run = actionQueue.then(() => ({}));
  actionQueue = run.catch(() => {});
  return run;
}
const planBands = [
  { freq: 100, type: "bell", slope: 24, q: 1.4, gain: 3, enabled: true, solo: false, color: "#111111" },
  { freq: 1000, type: "bell", slope: 24, q: 1.4, gain: -2, enabled: true, solo: false, color: "#222222" },
];
let groupsData = null;
function groupByName(name) { return groupsData && groupsData[name] ? { name } : null; }
function groupBus(name) { return (groupsData && groupsData[name]) || {}; }
function compGroupName() { return state.selectedGroup && groupByName(state.selectedGroup) ? state.selectedGroup : null; }
const state = {
  selectedGroup: "A",
  eqScope: "group",
  snapshot: { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } },
  eq: { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, groupEdits: {}, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null },
};
function config() { return state.snapshot.config; }
""" + block_a + block_b + """
const K0 = eqBandKey(planBands[0]);
const K1 = eqBandKey(planBands[1]);
const KORPH = "f999.00|bell|24|1.40";
const tick = () => new Promise((r) => setTimeout(r, 0));
function reset(scope, eqA) {
  writes = []; timers.clear(); nextTimer = 1;
  groupsData = { A: { eq: JSON.parse(JSON.stringify(eqA)) }, B: { eq: null } };
  state.selectedGroup = "A";
  state.eqScope = scope;
  state.snapshot = { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } };
  state.eq = { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, groupEdits: {}, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null };
  actionQueue = Promise.resolve();
  syncEqFromSnapshot(true);
}
function editGain(index, value) {
  state.eq.bands[index].gain = value;
  noteGroupEqGainEdit(index);
  scheduleEqSave(60);
}
async function flush() { fireTimers(); await tick(); }
const out = {};
(async () => {
  // S25 prune side: a stored orphan key (no band in the plan) is
  // dropped by the affected group's own save.
  reset("group", { scale: 50, gains: { [K0]: 6, [K1]: -3, [KORPH]: 4 } });
  state.eq.scale = 60;
  scheduleEqSave(60);
  await flush();
  out.prune = writes;
  // S25 preserve side: a global-only save writes /api/config only
  // and leaves the stored group override — orphan included — alone.
  reset("global", { scale: 50, gains: { [K0]: 6, [K1]: -3, [KORPH]: 4 } });
  state.eq.bands[0].gain = 8;
  scheduleEqSave(60);
  await flush();
  out.globalWrites = writes;
  out.globalAfterEq = groupsData.A.eq;
  // S33 orphan half: a global save removes band 1 from the plan;
  // its stored key stays orphaned in A's override until the next
  // group save, which prunes it.
  reset("global", { scale: 50, gains: { [K0]: 6, [K1]: -3 } });
  state.eq.bands = [state.eq.bands[0]];
  scheduleEqSave(60);
  await flush();
  out.s33globalWrites = writes.slice();
  state.snapshot = { bands: [planBands[0]], config: { react_eq_scale: 100, react_eq_adaptive: true } };
  out.s33afterGlobalEq = groupsData.A.eq;
  state.eqScope = "group";
  syncEqFromSnapshot(true);
  editGain(0, 9);
  await flush();
  out.s33 = writes;
  console.log(JSON.stringify(out));
})();
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "eqprune.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True, timeout=30
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        k0 = "f100.00|bell|24|1.40"
        k1 = "f1000.00|bell|24|1.40"
        korph = "f999.00|bell|24|1.40"
        # S25: the group save payload drops the orphan, keeps the rest.
        self.assertEqual(
            out["prune"],
            [["/api/mix", {"groups": {"A": {"eq": {"scale": 60, "gains": {k0: 6, k1: -3}}}}}]],
        )
        # S25: the global save touches no group override at all.
        self.assertEqual([w[0] for w in out["globalWrites"]], ["/api/config"])
        self.assertEqual(
            out["globalAfterEq"],
            {"scale": 50, "gains": {k0: 6, k1: -3, korph: 4}},
        )
        # S33: after the global removal the orphan still sits in the
        # stored override; the next group save prunes it.
        self.assertEqual([w[0] for w in out["s33globalWrites"]], ["/api/config"])
        self.assertEqual(len(out["s33globalWrites"][0][1]["react_eq"]), 1)
        self.assertEqual(
            out["s33afterGlobalEq"],
            {"scale": 50, "gains": {k0: 6, k1: -3}},
        )
        self.assertEqual(out["s33"][-1][0], "/api/mix")
        self.assertEqual(
            out["s33"][-1][1]["groups"]["A"]["eq"],
            {"scale": 50, "gains": {k0: 9}},
        )

    def test_group_entry_points_gain_and_scale_only(self):
        # Behavioural (6.2c.4, S29): run the actual production drag,
        # knob, row, arrow-key, scale and numeric-entry handlers
        # (extracted verbatim from app.js) under Node in GROUP scope.
        # Gain and scale edit and persist to the captured GROUP
        # target; every global-only entry point — canvas wheel/Q,
        # freq/Q knobs, numeric freq, freq arrows, band enable/type/
        # slope, add/remove bands, A/B memories — stays inert. The
        # scope UI disables the global-only controls and leaves the
        # scale slider and the gain knob enabled.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        block_a = JS[JS.index("function eqLocked"):JS.index("function bandGain")]
        block_b = JS[JS.index("function captureGlobalEqPayload"):JS.index("function storeEqMemory")]
        inert_top = JS[JS.index("function setBandEnabled"):JS.index("function captureGlobalEqPayload")]
        numeric_start = JS.index("function eqNumericEntry")
        inert_mem = JS[JS.index("function storeEqMemory"):JS.index("const F_MIN")]
        drag = JS[JS.index("function startEqDrag"):JS.index("function compGroupName")]
        keydown = JS[JS.index('on("eqBands", "keydown"'):JS.index('on("eqBands", "pointerdown"')]
        row = JS[JS.index('on("eqBands", "pointerdown"'):JS.index('// EQ graph direct manipulation')]
        eqscale = JS[JS.index('on("eqScale", "input"'):JS.index('on("eqAdaptive"')]
        knobs_start = JS.index("const EQ_KNOB_STEPS")
        knobs = JS[knobs_start:JS.index('// Compressor controls')]
        numeric = JS[numeric_start:JS.index('document.addEventListener("keydown"', numeric_start)]
        harness = """
const elements = new Map();
function el(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      disabled: false, hidden: false, textContent: "", title: "", tabIndex: 0, value: "", attrs: {},
      classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    });
  }
  return elements.get(id);
}
function $(id) { return el(id); }
function setText(node, text) { if (node) node.textContent = text; }
function setAttr(node, key, value) { if (node) { node.attrs = node.attrs || {}; node.attrs[key] = value; } }
let lastInput = null;
function makeInput() {
  const input = {
    className: "", value: "", isConnected: true, listeners: {},
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    focus() {}, select() {}, remove() { this.isConnected = false; },
  };
  lastInput = input;
  return input;
}
function makeKnob(key) {
  return {
    dataset: { eqknob: key, min: "0", max: "10" }, listeners: {}, attrs: {}, tabIndex: 0, appended: null,
    style: { getPropertyValue: () => "", setProperty() {} },
    classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    append(child) { this.appended = child; },
  };
}
const knobEls = [makeKnob("freq"), makeKnob("gain"), makeKnob("q")];
const rowButtons = [{ disabled: false }, { disabled: false }, { disabled: false }];
const document = {
  querySelector: () => null,
  querySelectorAll: (sel) => (sel === ".eq-knob" ? knobEls : (sel.includes("[data-band-power]") ? rowButtons : [])),
  createElement: () => makeInput(),
};
let timers = new Map();
let nextTimer = 1;
const winListeners = {};
const window = {
  setTimeout: (fn) => { const id = nextTimer++; timers.set(id, fn); return id; },
  clearTimeout: (id) => timers.delete(id),
  addEventListener: (type, fn) => { (winListeners[type] ||= []).push(fn); },
};
function fireTimers() { const fns = [...timers.values()]; timers.clear(); fns.forEach((fn) => fn()); }
function winFire(type, event) { (winListeners[type] || []).forEach((fn) => fn(event)); }
const handlers = {};
function on(id, type, fn) { handlers[id + ":" + type] = fn; }
function clamp(value, lo, hi) { return Math.min(hi, Math.max(lo, value)); }
function round1(v) { return Math.round(v * 10) / 10; }
const F_MIN = 20;
const F_MAX = 20000;
const EQ_GAIN_TYPES = new Set(["bell", "bandpass", "highpass", "lowpass", "notch", "flat"]);
function bandAllowsGain(band) { return EQ_GAIN_TYPES.has(band.type || "bell"); }
function eqBands() { return state.eq.bands; }
function currentBand() { return state.eq.bands[state.eq.selected] || null; }
function selectBand(index) { state.eq.selected = index; }
function syncBandDom() {}
function renderEqBands() {}
function renderEqControls() {}
function drawEq() {}
function renderAll() {}
function toast() {}
function eqPoint(event) { return { x: event.clientX || 0, y: event.clientY || 0, width: 1000, height: 360 }; }
function eqHitNode() { return state.eq.selected; }
function freqFromX(x) { return 20 * Math.pow(1000, x / 1000); }
function gainFromY(y) { return 18 - (y / 360) * 36; }
let writes = [];
let actionQueue = Promise.resolve();
function action(path, body) {
  writes.push([path, JSON.parse(JSON.stringify(body))]);
  const run = actionQueue.then(() => ({}));
  actionQueue = run.catch(() => {});
  return run;
}
const planBands = [
  { freq: 100, type: "bell", slope: 24, q: 1.4, gain: 3, enabled: true, solo: false, color: "#111111" },
  { freq: 1000, type: "bell", slope: 24, q: 1.4, gain: -2, enabled: true, solo: false, color: "#222222" },
];
let groupsData = null;
function groupByName(name) { return groupsData && groupsData[name] ? { name } : null; }
function groupBus(name) { return (groupsData && groupsData[name]) || {}; }
function compGroupName() { return state.selectedGroup && groupByName(state.selectedGroup) ? state.selectedGroup : null; }
const state = {
  selectedGroup: "A",
  eqScope: "group",
  snapshot: { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } },
  eq: { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, groupEdits: {}, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null, memories: {}, memory: "" },
};
function config() { return state.snapshot.config; }
""" + block_a + inert_top + block_b + inert_mem + drag + keydown + row + eqscale + knobs + numeric + """
const K0 = eqBandKey(planBands[0]);
const K1 = eqBandKey(planBands[1]);
const tick = () => new Promise((r) => setTimeout(r, 0));
function reset(eqA) {
  writes = []; timers.clear(); nextTimer = 1;
  groupsData = {
    A: { eq: eqA === undefined ? { scale: 50, gains: { [K0]: 6, [K1]: -3 } } : JSON.parse(JSON.stringify(eqA)) },
    B: { eq: null },
  };
  state.selectedGroup = "A";
  state.eqScope = "group";
  state.snapshot = { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } };
  state.eq = { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, groupEdits: {}, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null, memories: {}, memory: "" };
  actionQueue = Promise.resolve();
  syncEqFromSnapshot(true);
}
async function flush() { fireTimers(); await tick(); }
const out = {};
(async () => {
  // Scope UI matrix in GROUP.
  reset();
  out.ui = {
    power: el("eqPower").disabled, detect: el("eqDetect").disabled,
    adaptive: el("eqAdaptive").disabled, solo: el("eqSolo").disabled,
    scale: el("eqScale").disabled,
    gainAria: knobEls[1].attrs["aria-disabled"], gainTab: knobEls[1].tabIndex,
    freqAria: knobEls[0].attrs["aria-disabled"], freqTab: knobEls[0].tabIndex,
    qAria: knobEls[2].attrs["aria-disabled"], qTab: knobEls[2].tabIndex,
  };
  out.rowButtonsGroup = rowButtons.map((b) => b.disabled);
  state.eqScope = "global";
  syncEqFromSnapshot(true);
  out.rowButtonsGlobal = rowButtons.map((b) => b.disabled);
  // Canvas drag in GROUP: gain moves, freq/Q stay.
  reset();
  startEqDrag({ clientX: 100, clientY: 180, button: 0, altKey: false, preventDefault() {} });
  moveEqDrag({ clientX: 900, clientY: 108, shiftKey: false });
  out.canvasDrag = { freq: state.eq.bands[0].freq, gain: state.eq.bands[0].gain, q: state.eq.bands[0].q };
  endEqDrag();
  await flush();
  out.canvasWrites = writes;
  // Alt-drag in GROUP: Q mode forced to gain-only; Q untouched.
  reset();
  startEqDrag({ clientX: 100, clientY: 180, button: 0, altKey: true, preventDefault() {} });
  moveEqDrag({ clientX: 100, clientY: 90, shiftKey: false });
  out.altDrag = { q: state.eq.bands[0].q, freq: state.eq.bands[0].freq };
  endEqDrag();
  await flush();
  // Click without movement: no edit, no materialization, no write.
  reset();
  startEqDrag({ clientX: 100, clientY: 180, button: 0, altKey: false, preventDefault() {} });
  endEqDrag();
  await flush();
  out.clickNoMove = { gain: state.eq.bands[0].gain, writes };
  reset();
  knobEls[1].listeners.pointerdown[0]({ target: { closest: () => null }, clientY: 200, preventDefault() {} });
  winFire("pointerup", {});
  await flush();
  out.knobClickNoMove = { gain: state.eq.bands[0].gain, writes };
  // Canvas wheel (Q) inert in GROUP.
  reset();
  eqWheel({ clientX: 0, clientY: 0, deltaY: -120, shiftKey: false, preventDefault() {} });
  await flush();
  out.wheel = { q: state.eq.bands[0].q, gain: state.eq.bands[0].gain, writes };
  // Gain knob wheel live; freq knob wheel inert.
  reset();
  knobEls[1].listeners.wheel[0]({ deltaY: -100, preventDefault() {} });
  await flush();
  out.gainWheel = { gain: state.eq.bands[0].gain, writes };
  reset();
  knobEls[0].listeners.wheel[0]({ deltaY: -100, preventDefault() {} });
  await flush();
  out.freqWheel = { freq: state.eq.bands[0].freq, writes };
  // Q knob pointerdown never starts a drag in GROUP.
  reset();
  knobEls[2].listeners.pointerdown[0]({ target: { closest: () => null }, clientY: 100, preventDefault() {} });
  out.qKnobDrag = state.eq.knobDrag;
  await flush();
  out.qKnobWrites = writes;
  // Gain knob drag (pointerdown/move/up through the real handlers).
  reset();
  knobEls[1].listeners.pointerdown[0]({ target: { closest: () => null }, clientY: 200, preventDefault() {} });
  winFire("pointermove", { clientY: 186, shiftKey: false });
  out.knobDragGain = state.eq.bands[0].gain;
  winFire("pointerup", {});
  await flush();
  out.knobDragWrites = writes;
  // Knob double-click: freq inert in GROUP; gain resets to 0 and
  // that explicit zero persists.
  reset();
  knobEls[0].listeners.dblclick[0]({});
  await flush();
  out.freqDblclick = { freq: state.eq.bands[0].freq, writes };
  reset();
  knobEls[1].listeners.dblclick[0]({ target: { closest: () => null } });
  await flush();
  out.gainDblclick = { gain: state.eq.bands[0].gain, writes };
  // Numeric entry: gain live, freq inert.
  reset();
  lastInput = null;
  eqNumericEntry("gain", knobEls[1]);
  const numInput = lastInput;
  numInput.value = "-2.5";
  numInput.listeners.keydown[0]({ key: "Enter", stopPropagation() {} });
  await flush();
  out.numeric = { gain: state.eq.bands[0].gain, writes };
  reset();
  lastInput = null;
  eqNumericEntry("freq", knobEls[0]);
  await flush();
  out.numericFreq = { created: lastInput !== null, freq: state.eq.bands[0].freq, writes };
  // Band-row drag in GROUP: gain only.
  reset();
  handlers["eqBands:pointerdown"]({
    target: { closest: (sel) => (sel === ".eq-band" ? { dataset: { bandIndex: "1" } } : null) },
    clientX: 0, clientY: 120, preventDefault() {},
  });
  winFire("pointermove", { clientX: 500, clientY: 96, shiftKey: false });
  out.row = { freq: state.eq.bands[1].freq, gain: state.eq.bands[1].gain };
  winFire("pointerup", {});
  await flush();
  out.rowWrites = writes;
  // Arrow keys: Up edits gain, Right (freq) inert in GROUP.
  reset();
  const colEvent = (key) => ({ key, shiftKey: false, target: { closest: () => ({ dataset: { bandIndex: "0" } }) }, preventDefault() {} });
  handlers["eqBands:keydown"](colEvent("ArrowUp"));
  out.arrowUpGain = state.eq.bands[0].gain;
  await flush();
  out.arrowUpWrites = writes;
  reset();
  handlers["eqBands:keydown"](colEvent("ArrowRight"));
  await flush();
  out.arrowRight = { freq: state.eq.bands[0].freq, writes };
  // Scale slider: input updates live, change schedules GROUP scale 0.
  reset();
  el("eqScale").value = "120";
  handlers["eqScale:input"]();
  out.scaleInput = state.eq.scale;
  el("eqScale").value = "0";
  handlers["eqScale:change"]();
  await flush();
  out.scaleWrites = writes;
  // Global-only functions inert in GROUP: enable/type/slope,
  // add/remove bands, A/B store+recall mutate nothing, write nothing.
  reset();
  const beforeBands = JSON.parse(JSON.stringify(state.eq.bands));
  setBandEnabled(0, false);
  cycleBandType(0);
  cycleBandSlope(0);
  addBand(5000);
  setBandCount(3);
  storeEqMemory("A");
  recallEqMemory("A");
  await flush();
  out.inert = {
    bandsUnchanged: JSON.stringify(state.eq.bands) === JSON.stringify(beforeBands),
    memories: state.eq.memories,
    writes,
  };
  // GLOBAL sanity: the same canvas drag still moves freq+gain and
  // schedules the global path.
  reset();
  state.eqScope = "global";
  syncEqFromSnapshot(true);
  startEqDrag({ clientX: 100, clientY: 180, button: 0, altKey: false, preventDefault() {} });
  moveEqDrag({ clientX: 900, clientY: 108, shiftKey: false });
  out.globalDrag = { freq: state.eq.bands[0].freq, gain: state.eq.bands[0].gain };
  endEqDrag();
  await flush();
  out.globalDragWrites = writes.map((w) => w[0]);
  console.log(JSON.stringify(out));
})();
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "eqentrypoints.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True, timeout=30
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        k0 = "f100.00|bell|24|1.40"
        k1 = "f1000.00|bell|24|1.40"
        # Scope UI: global-only disabled, scale+gain knob enabled.
        self.assertEqual(
            out["ui"],
            {
                "power": True, "detect": True, "adaptive": True, "solo": True,
                "scale": False, "gainAria": "false", "gainTab": 0,
                "freqAria": "true", "freqTab": -1, "qAria": "true", "qTab": -1,
            },
        )
        # Band-row buttons: disabled in GROUP, re-enabled in GLOBAL
        # by the syncEqScopeUi loop; the renderEqBands template emits
        # the disabled attribute for power/type/slope under eqLocked.
        self.assertEqual(out["rowButtonsGroup"], [True, True, True])
        self.assertEqual(out["rowButtonsGlobal"], [False, False, False])
        bands_template = JS[JS.index("function renderEqBands"):JS.index("function eqBandGainText")]
        self.assertEqual(bands_template.count('${eqLocked() ? " disabled" : ""}'), 3)
        # Canvas drag: gain only, persisted to the captured group.
        self.assertEqual(out["canvasDrag"], {"freq": 100, "gain": 13.2, "q": 1.4})
        self.assertEqual(
            out["canvasWrites"],
            [["/api/mix", {"groups": {"A": {"eq": {"scale": 50, "gains": {k0: 13.2, k1: -3}}}}}]],
        )
        self.assertEqual(out["altDrag"], {"q": 1.4, "freq": 100})
        self.assertEqual(out["clickNoMove"], {"gain": 6, "writes": []})
        self.assertEqual(out["knobClickNoMove"], {"gain": 6, "writes": []})
        # Canvas wheel inert; gain knob wheel live; freq knob inert.
        self.assertEqual(out["wheel"], {"q": 1.4, "gain": 6, "writes": []})
        self.assertEqual(out["gainWheel"]["gain"], 6.5)
        self.assertEqual(
            out["gainWheel"]["writes"][0][1]["groups"]["A"]["eq"]["gains"],
            {k0: 6.5, k1: -3},
        )
        self.assertEqual(out["freqWheel"], {"freq": 100, "writes": []})
        self.assertIsNone(out["qKnobDrag"])
        self.assertEqual(out["qKnobWrites"], [])
        # Gain knob drag and numeric entry persist the base gain.
        self.assertEqual(out["knobDragGain"], 9.6)
        self.assertEqual(
            out["knobDragWrites"][0][1]["groups"]["A"]["eq"]["gains"],
            {k0: 9.6, k1: -3},
        )
        self.assertEqual(out["numeric"]["gain"], -2.5)
        self.assertEqual(
            out["numeric"]["writes"][0][1]["groups"]["A"]["eq"]["gains"],
            {k0: -2.5, k1: -3},
        )
        self.assertEqual(out["numericFreq"], {"created": False, "freq": 100, "writes": []})
        self.assertEqual(out["freqDblclick"], {"freq": 100, "writes": []})
        self.assertEqual(out["gainDblclick"]["gain"], 0)
        self.assertEqual(
            out["gainDblclick"]["writes"][0][1]["groups"]["A"]["eq"]["gains"],
            {k0: 0, k1: -3},
        )
        # Band->lamp assignments have no entry point in the EQ module
        # (read-only display); nothing can mutate band.lamp in GROUP.
        self.assertNotIn(".lamp =", JS)
        self.assertNotIn(".lamp=", JS)
        # Row drag and arrows: gain paths live, freq inert.
        self.assertEqual(out["row"], {"freq": 1000, "gain": -1})
        self.assertEqual(
            out["rowWrites"][0][1]["groups"]["A"]["eq"]["gains"],
            {k0: 6, k1: -1},
        )
        self.assertEqual(out["arrowUpGain"], 6.5)
        self.assertEqual(
            out["arrowUpWrites"][0][1]["groups"]["A"]["eq"]["gains"],
            {k0: 6.5, k1: -3},
        )
        self.assertEqual(out["arrowRight"], {"freq": 100, "writes": []})
        # Scale slider live in GROUP down to scale 0, no band entries
        # beyond the stored overrides.
        self.assertEqual(out["scaleInput"], 120)
        self.assertEqual(
            out["scaleWrites"][0][1]["groups"]["A"]["eq"],
            {"scale": 0, "gains": {k0: 6, k1: -3}},
        )
        # Global-only functions mutate nothing and write nothing.
        self.assertTrue(out["inert"]["bandsUnchanged"])
        self.assertEqual(out["inert"]["memories"], {})
        self.assertEqual(out["inert"]["writes"], [])
        # GLOBAL drag unchanged: freq moves and the global path writes.
        self.assertGreater(out["globalDrag"]["freq"], 100)
        self.assertEqual(out["globalDrag"]["gain"], 10.2)
        self.assertEqual(out["globalDragWrites"], ["/api/config"])

    def test_eq_pending_lifecycle_mirrors_dynamics(self):
        # Behavioural (6.2c.5, S28): run the actual EQ capture/schedule/
        # persist and suspend/restore/cancel helpers from app.js under
        # Node with fake timers and a stubbed /api/state fetch, mirroring
        # the 6.1 Dynamics scenarios: rename success retargets, rename
        # failure reconciles+restores (genuine and ambiguous), delete
        # success discards, delete failure reconciles+restores, and the
        # groupEdits session record lifecycle (success clears carried
        # keys, failure keeps them, rename moves them, cancel/delete/
        # vanish discard only that group's).
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        block_a = JS[JS.index("function eqLocked"):JS.index("function bandGain")]
        block_b = JS[JS.index("function captureGlobalEqPayload"):JS.index("function storeEqMemory")]
        harness = """
const elements = new Map();
function el(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      disabled: false, hidden: false, textContent: "", title: "", tabIndex: 0, value: "", attrs: {},
      classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    });
  }
  return elements.get(id);
}
function $(id) { return el(id); }
function setText(node, text) { if (node) node.textContent = text; }
function setAttr(node, key, value) { if (node) { node.attrs = node.attrs || {}; node.attrs[key] = value; } }
const document = { querySelector: () => null, querySelectorAll: () => [] };
let timers = new Map();
let nextTimer = 1;
const window = {
  setTimeout: (fn) => { const id = nextTimer++; timers.set(id, fn); return id; },
  clearTimeout: (id) => timers.delete(id),
};
function fireTimers() { const fns = [...timers.values()]; timers.clear(); fns.forEach((fn) => fn()); }
function clamp(value, lo, hi) { return Math.min(hi, Math.max(lo, value)); }
function eqBands() { return state.eq.bands; }
function renderEqBands() {}
function renderEqControls() {}
function drawEq() {}
function renderAll() {}
function toast() {}
let writes = [];
let failNext = false;
let actionQueue = Promise.resolve();
function action(path, body) {
  writes.push([path, JSON.parse(JSON.stringify(body))]);
  if (failNext) { failNext = false; return Promise.resolve(null); }
  const run = actionQueue.then(() => ({}));
  actionQueue = run.catch(() => {});
  return run;
}
let freshGroups = null;
function fetch(path, opts) {
  return Promise.resolve({
    json: async () => ({ config: { groups: Object.fromEntries((freshGroups || []).map((n) => [n, []])) } }),
  });
}
const planBands = [
  { freq: 100, type: "bell", slope: 24, q: 1.4, gain: 3, enabled: true, solo: false, color: "#111111" },
  { freq: 1000, type: "bell", slope: 24, q: 1.4, gain: -2, enabled: true, solo: false, color: "#222222" },
];
let groupsData = null;
function groupByName(name) { return groupsData && groupsData[name] ? { name } : null; }
function groupBus(name) { return (groupsData && groupsData[name]) || {}; }
function compGroupName() { return state.selectedGroup && groupByName(state.selectedGroup) ? state.selectedGroup : null; }
const state = {
  selectedGroup: "A",
  eqScope: "group",
  snapshot: { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } },
  eq: { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, groupEdits: {}, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null },
};
function config() { return state.snapshot.config; }
""" + block_a + block_b + """
const K0 = eqBandKey(planBands[0]);
const K1 = eqBandKey(planBands[1]);
const tick = () => new Promise((r) => setTimeout(r, 0));
function reset(eqA) {
  writes = []; failNext = false; freshGroups = null; timers.clear(); nextTimer = 1;
  groupsData = {
    A: { eq: eqA === undefined ? { scale: 50, gains: { [K0]: 6, [K1]: -3 } } : (eqA === null ? null : JSON.parse(JSON.stringify(eqA))) },
    B: { eq: null },
  };
  state.selectedGroup = "A";
  state.eqScope = "group";
  state.snapshot = { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } };
  state.eq = { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, groupEdits: {}, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null };
  actionQueue = Promise.resolve();
  syncEqFromSnapshot(true);
}
function editGain(index, value) {
  state.eq.bands[index].gain = value;
  noteGroupEqGainEdit(index);
  scheduleEqSave(60);
}
async function flush() { fireTimers(); await tick(); await tick(); }
function cloneEdits() { return JSON.parse(JSON.stringify(state.eq.groupEdits || {})); }
const out = {};
(async () => {
  // 1. Rename A->B succeeds before expiry: suspend, retarget, restore.
  //    The write lands on B only; the edit record moved A->B and the
  //    successful write then clears the carried keys.
  reset(); editGain(0, 9);
  const s1 = suspendPendingEqGroup("A"); s1.group = "B"; retargetGroupEqEdits("A", "B");
  out.s1EditsAfterRetarget = cloneEdits();
  restoreSuspendedEqSave(s1);
  await flush();
  out.s1 = writes; out.s1EditsFinal = cloneEdits();
  // 2. Rename genuinely fails (A still exists): nothing fires while
  //    suspended; reconcile keeps A and the restored timer writes A.
  reset(); editGain(0, 9);
  const s2 = suspendPendingEqGroup("A");
  fireTimers(); await tick();
  out.s2SuspendedWrites = writes.slice();
  freshGroups = ["A", "B"];
  await restoreSuspendedEqAfterRenameFailure(s2, "B");
  await flush();
  out.s2 = writes; out.s2Edits = cloneEdits();
  // 3. Rename response lost but the server applied it (fresh list has
  //    B, not A): reconcile retargets to B, record moves, write to B.
  reset(); editGain(0, 9);
  const s3 = suspendPendingEqGroup("A");
  freshGroups = ["B"];
  await restoreSuspendedEqAfterRenameFailure(s3, "B");
  out.s3EditsAfterReconcile = cloneEdits();
  await flush();
  out.s3 = writes;
  // 4. Delete A succeeds before expiry: suspend and drop. No write,
  //    edit record discarded, pending flag released.
  reset(); editGain(0, 9);
  const s4 = suspendPendingEqGroup("A");
  discardSuspendedEqSave(s4); discardGroupEqEdits("A");
  await flush();
  out.s4 = writes; out.s4Edits = cloneEdits(); out.s4Pending = state.eq.pending;
  // 5. Delete genuinely fails (A still exists): reconcile + restore.
  reset(); editGain(0, 9);
  const s5 = suspendPendingEqGroup("A");
  freshGroups = ["A", "B"];
  await restoreSuspendedEqAfterDeleteFailure(s5);
  await flush();
  out.s5 = writes;
  // 6. Delete response lost and the group is really gone: reconcile
  //    discards the save and its edit record; nothing is written.
  reset(); editGain(0, 9);
  const s6 = suspendPendingEqGroup("A");
  freshGroups = [];
  await restoreSuspendedEqAfterDeleteFailure(s6);
  await flush();
  out.s6 = writes; out.s6Edits = cloneEdits(); out.s6Pending = state.eq.pending;
  // 7. While A is suspended, a GLOBAL edit schedules; restoring A
  //    flushes the global write first, then A follows. Both land.
  reset(); editGain(0, 9);
  const s7 = suspendPendingEqGroup("A");
  state.eqScope = "global"; syncEqFromSnapshot(true);
  state.eq.bands[0].gain = 8; scheduleEqSave(60);
  restoreSuspendedEqSave(s7);
  await flush();
  out.s7 = writes;
  // 8. After retargeting A->B, a cancel for the stale name A is a no-op.
  reset(); editGain(0, 9);
  const s8 = suspendPendingEqGroup("A"); s8.group = "B"; retargetGroupEqEdits("A", "B");
  restoreSuspendedEqSave(s8);
  cancelEqPending("A");
  await flush();
  out.s8 = writes;
  // 9. Cancel of the edited group discards its pending save AND its
  //    session edit record: no write, no stale keys.
  reset(); editGain(0, 9);
  cancelEqPending("A");
  await flush();
  out.s9 = { writes, edits: cloneEdits() };
  // 10. Failed write keeps the edit record; the retry carries the
  //     same keys and success then clears them.
  reset(null); editGain(0, 5);
  failNext = true;
  await flush();
  out.s10a = { writes: writes.slice(), edits: cloneEdits() };
  scheduleEqSave(60);
  await flush();
  out.s10b = { writes, edits: cloneEdits() };
  // 11. A second edit landing while the first save is in flight
  //     survives the first success cleanup (only carried keys clear).
  reset(null); editGain(0, 5);
  fireTimers();
  editGain(1, -7);
  await tick(); await tick();
  out.s11MidEdits = cloneEdits();
  await flush();
  out.s11Writes = writes; out.s11FinalEdits = cloneEdits();
  // 12. Discarding one group's edit record leaves other groups alone.
  reset();
  state.eq.groupEdits = { A: { [K0]: 1 }, B: { [K0]: 2 } };
  discardGroupEqEdits("A");
  out.s12Edits = cloneEdits();
  console.log(JSON.stringify(out));
})();
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "eqlifecycle.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True, timeout=30
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        k0 = "f100.00|bell|24|1.40"
        k1 = "f1000.00|bell|24|1.40"

        def eq_of(write, group="A"):
            return write[1]["groups"][group]["eq"]

        # 1. Rename success: record moved to B, write only to B, then
        #    the successful save clears the carried edit record.
        self.assertEqual(out["s1EditsAfterRetarget"], {"B": {k0: 9}})
        self.assertEqual(len(out["s1"]), 1)
        self.assertEqual(out["s1"][0][0], "/api/mix")
        self.assertEqual(eq_of(out["s1"][0], "B"), {"scale": 50, "gains": {k0: 9, k1: -3}})
        self.assertEqual(out["s1EditsFinal"], {})
        # 2. Genuine rename failure: suspended timer never fired; the
        #    reconciled save writes to A and clears on success.
        self.assertEqual(out["s2SuspendedWrites"], [])
        self.assertEqual(len(out["s2"]), 1)
        self.assertEqual(list(out["s2"][0][1]["groups"]), ["A"])
        self.assertEqual(eq_of(out["s2"][0]), {"scale": 50, "gains": {k0: 9, k1: -3}})
        self.assertEqual(out["s2Edits"], {})
        # 3. Ambiguous rename (server applied it): retargeted to B.
        self.assertEqual(out["s3EditsAfterReconcile"], {"B": {k0: 9}})
        self.assertEqual(len(out["s3"]), 1)
        self.assertEqual(list(out["s3"][0][1]["groups"]), ["B"])
        # 4. Delete success: dropped silently, record + flag cleared.
        self.assertEqual(out["s4"], [])
        self.assertEqual(out["s4Edits"], {})
        self.assertFalse(out["s4Pending"])
        # 5. Genuine delete failure: restored against A and written.
        self.assertEqual(len(out["s5"]), 1)
        self.assertEqual(list(out["s5"][0][1]["groups"]), ["A"])
        self.assertEqual(eq_of(out["s5"][0])["gains"][k0], 9)
        # 6. Ambiguous delete, group gone: discarded, nothing written.
        self.assertEqual(out["s6"], [])
        self.assertEqual(out["s6Edits"], {})
        self.assertFalse(out["s6Pending"])
        # 7. Suspended A + newer GLOBAL pending: global first, then A.
        self.assertEqual([w[0] for w in out["s7"]], ["/api/config", "/api/mix"])
        self.assertEqual(list(out["s7"][1][1]["groups"]), ["A"])
        # 8. Stale-name cancel after retarget is a no-op: B still writes.
        self.assertEqual(len(out["s8"]), 1)
        self.assertEqual(list(out["s8"][0][1]["groups"]), ["B"])
        # 9. Cancel discards the pending save and its edit record.
        self.assertEqual(out["s9"], {"writes": [], "edits": {}})
        # 10. Failure keeps the record; retry succeeds and clears it.
        self.assertEqual(out["s10a"]["edits"], {"A": {k0: 5}})
        self.assertEqual(len(out["s10a"]["writes"]), 1)
        self.assertEqual(eq_of(out["s10a"]["writes"][0]), {"scale": 100, "gains": {k0: 5}})
        self.assertEqual(out["s10b"]["edits"], {})
        self.assertEqual(len(out["s10b"]["writes"]), 2)
        self.assertEqual(eq_of(out["s10b"]["writes"][1]), {"scale": 100, "gains": {k0: 5}})
        # 11. First success clears only its carried key; the second
        #     edit (landed mid-flight) survives and clears on its own
        #     success.
        self.assertEqual(out["s11MidEdits"], {"A": {k1: -7}})
        self.assertEqual(eq_of(out["s11Writes"][0]), {"scale": 100, "gains": {k0: 5}})
        self.assertEqual(eq_of(out["s11Writes"][1]), {"scale": 100, "gains": {k0: 5, k1: -7}})
        self.assertEqual(out["s11FinalEdits"], {})
        # 12. Discard is scoped to one group only.
        self.assertEqual(out["s12Edits"], {"B": {k0: 2}})
        # Productive handlers wire the EQ lifecycle around the same
        # group requests, before the request fires.
        save_editor = JS[JS.index("async function saveGroupEditor"):JS.index("async function saveGroupEditor") + 2200]
        self.assertLess(
            save_editor.index("suspendPendingEqGroup(dialog.previous)"),
            save_editor.index('action("/api/group"'),
        )
        self.assertIn("suspendedEq.group = name", save_editor)
        self.assertIn("await restoreSuspendedEqAfterRenameFailure(suspendedEq, name)", save_editor)
        self.assertIn("retargetGroupEqEdits(dialog.previous, name)", save_editor)
        delete_group = JS[JS.index("async function deleteGroup"):JS.index("async function deleteGroup") + 900]
        self.assertLess(
            delete_group.index("suspendPendingEqGroup(name)"),
            delete_group.index('action("/api/group"'),
        )
        self.assertIn("await restoreSuspendedEqAfterDeleteFailure(suspendedEq)", delete_group)
        self.assertIn("discardGroupEqEdits(name)", delete_group)

    def test_eq_external_disappearance_cancels_only_that_group(self):
        # Behavioural (6.2c.5, S31): run the production action() queue,
        # applySnapshot, setter and EQ capture/persist blocks under
        # Node with a deferred fake api. When the selected group
        # vanishes externally while scope=GROUP: scope returns to
        # GLOBAL immediately, only that group's pending EQ save is
        # cancelled (GLOBAL pendings survive and flush), its edit
        # record is discarded, an in-flight GROUP write is reconciled
        # without resurrecting the group, and a later fallback
        # selection never re-enters GROUP.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        action_block = JS[JS.index("let actionQueue"):JS.index("function applySnapshot")]
        apply_block = JS[JS.index("function applySnapshot"):JS.index("function config()")]
        block_a = JS[JS.index("function eqLocked"):JS.index("function bandGain")]
        block_b = JS[JS.index("function captureGlobalEqPayload"):JS.index("function storeEqMemory")]
        harness = """
const elements = new Map();
function el(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      disabled: false, hidden: false, textContent: "", title: "", tabIndex: 0, value: "", attrs: {},
      classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    });
  }
  return elements.get(id);
}
function $(id) { return el(id); }
function setText(node, text) { if (node) node.textContent = text; }
function setAttr(node, key, value) { if (node) { node.attrs = node.attrs || {}; node.attrs[key] = value; } }
const document = { querySelector: () => null, querySelectorAll: () => [] };
let timers = new Map();
let nextTimer = 1;
const window = {
  setTimeout: (fn) => { const id = nextTimer++; timers.set(id, fn); return id; },
  clearTimeout: (id) => timers.delete(id),
};
function fireTimers() { const fns = [...timers.values()]; timers.clear(); fns.forEach((fn) => fn()); }
function clamp(value, lo, hi) { return Math.min(hi, Math.max(lo, value)); }
function eqBands() { return state.eq.bands; }
function renderEqBands() {}
function renderEqControls() {}
function drawEq() {}
function renderAll() {}
function syncCompFromSnapshot() {}
function toast() {}
let attempts = [];
let deferreds = [];
function api(path, body) {
  attempts.push([path, JSON.parse(JSON.stringify(body))]);
  return new Promise((resolve, reject) => deferreds.push({ path, body, resolve, reject }));
}
const planBands = [
  { freq: 100, type: "bell", slope: 24, q: 1.4, gain: 3, enabled: true, solo: false, color: "#111111" },
  { freq: 1000, type: "bell", slope: 24, q: 1.4, gain: -2, enabled: true, solo: false, color: "#222222" },
];
function groupByName(name) { return state.snapshot?.config?.groups?.[name] ? { name } : null; }
function groupBus(name) { return state.snapshot?.mix?.groups?.[name] || {}; }
function compGroupName() { return state.selectedGroup && groupByName(state.selectedGroup) ? state.selectedGroup : null; }
const state = {
  selectedGroup: "A",
  selectedIp: null,
  popoverIp: null,
  eqScope: "group",
  snapshot: null,
  eq: { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, groupEdits: {}, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null },
};
function config() { return state.snapshot?.config || {}; }
""" + action_block + apply_block + block_a + block_b + """
const K0 = eqBandKey(planBands[0]);
const K1 = eqBandKey(planBands[1]);
const tick = () => new Promise((r) => setTimeout(r, 0));
function initialSnapshot() {
  return {
    bands: [{ ...planBands[0] }, { ...planBands[1] }],
    config: { groups: { A: ["192.0.2.11"], B: ["192.0.2.12"] }, react_eq_scale: 100, react_eq_adaptive: true },
    mix: { groups: { A: { eq: { scale: 50, gains: { [K0]: 6, [K1]: -3 } } }, B: { eq: null } } },
    lights: [],
  };
}
function vanishSnapshot(band0Gain) {
  return {
    bands: [{ ...planBands[0], gain: band0Gain }, { ...planBands[1] }],
    config: { groups: { B: ["192.0.2.12"] }, react_eq_scale: 100, react_eq_adaptive: true },
    mix: { groups: { B: { eq: null } } },
    lights: [],
  };
}
function reset(scope) {
  attempts = []; deferreds = []; timers.clear(); nextTimer = 1;
  state.selectedGroup = "A";
  state.selectedIp = null;
  state.popoverIp = null;
  state.eqScope = scope;
  state.snapshot = initialSnapshot();
  state.eq = { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, groupEdits: {}, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null };
  actionQueue = Promise.resolve();
  syncEqFromSnapshot(true);
}
function editGain(index, value) {
  state.eq.bands[index].gain = value;
  noteGroupEqGainEdit(index);
  scheduleEqSave(60);
}
function cloneEdits() { return JSON.parse(JSON.stringify(state.eq.groupEdits || {})); }
const out = {};
(async () => {
  // V1: pending GROUP edit for the selected group; the group vanishes
  // externally. Only its pending save is cancelled (plus its edit
  // record), scope falls back to GLOBAL at once, and a later render
  // fallback selection stays in GLOBAL.
  reset("group");
  editGain(0, 9);
  out.v1EditsBefore = cloneEdits();
  applySnapshot(vanishSnapshot(3));
  out.v1After = {
    scope: state.eqScope, selected: state.selectedGroup,
    pendingSave: state.eq.pendingSave, edits: cloneEdits(), pending: state.eq.pending,
  };
  fireTimers();
  await tick();
  out.v1Attempts = attempts.map((a) => a[0]);
  setSelectedGroup("B");
  out.v1Fallback = {
    selected: state.selectedGroup, scope: state.eqScope,
    working: state.eq.bands.map((b) => b.gain), scale: state.eq.scale,
  };
  // V2: a pending GLOBAL save is not the vanished group's — it
  // survives the disappearance and the setter flushes it.
  reset("global");
  state.eq.bands[0].gain = 8;
  scheduleEqSave(60);
  applySnapshot(vanishSnapshot(3));
  await tick();
  out.v2AttemptsAfterVanish = attempts.map((a) => a[0]);
  out.v2AfterVanish = { scope: state.eqScope, selected: state.selectedGroup };
  deferreds[0].resolve(vanishSnapshot(8));
  await tick(); await tick();
  out.v2Attempts = attempts.map((a) => a[0]);
  // V3: GROUP write already fired and is queued behind an in-flight
  // GLOBAL write when the group vanishes. The GLOBAL write resolves,
  // then the GROUP persist reconciles: group gone, never sent.
  reset("global");
  state.eq.bands[0].gain = 8;
  scheduleEqSave(60);
  cancelEqGesture();
  flushEqPending();
  state.eqScope = "group";
  syncEqFromSnapshot(true);
  await tick();
  out.v3AfterGlobalSent = attempts.map((a) => a[0]);
  editGain(0, 9);
  fireTimers();
  await tick();
  out.v3BeforeResolve = attempts.map((a) => a[0]);
  applySnapshot(vanishSnapshot(3));
  out.v3AfterVanish = { scope: state.eqScope, edits: cloneEdits() };
  deferreds[0].resolve(vanishSnapshot(8));
  await tick(); await tick(); await tick();
  out.v3Attempts = attempts.map((a) => a[0]);
  out.v3Final = { scope: state.eqScope, selected: state.selectedGroup, pending: state.eq.pending };
  console.log(JSON.stringify(out));
})();
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "eqvanish.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True, timeout=30
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        k0 = "f100.00|bell|24|1.40"
        k1 = "f1000.00|bell|24|1.40"
        # V1: pending cancelled + record discarded + GLOBAL fallback.
        self.assertEqual(out["v1EditsBefore"], {"A": {k0: 9}})
        self.assertEqual(
            out["v1After"],
            {"scope": "global", "selected": None, "pendingSave": None, "edits": {}, "pending": False},
        )
        self.assertEqual(out["v1Attempts"], [])
        # renderGroupBus fallback selects B through the setter and
        # never re-enters GROUP; B inherits the global plan.
        self.assertEqual(out["v1Fallback"]["selected"], "B")
        self.assertEqual(out["v1Fallback"]["scope"], "global")
        self.assertEqual(out["v1Fallback"]["working"], [3, -2])
        self.assertEqual(out["v1Fallback"]["scale"], 100)
        # V2: GLOBAL pending survives and is flushed by the setter.
        self.assertEqual(out["v2AttemptsAfterVanish"], ["/api/config"])
        self.assertEqual(out["v2AfterVanish"], {"scope": "global", "selected": None})
        self.assertEqual(out["v2Attempts"], ["/api/config"])
        # V3: in-flight GROUP write never reaches the wire after the
        # group vanished — no resurrection, edit record discarded.
        self.assertEqual(out["v3AfterGlobalSent"], ["/api/config"])
        self.assertEqual(out["v3BeforeResolve"], ["/api/config"])
        self.assertEqual(out["v3AfterVanish"], {"scope": "global", "edits": {}})
        self.assertEqual(out["v3Attempts"], ["/api/config"])
        self.assertEqual(
            out["v3Final"],
            {"scope": "global", "selected": None, "pending": False},
        )
        # The fallback path goes through the centralized setter (which
        # never re-enters GROUP), and applySnapshot cancels before it.
        bus = JS[JS.index("function renderGroupBus"):JS.index("function renderGroupBus") + 400]
        self.assertIn("setSelectedGroup(group.name)", bus)
        apply_slice = JS[JS.index("function applySnapshot"):JS.index("function applySnapshot") + 1500]
        self.assertLess(
            apply_slice.index("cancelEqPending(vanished)"),
            apply_slice.index("setSelectedGroup(null)"),
        )

    def test_initial_render_fallback_selects_group_and_syncs_eq(self):
        # Behavioural (6.2c.6, S32): run the actual renderGroupBus and
        # centralized setter/sync blocks from app.js under Node with no
        # selection yet. The initial-render fallback must select the
        # first group through the setter and synchronize the EQ working
        # copy from the snapshot immediately (scope stays GLOBAL).
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        block_a = JS[JS.index("function eqLocked"):JS.index("function bandGain")]
        bus_block = JS[JS.index("function renderGroupBus"):JS.index("function renderShaper")]
        harness = """
const elements = new Map();
function el(id) {
  if (!elements.has(id)) {
    elements.set(id, {
      disabled: false, hidden: false, textContent: "", title: "", tabIndex: 0, value: "", dataset: {},
      style: { width: "", setProperty() {} },
      classList: { _set: new Set(), toggle(cls, on) { on ? this._set.add(cls) : this._set.delete(cls); } },
    });
  }
  return elements.get(id);
}
function $(id) { return el(id); }
function setText(node, text) { if (node) node.textContent = text; }
function setAttr(node, key, value) { if (node) node[key] = value; }
const document = { querySelector: () => null, querySelectorAll: () => [], activeElement: null };
const window = { clearTimeout() {}, setTimeout: () => 7 };
function clamp(value, lo, hi) { return Math.min(hi, Math.max(lo, value)); }
function esc(v) { return String(v ?? ""); }
function toast() {}
function fireEqSave() {}
function mountHTML() { return false; }
function paintColors() {}
function groupAudible() { return true; }
function groupUi() { return { on: true, collapsed: false, mute: false, solo: false }; }
function setFill() {}
function colorOf() { return "#fcbe11"; }
function lightByIp(ip) {
  return { ip, name: ip, range_order: 0, zone: "auto", enabled: true, state: true, online: true, dimming: 50 };
}
function trackByIp() { return { level: 50, dimming: 50 }; }
const planBands = [
  { freq: 100, type: "bell", slope: 24, q: 1.4, gain: 3, enabled: true, solo: false, color: "#111111" },
  { freq: 1000, type: "bell", slope: 24, q: 1.4, gain: -2, enabled: true, solo: false, color: "#222222" },
];
const groupList = [
  { name: "A", ips: ["192.0.2.11"], gain: 0.8, dim: 80 },
  { name: "B", ips: ["192.0.2.12"], gain: 1, dim: 100 },
];
function groups() { return groupList; }
function groupByName(name) { return groupList.find((g) => g.name === name) || null; }
let busData = null;
function groupBus(name) { return (busData && busData[name]) || {}; }
const state = {
  selectedGroup: null,
  selectedIp: "192.0.2.11",
  eqScope: "global",
  snapshot: { bands: planBands, config: { react_eq_scale: 100, react_eq_adaptive: true } },
  eq: { bands: [], scale: 100, adaptive: true, selected: 0, signature: "", pending: false, pendingSave: null, groupEdits: {}, scheduled: 0, dragging: null, knobDrag: null, rowDrag: null },
};
function config() { return state.snapshot.config; }
""" + block_a + bus_block + """
const K0 = eqBandKey(planBands[0]);
const K1 = eqBandKey(planBands[1]);
busData = { A: { eq: { scale: 50, gains: { [K0]: 6, [K1]: -3 } } }, B: { eq: null } };
const out = {};
renderGroupBus();
out.afterInitialRender = {
  selected: state.selectedGroup,
  scope: state.eqScope,
  bands: state.eq.bands.map((b) => [b.freq, b.gain]),
  scale: state.eq.scale,
  busName: el("groupBusName").textContent,
};
console.log(JSON.stringify(out));
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "eqinitial.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True, timeout=30
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        # Fallback selected A through the setter and the EQ working
        # copy was synchronized from the snapshot in the same pass.
        self.assertEqual(
            out["afterInitialRender"],
            {
                "selected": "A",
                "scope": "global",
                "bands": [[100, 3], [1000, -2]],
                "scale": 100,
                "busName": "A",
            },
        )

    def test_bypass_keeps_the_band_plan(self):
        self.assertIn("react_eq_enabled", JS)
        self.assertIn("react_eq_enabled", WEBUI)
        self.assertIn('title="EQ enabled"', HTML)
        self.assertIn("anull", CORE + LUA)
        for selector in (".device.off", ".bypass-tag", ".dev-bypassed"):
            with self.subTest(selector=selector):
                self.assertIn(selector, CSS)


class DynamicsTests(unittest.TestCase):
    def test_comp_is_a_light_drive_stage_not_an_audio_compressor(self):
        self.assertIn("Shapes the light drive only. mpv's audio is never compressed.", HTML)
        self.assertIn("LIGHT 0 %", HTML)
        self.assertIn("transfer · live", HTML)
        self.assertIn("function drawScope", JS)
        self.assertIn('$("driveVal")', JS)
        self.assertIn("react_comp_enabled", JS)
        self.assertIn("react_comp_enabled", WEBUI)

    def test_threshold_minimum_is_minus_36_at_the_left_end(self):
        self.assertIn('data-knob="threshold" data-min="-36" data-max="0"', HTML)
        for knob in ("threshold", "punch", "attack", "release"):
            with self.subTest(knob=knob):
                self.assertIn(f'data-knob="{knob}"', HTML)
        for source in (JS, WEBUI):
            self.assertIn("-36", source)
        self.assertIn("AUDIO_WINDOW_DB", CORE)

    def test_auto_release_and_preset_live_in_dynamics(self):
        self.assertIn('id="compPreset"', HTML)
        self.assertIn('id="compAuto"', HTML)
        self.assertIn("AUDIO_PRESETS", CORE)
        self.assertIn("react_auto", JS)
        self.assertIn("react_threshold", JS)
        self.assertIn("react_punch", JS)

    def test_dynamics_scope_selector_and_inheritance_state(self):
        # Stage 6.1: one Dynamics module, two contexts. GLOBAL keeps the
        # existing config path; GROUP edits only groups[name].dyn in the
        # mix bus and shows INHERIT GLOBAL until the first edit.
        for element_id in ("compScopeGlobal", "compScopeGroup", "compInherit", "compScopeState"):
            with self.subTest(element=element_id):
                self.assertIn(f'id="{element_id}"', HTML)
        self.assertIn("INHERIT GLOBAL", JS)
        self.assertIn("compEffective", JS)
        self.assertIn("saveGroupDyn", JS)
        self.assertIn('"/api/mix"', JS)
        self.assertIn("dyn", WEBUI)

    def test_chain_still_has_six_modules(self):
        # Group scope must not become a seventh device or a second chain.
        self.assertEqual(HTML.count('class="device '), 6)

    def test_debounced_save_keeps_its_captured_target(self):
        # Behavioural: run the actual capture/debounce block from app.js
        # under Node with fake timers. A save must land in the context
        # captured at schedule time, never in the context selected when
        # the timer fires, and Inherit must cancel its group's pending
        # save so no timer recreates the override afterwards.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        start = JS.index("// --- comp save capture")
        end = JS.index("// --- end comp save capture ---")
        block = JS[start:end]
        harness = """
let writes = [];
let timers = new Map();
let nextTimer = 1;
const window = {
  setTimeout: (fn) => { const id = nextTimer++; timers.set(id, fn); return id; },
  clearTimeout: (id) => timers.delete(id),
};
function fireTimers() { const fns = [...timers.values()]; timers.clear(); fns.forEach((fn) => fn()); }
const state = { compScope: "group", comp: { threshold: -20, attack: 2, release: 80, punch: 2 } };
let selected = "A";
function compGroupName() { return selected; }
function compEffective() { return { auto: "ssl", enabled: true }; }
function action(url, payload) { writes.push([url, payload]); }
""" + block + """
function reset() {
  writes = []; timers.clear(); compPending = null;
  state.compScope = "group"; selected = "A";
  state.comp = { threshold: -20, attack: 2, release: 80, punch: 2 };
}
const out = {};
reset(); state.comp.threshold = -24; saveComp(); selected = "B"; fireTimers(); out.s1 = writes;
reset(); saveComp(); state.compScope = "global"; fireTimers(); out.s2 = writes;
reset(); saveComp(); cancelPendingCompSave("A");
action("/api/mix", { groups: { A: { dyn: null } } }, null); fireTimers(); out.s3 = writes;
reset(); state.compScope = "global"; saveComp(); state.compScope = "group"; selected = "B"; fireTimers(); out.s4 = writes;
// 5. Edit A, switch to B and edit B: A flushes first, B follows — neither lost.
reset(); saveComp(); selected = "B"; state.comp.threshold = -10; saveComp(); fireTimers(); out.s5 = writes;
// 6. Edit A, switch to GLOBAL and edit there: both writes survive, in order.
reset(); saveComp(); state.compScope = "global"; state.comp.threshold = -15; saveComp(); fireTimers(); out.s6 = writes;
// 7. Edit GLOBAL, switch to Group A and edit there: both writes survive.
reset(); state.compScope = "global"; saveComp(); state.compScope = "group"; selected = "A"; state.comp.threshold = -28; saveComp(); fireTimers(); out.s7 = writes;
// 8. A group-scoped cancel never touches a pending GLOBAL save.
reset(); state.compScope = "global"; saveComp(); cancelPendingCompSave("A"); fireTimers(); out.s8 = writes;
// 9. A group-scoped cancel never touches another group's pending save.
reset(); selected = "B"; saveComp(); cancelPendingCompSave("A"); fireTimers(); out.s9 = writes;
// 10. Immediate Group A update merges its pending edit and cancels its timer.
reset(); state.comp.threshold = -28; saveComp(); saveGroupDyn({ enabled: false }); fireTimers(); out.s10 = writes;
// 11. Immediate Group A update leaves a pending GLOBAL save alive.
reset(); state.compScope = "global"; saveComp(); state.compScope = "group"; selected = "A"; saveGroupDyn({ enabled: false }); fireTimers(); out.s11 = writes;
// 12. Edit A, rename A->B succeeds before expiry: suspend, retarget to
//     B, restore — the pending edit follows and writes to B only.
reset(); saveComp(); { const s = suspendPendingCompGroup("A"); s.group = "B"; restoreSuspendedCompSave(s); } fireTimers(); out.s12 = writes;
// 13. Edit A, delete A succeeds before expiry: suspend and drop. No write.
reset(); saveComp(); suspendPendingCompGroup("A"); fireTimers(); out.s13 = writes;
// 14. After retargeting A->B, a cancel for the stale name A is a no-op.
reset(); saveComp(); { const s = suspendPendingCompGroup("A"); s.group = "B"; restoreSuspendedCompSave(s); } cancelPendingCompSave("A"); fireTimers(); out.s14 = writes;
// 15. Rename in flight fails: suspended save restores against A and the
//     restored timer writes it there — nothing is lost or misaddressed.
reset(); saveComp(); { const s = suspendPendingCompGroup("A"); fireTimers(); out.s15a = [...writes]; restoreSuspendedCompSave(s); } fireTimers(); out.s15 = writes;
// 16. Delete in flight fails: suspended save restores against A.
reset(); saveComp(); { const s = suspendPendingCompGroup("A"); restoreSuspendedCompSave(s); } fireTimers(); out.s16 = writes;
// 17. While suspended, no timer fires for the suspended group.
reset(); saveComp(); suspendPendingCompGroup("A"); fireTimers(); out.s17 = writes;
// 18. While A is suspended, a GLOBAL edit schedules; restoring A flushes
//     the global write first, then A follows on its own timer. Both land.
reset(); saveComp(); { const s = suspendPendingCompGroup("A"); state.compScope = "global"; state.comp.threshold = -15; saveComp(); restoreSuspendedCompSave(s); } fireTimers(); out.s18 = writes;
// 19. Rename response lost but server applied it: reconcile retargets to B.
reset(); saveComp(); { const s = suspendPendingCompGroup("A"); restoreSuspendedCompSave(resolveSuspendedAfterFailure(s, ["B"], "B")); } fireTimers(); out.s19 = writes;
// 20. Rename genuinely failed (A still exists): restore targets A.
reset(); saveComp(); { const s = suspendPendingCompGroup("A"); restoreSuspendedCompSave(resolveSuspendedAfterFailure(s, ["A"], "B")); } fireTimers(); out.s20 = writes;
// 21. Delete response lost but server applied it: group gone, save discarded.
reset(); saveComp(); { const s = suspendPendingCompGroup("A"); restoreSuspendedCompSave(resolveSuspendedAfterFailure(s, [], null)); } fireTimers(); out.s21 = writes;
// 22. Delete genuinely failed (A still exists): restore targets A.
reset(); saveComp(); { const s = suspendPendingCompGroup("A"); restoreSuspendedCompSave(resolveSuspendedAfterFailure(s, ["A"], null)); } fireTimers(); out.s22 = writes;
console.log(JSON.stringify(out));
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "harness.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True, timeout=30
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        # 1. Edit A, switch to B before the timer: write stays aimed at A
        #    with the values captured at schedule time.
        (url, payload), = out["s1"]
        self.assertEqual(url, "/api/mix")
        self.assertEqual(list(payload["groups"]), ["A"])
        self.assertEqual(
            payload["groups"]["A"]["dyn"],
            {"threshold": -24, "attack": 2, "release": 80, "punch": 2, "auto": "ssl", "enabled": True},
        )
        # 2. Edit A, switch to GLOBAL: still addressed to A.
        (url, payload), = out["s2"]
        self.assertEqual(url, "/api/mix")
        self.assertEqual(list(payload["groups"]), ["A"])
        # 3. Edit A, Inherit: cancel + dyn null, and no timer recreates it.
        self.assertEqual(out["s3"], [["/api/mix", {"groups": {"A": {"dyn": None}}}]])
        # 4. Edit GLOBAL, switch to GROUP B: pending write stays global.
        (url, payload), = out["s4"]
        self.assertEqual(url, "/api/config")
        self.assertEqual(payload["react_threshold"], -20)
        # The Inherit handler itself cancels before submitting null.
        handler = JS[JS.index('on("compInherit"'):JS.index('on("compInherit"') + 300]
        self.assertLess(
            handler.index("cancelPendingCompSave(name)"),
            handler.index("dyn: null"),
        )
        # 5. A then B edits: A flushes first with its captured values,
        #    then B writes after its own debounce. Neither is lost.
        self.assertEqual([w[0] for w in out["s5"]], ["/api/mix", "/api/mix"])
        self.assertEqual(list(out["s5"][0][1]["groups"]), ["A"])
        self.assertEqual(out["s5"][0][1]["groups"]["A"]["dyn"]["threshold"], -20)
        self.assertEqual(list(out["s5"][1][1]["groups"]), ["B"])
        self.assertEqual(out["s5"][1][1]["groups"]["B"]["dyn"]["threshold"], -10)
        # 6. A then GLOBAL: mix write for A, then the global config write.
        self.assertEqual([w[0] for w in out["s6"]], ["/api/mix", "/api/config"])
        self.assertEqual(out["s6"][1][1]["react_threshold"], -15)
        # 7. GLOBAL then A: config write first, then the mix write for A.
        self.assertEqual([w[0] for w in out["s7"]], ["/api/config", "/api/mix"])
        self.assertEqual(out["s7"][1][1]["groups"]["A"]["dyn"]["threshold"], -28)
        # 8. Cancel scoped to a group leaves a pending GLOBAL save intact.
        self.assertEqual(out["s8"], [["/api/config", out["s8"][0][1]]])
        self.assertEqual(out["s8"][0][1]["react_threshold"], -20)
        # 9. Cancel scoped to A leaves B's pending save intact.
        (url, payload), = out["s9"]
        self.assertEqual(url, "/api/mix")
        self.assertEqual(list(payload["groups"]), ["B"])
        # 10. Immediate A write merges the pending A edit (threshold -28
        #     survives into the payload) and the timer writes nothing more.
        (url, payload), = out["s10"]
        self.assertEqual(url, "/api/mix")
        self.assertEqual(payload["groups"]["A"]["dyn"]["threshold"], -28)
        self.assertFalse(payload["groups"]["A"]["dyn"]["enabled"])
        # 11. Immediate A write does not discard a pending GLOBAL save.
        self.assertEqual([w[0] for w in out["s11"]], ["/api/mix", "/api/config"])
        # 12. Rename retargets the pending edit: one write, to B only.
        (url, payload), = out["s12"]
        self.assertEqual(url, "/api/mix")
        self.assertEqual(list(payload["groups"]), ["B"])
        self.assertEqual(payload["groups"]["B"]["dyn"]["threshold"], -20)
        # 13. Delete cancels the pending edit: nothing is written.
        self.assertEqual(out["s13"], [])
        # 14. A cancel for the pre-rename name does not kill the retargeted save.
        (url, payload), = out["s14"]
        self.assertEqual(list(payload["groups"]), ["B"])
        # 15. Failed rename: nothing fires while suspended, then the
        #     restored save writes to A (the name that still exists).
        self.assertEqual(out["s15a"], [])
        (url, payload), = out["s15"]
        self.assertEqual(list(payload["groups"]), ["A"])
        # 16. Failed delete: same restore path, write lands on A.
        (url, payload), = out["s16"]
        self.assertEqual(list(payload["groups"]), ["A"])
        # 17. While suspended the timer is stopped: no write at all.
        self.assertEqual(out["s17"], [])
        # 18. Suspended A + newer GLOBAL pending: restoring flushes the
        #     global write first, then A follows — both survive.
        self.assertEqual([w[0] for w in out["s18"]], ["/api/config", "/api/mix"])
        self.assertEqual(out["s18"][0][1]["react_threshold"], -15)
        self.assertEqual(list(out["s18"][1][1]["groups"]), ["A"])
        # 19. Ambiguous rename failure reconciled to B (server applied it).
        (url, payload), = out["s19"]
        self.assertEqual(list(payload["groups"]), ["B"])
        # 20. Genuine rename failure: restored against A.
        (url, payload), = out["s20"]
        self.assertEqual(list(payload["groups"]), ["A"])
        # 21. Ambiguous delete failure reconciled to gone: nothing written.
        self.assertEqual(out["s21"], [])
        # 22. Genuine delete failure: restored against A.
        (url, payload), = out["s22"]
        self.assertEqual(list(payload["groups"]), ["A"])
        # Lifecycle handlers suspend before their request and resolve the
        # suspended save from the outcome (restore on failure included).
        save_editor = JS[JS.index("async function saveGroupEditor"):JS.index("async function saveGroupEditor") + 1750]
        self.assertLess(
            save_editor.index("suspendPendingCompGroup(dialog.previous)"),
            save_editor.index('action("/api/group"'),
        )
        self.assertIn("suspended.group = name", save_editor)
        self.assertIn("await reconciledSuspendedSave(suspended, name)", save_editor)
        delete_group = JS[JS.index("async function deleteGroup"):JS.index("async function deleteGroup") + 900]
        self.assertLess(
            delete_group.index("suspendPendingCompGroup(name)"),
            delete_group.index('action("/api/group"'),
        )
        self.assertIn("await reconciledSuspendedSave(suspended)", delete_group)

    def test_action_queue_serializes_overlapping_writes(self):
        # Behavioural: the production action() promise queue must issue
        # and complete overlapping mix writes in order, even when the
        # first request is slower than the second would be on its own.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        start = JS.index("let actionQueue")
        end = JS.index("function applySnapshot")
        block = JS[start:end]
        harness = """
const calls = [];
const completed = [];
const delays = { A: 40, B: 0 };
function api(path, body) {
  const key = Object.keys(body.groups || {})[0] || "?";
  calls.push(key);
  return new Promise((resolve) => setTimeout(() => { completed.push(key); resolve({}); }, delays[key] || 0));
}
function toast() {}
function applySnapshot() {}
""" + block + """
(async () => {
  const first = action("/api/mix", { groups: { A: { dyn: {} } } }, null);
  const second = action("/api/mix", { groups: { B: { dyn: {} } } }, null);
  await Promise.all([first, second]);
  console.log(JSON.stringify({ calls, completed }));
})();
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "queue.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True, timeout=30
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(out["calls"], ["A", "B"])
        self.assertEqual(out["completed"], ["A", "B"])

    def test_action_queue_survives_a_failed_request(self):
        # A rejected request resolves to null inside action() and must
        # not poison the queue: the next valid request still executes,
        # in order.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available for the JS behaviour test")
        start = JS.index("let actionQueue")
        end = JS.index("function applySnapshot")
        block = JS[start:end]
        harness = """
const attempts = [];
const completed = [];
function api(path, body) {
  const key = Object.keys(body.groups || {})[0] || "?";
  attempts.push(key);
  return new Promise((resolve, reject) => setTimeout(() => {
    if (key === "A") reject(new Error("boom"));
    else { completed.push(key); resolve({ ok: true }); }
  }, key === "A" ? 20 : 0));
}
function toast() {}
function applySnapshot() {}
""" + block + """
(async () => {
  const first = action("/api/mix", { groups: { A: { dyn: {} } } }, null);
  const second = action("/api/mix", { groups: { B: { dyn: {} } } }, null);
  const results = await Promise.all([first, second]);
  console.log(JSON.stringify({
    attempts,
    completed,
    results: results.map((r) => (r === null ? null : "ok")),
  }));
})();
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "queue-fail.js"
            script.write_text(harness, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True, timeout=30
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(out["attempts"], ["A", "B"])
        self.assertEqual(out["completed"], ["B"])
        self.assertEqual(out["results"], [None, "ok"])


class CspSafeMarkupTests(unittest.TestCase):
    def test_no_inline_style_attributes(self):
        for source, name in ((HTML, "index.html"), (JS, "app.js")):
            for quote in ('"', "'"):
                with self.subTest(file=name, quote=quote):
                    self.assertNotIn(f"style={quote}", source)

    def test_no_inline_event_handlers(self):
        for handler in ("onclick=", "onchange=", "oninput=", "onload="):
            with self.subTest(handler=handler):
                self.assertNotIn(handler, HTML)
                self.assertNotIn(handler, JS)

    def test_dynamic_colours_go_through_one_painter(self):
        self.assertIn("function paintColors", JS)
        self.assertIn('querySelectorAll("[data-c]")', JS)
        self.assertIn('setProperty("--c", node.dataset.c)', JS)
        self.assertIn("data-c=", HTML)
        self.assertIn("data-c=", JS)

    def test_panel_csp_has_no_unsafe_inline(self):
        self.assertIn("style-src 'self'", WEBUI)
        self.assertIn("script-src 'self'", WEBUI)
        self.assertNotIn("unsafe-inline", WEBUI)

    def test_no_external_or_built_assets(self):
        self.assertNotIn("@import", CSS)
        self.assertNotIn("http://", HTML)
        self.assertNotIn("https://", HTML)
        self.assertNotIn("<script src=\"http", HTML)
        self.assertNotIn("import ", JS[:200])
        self.assertNotIn("require(", JS)


class KeyboardFocusTests(unittest.TestCase):
    def test_r7a_semantic_anchors(self):
        # R7a: EQ knobs take keyboard steps; the band strip keeps focus
        # across selection/polls; mixer names are real buttons; palette
        # entries are buttons with Alt+Enter for colour B.
        knobs = JS[JS.index('document.querySelectorAll(".eq-knob")'):JS.index("// Compressor controls")]
        self.assertIn('knob.addEventListener("keydown"', knobs)
        self.assertIn('event.key === "PageUp"', knobs)
        bands = JS[JS.index("function renderEqBands"):JS.index("function eqBandGainText")]
        self.assertIn("mountHTML(host, html, plan)", bands)
        self.assertNotIn('tabindex="0"', bands)
        self.assertIn("Band ${index + 1} power", bands)
        self.assertIn("Band ${index + 1} shape", bands)
        self.assertIn('on("eqBands", "focusin"', JS)
        self.assertIn('[data-group-select]', JS)
        self.assertNotIn("channel.tabIndex = 0", JS.split("function channelStrip")[1].split("function groupStrip")[0])
        self.assertIn('<button type="button" data-palette=', JS)
        self.assertIn('on("palette", "keydown"', JS)
        # Dialog errors, popover/drawer focus restoration, inert siblings.
        for dialog_id in ("groupEditor", "sceneEditor", "setupEditor", "logEditor"):
            with self.subTest(dialog=dialog_id):
                self.assertIn(f'id="{dialog_id}Error"', HTML)
        self.assertIn("function setDialogError", JS)
        self.assertIn("popoverReturnFocus", JS)
        self.assertIn("function openActivityDrawer", JS)
        self.assertIn("function closeActivityDrawer", JS)
        self.assertNotIn('id="logView" aria-live', HTML)
        self.assertIn('id="statusDot" aria-label="Panel status"', HTML.replace('type="button" class="logo" id="statusDot"', 'id="statusDot"'))
        self.assertIn("[role='slider'], .eq-knob", JS)
        # R7b: one step source for EQ wheel+keyboard, slope value in its
        # accessible name, palette label per mode, role=img indicators.
        self.assertIn("const EQ_KNOB_STEPS = { freq: 0.08, gain: 0.5, q: 0.1 }", JS)
        self.assertIn("const eqKnobStep = (key, fine = 1)", JS)
        self.assertEqual(JS.count("eqKnobStep(key"), 2)
        self.assertIn("Band ${index + 1} slope ${Number(band.slope) || 24} dB", JS)
        self.assertIn("Set soft colour ${color} (Alt+Enter for loud)", JS)
        self.assertIn('id="groupBusPower" role="switch"', HTML)
        self.assertIn("closeTrackPopover(false)", JS)

    def test_browser_tabs_follow_the_tablist_pattern(self):
        self.assertIn('role="tablist"', HTML)
        self.assertIn('aria-label="Browser sections"', HTML)
        # Three browser tabs inside Rooms plus five shell tabs.
        self.assertEqual(HTML.count('role="tab"'), 8)
        self.assertEqual(HTML.count('role="tabpanel"'), 8)
        self.assertIn('aria-label="Views"', HTML)
        for tab in ("now", "rooms", "scenes", "mixer", "devices"):
            with self.subTest(shell_tab=tab):
                self.assertIn(f'aria-controls="view-{tab}"', HTML)
        self.assertIn("function openShellTab", JS)
        self.assertIn("if (button.tabIndex !== tabIndex) button.tabIndex = tabIndex", JS)
        for tab in ("lights", "groups"):
            with self.subTest(tab=tab):
                self.assertIn(f'id="tab-{tab}"', HTML)
                self.assertIn(f'aria-controls="panel-{tab}"', HTML)
                self.assertIn(f'id="panel-{tab}"', HTML)
                self.assertIn(f'aria-labelledby="tab-{tab}"', HTML)
        # The browser's Devices tab carries its own id so the shell
        # tab-devices stays unique.
        self.assertIn('id="tab-browser-devices"', HTML)
        self.assertIn('aria-controls="panel-devices"', HTML)
        self.assertIn('id="panel-devices"', HTML)
        self.assertIn('aria-labelledby="tab-browser-devices"', HTML)
        self.assertIn("button.tabIndex = active ? 0 : -1", JS)
        self.assertIn('event.key === "ArrowRight"', JS)
        self.assertIn('event.key === "ArrowLeft"', JS)

    def test_switches_are_native_buttons(self):
        for control in ("autoLux", "whiteLeds", "dryRun",
                        "directorEnabled", "directorEffects",
                        "directorEffectBreathing", "directorEffectCandle",
                        "directorEffectHeartbeat", "directorEffectSuspense",
                        "directorEffectBeat", "directorEffectFlash"):
            with self.subTest(control=control):
                self.assertIn(f'<button type="button" class="switch bench-switch" id="{control}" role="switch"', HTML)

    def test_every_form_control_has_a_name(self):
        for control, label in (
            ("search", "Search lights, groups and devices"),
            ("bulbDim", "Bulb dimming"),
            ("strength", "Reaction strength"),
            ("reactionSelect", "Reaction"),
            ("colorMode", "Color mode"),
            ("sampling", "Capture and fade preset"),
            ("styleSelect", "Style"),
            ("pickMediaBtn", "Choose a video file"),
            ("directorSensitivity", "Director sensitivity"),
            ("directorRate", "Director analysis rate"),
            ("videoSource", "Video source"),
            ("screenMonitor", "Screen monitor"),
            ("screenFps", "Screen capture rate"),
            ("audioSource", "Audio source"),
            ("directorEffectBreathing", "Breathing effect"),
            ("directorEffectCandle", "Candle effect"),
            ("directorEffectHeartbeat", "Heartbeat effect"),
            ("directorEffectSuspense", "Suspense effect"),
            ("directorEffectBeat", "Beat effect"),
            ("directorEffectFlash", "Flash effect"),
        ):
            with self.subTest(control=control):
                self.assertIn(f'id="{control}"', HTML)
                self.assertIn(f'aria-label="{label}"', HTML)

    def test_dialogs_trap_and_restore_focus(self):
        for function in ("showDialog", "hideDialog", "trapDialogFocus"):
            with self.subTest(function=function):
                self.assertIn(f"function {function}", JS)
        self.assertIn("app.inert = stillOpen", JS)
        self.assertIn("popover.inert = stillOpen", JS)
        self.assertIn("dialogReturnFocus", JS)
        self.assertIn('if (event.key === "Tab")', JS)

    def test_render_preserves_focus(self):
        self.assertIn("function captureFocus", JS)
        self.assertIn("function restoreFocus", JS)
        self.assertIn("restoreFocus(root, focus)", JS)

    def test_narrow_navigation_uses_the_rooms_tab_not_a_drawer(self):
        # R1 correction: the drawer is fully deleted (no browse button,
        # no setDrawer state machine); narrow navigation is the Rooms
        # shell tab instead.
        self.assertNotIn("function setDrawer", JS)
        self.assertNotIn("syncDrawerMode", JS)
        self.assertNotIn("drawerReturnFocus", JS)
        self.assertNotIn('id="browseBtn"', HTML)
        self.assertNotIn('id="browserClose"', HTML)
        block = CSS[CSS.index("@media (max-width: 1180px)"):CSS.index("@media (max-width: 720px)")]
        self.assertIn(".spine-index { flex: 1 1 auto; min-width: 0; overflow-x: auto; scrollbar-width: none; }", block)
        self.assertIn(".view { overflow-y: auto; }", block)
        self.assertNotIn("position: fixed", block)
        self.assertNotIn(".browser.open", block)

    def test_shortcuts_use_physical_keys(self):
        self.assertIn('event.code === "Space"', JS)
        self.assertIn('event.code === "KeyS"', JS)
        self.assertIn("/^(Digit|Numpad)[1-9]$/.test(event.code)", JS)

    def test_theme_declares_dark_controls_and_contrast(self):
        self.assertIn("color-scheme: dark", CSS)
        self.assertEqual(TOKENS["--dim"].lower(), "#98989f")
        self.assertIn('name="theme-color"', HTML)
        self.assertIn("font-variant-numeric: tabular-nums", CSS)

    def test_computed_contrast_ratios_meet_the_floors(self):
        # R7c: relative-luminance ratios computed from the actual tokens.
        # Assumption (the only compositing the tokens need): every surface
        # is an rgba() white over the opaque --bg root, so surfaces are
        # composited over --bg first; control borders are then blended
        # over the composited surface they delimit. Pairs that cannot be
        # expressed this way (text over gradients/photos) are excluded.
        def parse(value):
            value = value.strip()
            if value.startswith("#"):
                digits = value[1:]
                return tuple(int(digits[i:i + 2], 16) for i in (0, 2, 4)), 1.0
            match = re.match(r"rgba\((\d+),\s*(\d+),\s*(\d+),\s*([0-9.]+)\)", value)
            self.assertIsNotNone(match, value)
            return tuple(int(match.group(i)) for i in (1, 2, 3)), float(match.group(4))

        def luminance(rgb):
            def channel(c):
                c = c / 255
                return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
            r, g, b = (channel(c) for c in rgb)
            return 0.2126 * r + 0.7152 * g + 0.0722 * b

        def ratio(fg, bg):
            first, second = luminance(fg), luminance(bg)
            return (max(first, second) + 0.05) / (min(first, second) + 0.05)

        bg, _ = parse(TOKENS["--bg"])

        def composite(token):
            rgb, alpha = parse(TOKENS[token])
            return tuple(round(rgb[i] * alpha + bg[i] * (1 - alpha)) for i in range(3))

        surfaces = {name: composite(token) for name, token in (
            ("panel", "--panel"), ("panel-2", "--panel-2"), ("well", "--well"))}
        for fg_token in ("--text", "--muted", "--dim"):
            fg, _ = parse(TOKENS[fg_token])
            for surface_name, surface in surfaces.items():
                with self.subTest(pair=f"{fg_token} on {surface_name}"):
                    self.assertGreaterEqual(ratio(fg, surface), 4.5)
        placeholder = re.search(r"\.search input::placeholder \{ color: ([^;]+); \}", CSS).group(1)
        if placeholder.startswith("var("):
            placeholder = TOKENS[placeholder[4:-1].strip()]
        placeholder_rgb, _ = parse(placeholder)
        self.assertGreaterEqual(ratio(placeholder_rgb, surfaces["well"]), 4.5)
        line_rgb, line_alpha = parse(TOKENS["--line-2"])
        for surface_name, surface in surfaces.items():
            border = tuple(round(line_rgb[i] * line_alpha + surface[i] * (1 - line_alpha)) for i in range(3))
            with self.subTest(pair=f"--line-2 on {surface_name}"):
                self.assertGreaterEqual(ratio(border, surface), 3.0)
        focus_rgb, _ = parse(TOKENS["--focus"])
        self.assertGreaterEqual(ratio(focus_rgb, surfaces["panel"]), 3.0)

    def test_target_floors_are_pinned(self):
        # R7c representative floors per family (24px piso, 44px primarios).
        for snippet in (
            ".power {\n  width: 24px; height: 24px;",
            "#masterPower, #manualPower { width: 44px; height: 44px; }",
            ".orb {\n  position: fixed;",
            ".logo {\n  width: 52px; height: 52px; flex: 0 0 auto;",
            ".ghost {\n  min-height: 24px;",
            ".range-order button { width: 24px; height: 24px;",
            ".switch { width: 44px; height: 24px;",
            "input[type=\"range\"].mixer-range { height: 46px; min-height: 46px;",
            ".eq-band.cut { flex-basis: 128px; min-width: 128px; }",
            ".group-editor #groupSave, .group-editor #sceneSave, .group-editor #setupSave { min-height: 44px; }",
            # R7d leftovers: member chips ride their own --line shadow,
            # browser fold/pick and card/channel names keep the 24px
            # floor, colour inputs are 24 tall, gaps are 8.
            "border: 1px solid var(--line-2); background: var(--panel);",
            ".plan-zone-pick {\n  display: inline-flex; align-items: center; gap: var(--space-1);",
            ".group-row .group-pick {\n  flex: 1; min-width: 0; min-height: 24px;",
            "#view-mixer .ch-name { font-size: 13px; min-height: 24px; }",
            ".color-input { width: 22px; min-height: 24px;",
            ".insp-row .color-input { width: 20px; min-height: 24px; }",
            ".range-stop input[type=\"color\"] {\n  width: 100%;\n  min-height: 24px;",
            ".range-order { display: inline-flex; align-items: center; gap: 8px;",
            ".spine-media { display: flex; flex-direction: column; gap: 4px; min-width: 0; padding: 4px 0; }",
            ".group-editor .swatches button:focus-visible { outline: 2px solid #fff;",
        ):
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, CSS)

    def test_responsive_closeout_pins(self):
        # R8: the brand/sync-state never collapse inside the scrolling
        # transport, Quit stays reachable at small widths, the Devices
        # bottom row never stacks, and the popover is solid + clamped.
        self.assertIn(".spine-brand { display: flex; align-items: center; gap: 10px; min-width: 0; flex: 0 0 auto; margin-bottom: 22px; }", CSS)
        self.assertIn("flex: 0 0 auto;", CSS.split(".sync-state {")[1].split("}")[0])
        # Negatives scoped to the small-width block that owns them, not
        # to the whole stylesheet.
        small_start = CSS.index("@media (max-width: 720px) {")
        small = CSS[small_start:small_start + 1500]
        self.assertNotIn(".mock-badge", CSS)
        self.assertNotIn(".quit { display: none; }", small)
        self.assertNotIn(".devices-bottom", small)
        # S6 micro: the single-column gb-grid/sources rules live in the
        # late 720 block so they win the cascade over the base rules.
        self.assertIn(".gb-grid { grid-template-columns: minmax(0, 1fr); }", CSS)
        self.assertIn(".plan-zone-pick {\n  display: inline-flex; align-items: center; gap: var(--space-1); flex: 1 1 160px;", CSS)
        # T1: the old transport bar is gone at every width; the spine
        # stays fixed until the 1180 collapse block owns it.
        mid_block = CSS[CSS.index("@media (max-width: 1600px) {"):CSS.index("@media (max-width: 1320px) {")]
        self.assertNotIn(".transport", mid_block)
        self.assertIn(".now-field-grid { grid-template-columns: minmax(0, 1fr); }", mid_block)
        # R8b D2: Rooms stacks at <=1180 instead of squeezing the stage.
        self.assertIn("#view-rooms { flex-direction: column; }", CSS)
        self.assertIn("#view-rooms .workspace { flex: 0 0 auto; width: 100%; height: auto; min-height: 0; max-height: 42%;", CSS)
        self.assertIn(".bench-grid { grid-template-columns: 1fr; }", CSS)
        self.assertIn(".plan-zones { grid-template-columns: minmax(0, 1fr); }", CSS)
        popover = CSS[CSS.index(".track-popover {"):CSS.index(".tp-head {")]
        self.assertIn("background: #17181b;", popover)
        self.assertIn("max-width: calc(100vw - 16px);", popover)
        self.assertNotIn("background: var(--panel);", popover)

    def test_canvases_are_labelled_or_hidden(self):
        self.assertIn('id="eqCanvas" role="img"', HTML)
        self.assertIn('id="perfCanvas" role="img"', HTML)
        self.assertIn('id="dynCanvas" aria-hidden="true"', HTML)

    def test_eq_knobs_expose_their_range(self):
        self.assertIn('aria-label="Band frequency" aria-valuemin="20" aria-valuemax="20000"', HTML)
        self.assertIn('aria-label="Band gain" aria-valuemin="-18" aria-valuemax="18"', HTML)
        self.assertIn('aria-label="Band Q" aria-valuemin="0.1" aria-valuemax="18"', HTML)
        self.assertIn('setAttr(knob, "aria-valuetext"', JS)


class ResponsiveTests(unittest.TestCase):
    def test_desktop_fits_a_1080p_viewport_without_page_scroll(self):
        app = CSS[CSS.index(".app {"):CSS.index("}", CSS.index(".app {"))]
        self.assertIn("height: 100vh", app)
        self.assertIn("height: 100dvh", app)
        self.assertIn("min-height: 0", app)
        self.assertNotIn("max-width: 1920px", app)
        body = CSS[CSS.index("\nbody {"):CSS.index("}", CSS.index("\nbody {"))]
        self.assertIn("overflow: hidden", body)
        self.assertIn("@media (min-width: 1181px) and (max-height: 1000px)", CSS)

    def test_short_desktop_compacts_the_shell_rows(self):
        # T1: the spine shell has no topbar/status rows to give up; short
        # desktops only tighten the Now hero and the spine padding.
        self.assertIn("@media (min-width: 1181px) and (max-height: 1000px)", CSS)
        self.assertIn("@media (min-width: 1181px) and (max-height: 820px)", CSS)
        self.assertIn(".spine { padding-top: 12px; padding-bottom: 12px; }", CSS)
        self.assertIn("grid-template-columns: 232px minmax(0, 1fr)", CSS)

    def test_waterfall_terraces_fit_every_viewport_width(self):
        # S4 studio layout: terraces stack full-width in the centre
        # scroller at every width — no minimum-width bottom row to fit.
        self.assertIn(".devices-center .device {\n  flex: none;", CSS)
        self.assertNotIn(".devices-bottom", CSS)
        self.assertNotIn("min-width: 1050px", CSS)

    def test_mid_width_tabs_scroll_and_views_scroll_internally(self):
        block = CSS[CSS.index("@media (max-width: 1180px)"):CSS.index("@media (max-width: 720px)")]
        self.assertIn(".spine-index { flex: 1 1 auto; min-width: 0; overflow-x: auto; scrollbar-width: none; }", block)
        self.assertIn(".transport-bands { display: none; }", block)
        self.assertIn(".view { overflow-y: auto; }", block)
        self.assertIn("body { overflow: hidden; }", block)
        self.assertNotIn("position: fixed", block)
        self.assertNotIn(".browser.open", block)

    def test_reduced_motion_is_respected(self):
        block = CSS[CSS.index("@media (prefers-reduced-motion: reduce)"):]
        self.assertIn("animation-duration: 0.001ms !important", block)
        self.assertIn("transition-duration: 0.001ms !important", block)

    def test_synthesis_responsive_stacks_are_pinned(self):
        # S6 matrix (measured clean at 1920/1600/1440/1180/900/390): each
        # new view collapses inside its own scroller, never the page.
        for rule in (
            ".now-field-grid { grid-template-columns: minmax(0, 1fr); }",
            ".bench-grid { grid-template-columns: 1fr; }",
            ".plan-zones { grid-template-columns: minmax(0, 1fr); }",
            ".gb-grid { grid-template-columns: minmax(0, 1fr); }",
            ".spec { height: 110px; }",
            ".mixer-shelf.collapsed .mixer-shelf-strips { display: none; }",
            ".studio-index {",
        ):
            with self.subTest(rule=rule):
                self.assertIn(rule, CSS)

    def test_mobile_reflows_the_rack_and_mixer(self):
        block = CSS[CSS.index("@media (max-width: 720px)"):]
        self.assertIn(".devices { display: flex;", block)
        self.assertIn(".devices-center .device { flex: none; height: auto; margin: 0; }", block)
        self.assertIn('.eq-device .eq-main { grid-template-columns: minmax(0, 1fr); grid-template-areas: "graph" "knobs" "global"; height: auto; }', block)
        self.assertIn(".gb-grid { grid-template-columns: minmax(0, 1fr); }", block)
        self.assertIn(".bulb-row { flex-wrap: wrap; }", block)
        self.assertIn(".bulb-row .mixer-range { order: 5; flex-basis: 100%; }", block)
        # T6 matrix fix: the <=720 Mixer scroller keeps the full orb
        # reserve (its old padding shorthand dropped it, stranding RESET
        # under the orb at 390px), and the master range stacks full-width.
        self.assertIn(".mixer-scroll { padding: var(--space-2) calc(var(--space-2) + var(--orb-reserve)) var(--orb-reserve) var(--space-2); }", block)
        self.assertIn(".mixer-master-body { flex-wrap: wrap; }", block)
        self.assertIn(":root { --orb: 96px; --orb-reserve: 134px; }", CSS)
        self.assertNotIn(".inspector { display: block; }", block)


class ActivityTests(unittest.TestCase):
    def test_activity_stays_a_single_canvas(self):
        self.assertIn('id="perfCanvas"', HTML)
        for series in ('["mpv", "#e08c82"]', '["wiz", "#9fcf9f"]', '["ram", "#fcbe11"]', '["udp", "#b9a0d8"]'):
            with self.subTest(series=series):
                self.assertIn(series, JS)
        self.assertIn("function drawPerf", JS)
        self.assertIn("function pushPerf", JS)
        for key in ("cpu_mpv", "ram_mpv", "cpu_wiz", "ram_wiz", "udp_kbps", "cores"):
            with self.subTest(key=key):
                self.assertIn(key, WEBUI)
        self.assertIn('get_property_native("pid")', LUA)

    def test_live_band_levels_feed_the_mapper_and_the_analyser(self):
        # One meter feeds both the mapper and the read-only input analyser.
        mapper = JS[JS.index("function updateMapper"):JS.index("function updateMeters")]
        self.assertIn("state.meter.bands", mapper)
        self.assertIn("data-map-band", mapper)
        self.assertIn("function renderSpec", JS)
        self.assertIn("function updateSpec", JS)
        spec = JS[JS.index("function updateSpec"):JS.index("function renderLog")]
        self.assertIn("state.meter.bands", spec)
        self.assertIn('id="specBars"', HTML)


class FlowTests(unittest.TestCase):
    def test_keyboard_shortcuts_are_documented(self):
        self.assertIn("SPACE start/stop · 1–9 select bulb · ESC close popovers", HTML)
        self.assertIn("Space", JS)
        self.assertIn("Escape", JS)

    def test_crazy_is_still_a_hidden_burst(self):
        self.assertNotIn("crazyBtn", HTML)
        self.assertNotIn("Crazy 20", HTML)
        self.assertIn("statusDot", HTML)
        self.assertIn("CRAZY_WINDOW = 3000", JS)
        self.assertIn("CRAZY_SECONDS = 5.0", WEBUI)

    def test_lights_can_be_forgotten(self):
        self.assertIn("/api/light/delete", JS)
        self.assertIn("Forget", HTML)
        self.assertIn("def delete_light", WEBUI)

    def test_panel_stays_local_only(self):
        self.assertIn("127.0.0.1", WEBUI)
        self.assertIn("default-src 'none'", WEBUI)


class DesignSkillsTests(unittest.TestCase):
    def test_project_skills_are_versioned(self):
        panel = ROOT / ".opencode" / "skills" / "ableton-panel" / "SKILL.md"
        review = ROOT / ".opencode" / "skills" / "panel-review" / "SKILL.md"
        for path in (panel, review):
            with self.subTest(path=path.name):
                self.assertTrue(path.is_file())
        text = panel.read_text(encoding="utf-8")
        self.assertIn("docs/design.md", text)
        self.assertIn("00 Source", text)
        self.assertIn("05 Color Shaper", text)
        self.assertIn("horizontal", text.lower())
        self.assertIn("accessibility", review.read_text(encoding="utf-8").lower())

    def test_ableton_reference_is_kept_with_the_repo(self):
        ref = ROOT / "docs" / "design" / "ableton-reference.md"
        self.assertTrue(ref.is_file())
        text = ref.read_text(encoding="utf-8")
        self.assertIn("Detail View", text)
        self.assertIn("Device View", text)


if __name__ == "__main__":
    unittest.main()
