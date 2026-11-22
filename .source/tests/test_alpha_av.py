"""Alpha Cam & Mic passthrough: the panel script's gate, run in Node; the layer and the image updater."""
import json
import shutil
import subprocess
import unittest
from unittest import mock

from tests import support  # noqa: F401  (puts src/ on the path)
from forge import image_updates, layer

HARNESS = r"""
const calls = [];
const store = new Map();
global.localStorage = { getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => store.set(k, String(v)),
                        removeItem: k => store.delete(k) };
global.location = { origin: "http://h", pathname: "/", href: "http://h/" };
const section = { id: "forge-av-section" };
global.document = { getElementById: id => (id === "forge-av-section" && %(panel)s) ? section : null,
                    querySelector: () => null, head: { appendChild() {} } };
Object.defineProperty(globalThis, "navigator", { configurable: true, writable: true, value: { mediaDevices: {
  getUserMedia: async c => { calls.push(JSON.parse(JSON.stringify(c))); return { getVideoTracks: () => [], getAudioTracks: () => [] }; },
  enumerateDevices: async () => [] } } });
const alerts = [];
global.window = { addEventListener() {}, postMessage() {}, alert: m => alerts.push(m) };
global.fetch = async () => ({ ok: true, json: async () => (%(flag)s) });
global.setInterval = () => 0;
%(prefs)s
%(script)s
(async () => {
  const md = navigator.mediaDevices, out = {};
  for (const [k, c] of [["cam", { video: { width: { ideal: 1280 } }, audio: false }], ["mic", { audio: { channelCount: 1 }, video: false }]]) {
    try { await md.getUserMedia(c); out[k] = "ok"; } catch (e) { out[k] = e.name; }
  }
  window.alert("Webcam error: NotAllowedError - camera passthrough is off (Alpha panel)");
  window.alert("Webcam error: NotFoundError - Requested device not found");
  console.log(JSON.stringify({ out, calls, alerts }));
})();
"""
P = "http___h__forge_av_"


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PanelGateTest(unittest.TestCase):
    def run_js(self, flag=True, panel=True, prefs=None):
        pre = "".join("store.set(%s, %s);" % (json.dumps(P + k), json.dumps(v)) for k, v in (prefs or {}).items())
        js = HARNESS % {"flag": json.dumps({"on": True} if flag else {}), "panel": "true" if panel else "false",
                        "prefs": pre, "script": layer.AV_PASSTHROUGH}
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_off_by_default_blocks_selkies_capture(self):
        r = self.run_js()
        self.assertEqual(r["out"], {"cam": "NotAllowedError", "mic": "NotAllowedError"})
        self.assertEqual(r["calls"], [])

    def test_only_its_own_refusals_are_kept_from_alerting(self):
        self.assertEqual(self.run_js()["alerts"], ["Webcam error: NotFoundError - Requested device not found"])

    def test_allowed_modes_pass_and_steer_the_device(self):
        r = self.run_js(prefs={"cam": "on", "mic": "auto", "camDev": "cam-2"})
        self.assertEqual(r["out"], {"cam": "ok", "mic": "ok"})
        self.assertEqual(r["calls"][0]["video"], {"width": {"ideal": 1280}, "deviceId": {"exact": "cam-2"}})
        self.assertEqual(r["calls"][1]["audio"], {"channelCount": 1})

    def test_without_the_forge_flag_selkies_runs_as_it_always_did(self):
        r = self.run_js(flag=False)
        self.assertEqual(r["out"], {"cam": "ok", "mic": "ok"})
        r = self.run_js(panel=False)
        self.assertEqual(r["out"], {"cam": "ok", "mic": "ok"})


class LayerTest(unittest.TestCase):
    def test_script_is_shipped_and_injected(self):
        self.assertIn("forge/forge-av.js", layer.files())
        df = layer.dockerfile("base", "io.selkiesforge", "x", "abc")
        self.assertIn("forge-av.js", df)
        self.assertIn("FORGE_ALPHA_AV", layer.SEED)
        self.assertIn('LABEL io.selkiesforge.base="sha256:b"', layer.dockerfile("base", "io.selkiesforge", "x", "abc",
                                                                                 base_id="sha256:b"))


class ImageUpdatesTest(unittest.TestCase):
    def inst(self, name, image, running, eid="app-chromium"):
        return {"name": name, "image": image, "running": running, "entry": {"id": eid}}

    def test_only_idle_or_stopped_desktops_move(self):
        want = "selkies-forge/run-app-chromium:new"
        insts = [self.inst("a", want, True), self.inst("b", "selkies-forge/run-app-chromium:old", False),
                 self.inst("c", "selkies-forge/run-app-chromium:old", True),
                 self.inst("d", "selkies-forge/run-app-chromium:old", True)]
        health = {"c": {"viewers": 1, "idle_s": 0}, "d": {"viewers": 0, "idle_s": 4000}}
        moved = []
        with mock.patch.object(image_updates, "wanted_image", return_value=want), \
                mock.patch("forge.lifecycle.reconfigure", side_effect=lambda n, **kw: moved.append(n)), \
                mock.patch("forge.watchdog.session_health", side_effect=lambda n: health.get(n)), \
                mock.patch.object(image_updates, "_tidy_old_bases"), \
                mock.patch.object(image_updates, "jload", return_value={}), \
                mock.patch.object(image_updates, "jsave"), \
                mock.patch.object(image_updates.events, "record"):
            r = image_updates.apply(instances=insts, idle_s=1800)
        self.assertEqual(moved, ["b", "d"])
        self.assertEqual(r["waiting"], ["c"])

    def test_held_desktops_keep_their_selkies_but_get_new_forge_layers(self):
        old_layer = dict(self.inst("h", "x:old", False), hold_updates=True)            # layer predates the base label
        held = dict(self.inst("k", "x:old", False), hold_updates=True, base_id="sha256:base")
        with mock.patch.object(image_updates, "wanted_image", return_value="x:new"), \
                mock.patch.object(image_updates, "image_present", return_value=True), \
                mock.patch.object(image_updates.layer, "digest", return_value="d1"):
            self.assertEqual(image_updates.behind([old_layer]), [])
            b = image_updates.behind([held])
            self.assertEqual([(x[0]["name"], x[2], x[3]) for x in b],
                             [("k", "selkies-forge/run-app-chromium:d1", "sha256:base")])
            self.assertEqual(image_updates.behind([self.inst("u", "x:old", False)])[0][3], None)
        calls = []
        with mock.patch.object(image_updates, "behind", return_value=b), \
                mock.patch("forge.lifecycle.reconfigure", side_effect=lambda n, **kw: calls.append((n, kw))), \
                mock.patch.object(image_updates, "_tidy_old_bases"), \
                mock.patch.object(image_updates, "jload", return_value={}), \
                mock.patch.object(image_updates, "jsave"), \
                mock.patch.object(image_updates.events, "record"):
            image_updates.apply(instances=[held])
        self.assertEqual(calls, [("k", {"base": "sha256:base"})])

    def test_built_and_kasm_desktops_are_left_alone(self):
        with mock.patch.object(image_updates, "wanted_image", return_value="x:new"):
            self.assertEqual(image_updates.behind([self.inst("k", "x:old", False, eid="nope")]), [])


if __name__ == "__main__":
    unittest.main()


GUARD_HARNESS = r"""
const store = new Map([["http___h__trackpadMode", "true"]]);
global.localStorage = { getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => store.set(k, String(v)),
                        removeItem: k => store.delete(k) };
const listeners = [], styles = [];
global.window = { localStorage: global.localStorage, devicePixelRatio: 1,
                  matchMedia: q => ({ matches: q === "(any-pointer: fine)" ? %(fine)s : false }),
                  addEventListener: (t, f) => listeners.push([t, f]) };
global.screen = { width: 1366, height: 768 };
global.location = { origin: "http://h", pathname: "/" };
global.document = { head: { appendChild: n => styles.push(n.textContent) }, createElement: () => ({}) };
%(guard)s
let stopped = false;
const ev = { data: { type: "touchinput:trackpad" }, stopImmediatePropagation: () => { stopped = true; } };
listeners.filter(l => l[0] === "message").forEach(l => l[1](ev));
console.log(JSON.stringify({ stopped, saved: store.get("http___h__trackpadMode") || null, styles }));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TrackpadGuardTest(unittest.TestCase):
    def run_guard(self, fine):
        js = GUARD_HARNESS % {"fine": "true" if fine else "false", "guard": layer.SCREEN_GUARD}
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])     # the guard logs a line before it

    def test_a_device_with_a_pointer_can_never_turn_it_on(self):
        r = self.run_guard(True)
        self.assertTrue(r["stopped"])
        self.assertIsNone(r["saved"])
        self.assertIn(".trackpad-mode-button { display: none !important; }", r["styles"][0])
        self.assertIn("(any-pointer: fine)", r["styles"][0])

    def test_touch_only_devices_keep_it(self):
        r = self.run_guard(False)
        self.assertFalse(r["stopped"])
        self.assertEqual(r["saved"], "true")
