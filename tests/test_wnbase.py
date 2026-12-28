import configparser
import http.client
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "base"))
import wnbase  # noqa: E402
import bleproto  # noqa: E402

AGENT = os.environ.get("WDX_AGENT_PY", str(ROOT.parent / "wdx-agent" / "wdx_agent.py"))


def make_db(path: str) -> None:
    """BirdNET-Go current datastore, same fixture as wdx-agent's BirdNetGoV2 test, with recent timestamps."""
    now = int(time.time())
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE ai_models (id INTEGER PRIMARY KEY, name TEXT, version TEXT);"
        "CREATE TABLE label_types (id INTEGER PRIMARY KEY, name TEXT);"
        "CREATE TABLE labels (id INTEGER PRIMARY KEY, scientific_name TEXT, model_id INTEGER, label_type_id INTEGER);"
        "CREATE TABLE detections (id INTEGER PRIMARY KEY, model_id INTEGER, label_id INTEGER, detected_at INTEGER, confidence REAL,"
        " latitude REAL, longitude REAL, clip_name TEXT, unlikely NUMERIC DEFAULT 0, legacy_id INTEGER);"
        "INSERT INTO ai_models VALUES (1, 'BirdNET', '2.4');"
        "INSERT INTO label_types VALUES (1, 'species'), (2, 'noise');"
        "INSERT INTO labels VALUES (1, 'Turdus migratorius', 1, 1), (2, 'Engine', 1, 2);"
    )
    con.executemany("INSERT INTO detections VALUES (?,?,?,?,?,?,?,?,?,?)", [
        (1, 1, 1, now - 3600, 0.9, 42.36, -71.06, "clips/2026/10/a.wav", 0, 77),
        (2, 1, 2, now - 3000, 0.95, 42.36, -71.06, None, 0, None),
        (3, 1, 1, now - 2000, 0.9, 42.36, -71.06, None, 1, None),
        (4, 1, 1, now - 1000, 0.92, 42.36, -71.06, None, 0, None),
    ])
    con.commit()
    con.close()


SAMPLE_YAML = (
    "# BirdNET-Go configuration\n"
    "main:\n"
    "    name: BirdNET-Go\n"
    "    latitude: 1.0 # not this one\n"
    "birdnet:\n"
    "    debug: false\n"
    "    # latitude: 99.0 (commented out, must stay)\n"
    "    sensitivity: 1\n"
    "    rangefilter:\n"
    "        latitude: 5.5\n"
    "        threshold: 0.01\n"
    "    latitude: 00.000  # set by the installer\r\n"
    "    longitude: 00.000\n"
    "    locale: en\n"
    "realtime:\n"
    "    weather:\n"
    "        latitude: 7.0\n"
    "        longitude: 8.0\n"
)
EXPECTED_YAML = (SAMPLE_YAML.replace("latitude: 00.000  # set", "latitude: 51.501234  # set")
                 .replace("    longitude: 00.000\n", "    longitude: -0.141234\n"))


class Server(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        db = f"{self.tmp}/data/birdnet.db"
        os.makedirs(f"{self.tmp}/data/clips/2026/10")
        Path(f"{self.tmp}/data/clips/2026/10/a.wav").write_bytes(b"RIFF0000WAVEdata")
        Path(f"{self.tmp}/secret.wav").write_bytes(b"nope")
        make_db(db)
        self.ini = f"{self.tmp}/wdx-agent.ini"
        Path(self.ini).write_text(
            "[agent]\nendpoint = http://localhost:9/api/v1/events\napi_key = wn_secret_key\nsource = birdnet-go\n"
            f"path = {db}\nstation_id = station1\nstate_file = {self.tmp}/state.json\n"
            "latitude = 42.36\nlongitude = -71.06\ncustom_key = keep me\n")
        self.calls = []
        os.makedirs(f"{self.tmp}/config")
        self.yaml = f"{self.tmp}/config/config.yaml"
        Path(self.yaml).write_bytes(SAMPLE_YAML.encode())
        os.chmod(self.yaml, 0o640)
        cfg = wnbase.Config(None, agent_config=self.ini, agent_module=AGENT,
                            setup_code_file=f"{self.tmp}/wnbase/setup-code", state_dir=f"{self.tmp}/state")
        self.app = wnbase.App(cfg, runner=self.fake_run)
        self.srv = wnbase.make_server(self.app, "127.0.0.1", 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def fake_run(self, args, timeout=30):
        self.calls.append(args)
        if args[:2] == ["docker", "restart"]:
            return 0, ""
        return 127, ""  # nmcli, mmcli, docker and systemctl are absent in tests

    def req(self, method, path, body=None, code=None, token=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"content-type": "application/json"}
        if code is not None:
            headers["X-Setup-Code"] = code
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if host is not None:
            headers["Host"] = host
        c.request(method, path, json.dumps(body) if body is not None else None, headers)
        r = c.getresponse()
        data = r.read()
        c.close()
        ctype = r.getheader("content-type", "")
        return r.status, (json.loads(data) if ctype.startswith("application/json") else data), r

    def test_info_without_code(self):
        st, info, r = self.req("GET", "/api/info")
        self.assertEqual(st, 200)
        self.assertEqual(info["model"], "wildnetwork-base")
        self.assertTrue(info["configured"])
        self.assertEqual(info["latitude"], 42.36)
        self.assertIsNone(r.getheader("access-control-allow-origin"))  # no CORS: other web pages cannot read it
        self.assertNotIn("wn_secret_key", json.dumps(info))
        s = self.app.settings()
        self.assertEqual(info["deploymentId"], f"{s.system}:{s.station_id}")  # same id the agent's events carry
        self.assertRegex(info["deploymentId"], r"^[\w.-]+:[\w.-]+$")

    def test_setup_code_file_is_private(self):
        code = Path(self.app.cfg.setup_code_file).read_text().strip()
        self.assertEqual(code, self.app.setup_code)
        self.assertEqual(len(code), 12)
        self.assertEqual(os.stat(self.app.cfg.setup_code_file).st_mode & 0o777, 0o600)

    def test_config_needs_the_code_and_writes_ini(self):
        st, res, _ = self.req("POST", "/api/config", {"name": "Hill"}, code="WRONG123")
        self.assertEqual(st, 403)
        st, res, _ = self.req("POST", "/api/config", {"name": "Hill"})
        self.assertEqual(st, 401)
        body = {"name": "Hill top", "latitude": 51.5, "longitude": -0.12, "roundCoords": 1,
                "apiKey": "wn_new_key", "deviceId": "wnb_1", "apn": "internet"}
        st, res, _ = self.req("POST", "/api/config", body, code=self.app.setup_code.lower())
        self.assertEqual(st, 200, res)
        self.assertTrue(res["ok"] and res["configured"])
        self.assertNotIn("wn_new_key", json.dumps(res))
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(self.ini)
        a = cp["agent"]
        self.assertEqual((a["station_name"], a["latitude"], a["round_coords"], a["api_key"], a["device_id"]),
                         ("Hill top", "51.5", "1", "wn_new_key", "wnb_1"))
        self.assertEqual(a["custom_key"], "keep me")
        self.assertEqual(a["system"], "wildnetwork-base")  # the device key only accepts this system name
        self.assertIn(["systemctl", "restart", "wdx-agent"], self.calls)
        self.assertTrue(any(c[:3] == ["nmcli", "connection", "add"] and "wn-4g" in c for c in self.calls))
        st, info, _ = self.req("GET", "/api/info")
        self.assertEqual((info["name"], info["deviceId"]), ("Hill top", "wnb_1"))
        self.assertNotIn("wn_new_key", json.dumps(info))

    def test_location_goes_into_birdnet_go_config(self):
        st, res, _ = self.req("POST", "/api/config", {"latitude": 51.501234, "longitude": -0.141234, "roundCoords": 2},
                              code=self.app.setup_code)
        self.assertEqual(st, 200, res)
        self.assertNotIn("notes", res)
        self.assertEqual(Path(self.yaml).read_bytes(), EXPECTED_YAML.encode())  # exact, only two lines changed
        self.assertEqual(os.stat(self.yaml).st_mode & 0o777, 0o640)
        self.assertIn(["docker", "restart", "birdnet-go"], self.calls)
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(self.ini)
        self.assertEqual(cp["agent"]["latitude"], "51.501234")  # wdx-agent rounds when sending, not here

    def test_missing_birdnet_go_config_is_a_note(self):
        os.remove(self.yaml)
        st, res, _ = self.req("POST", "/api/config", {"latitude": 10, "longitude": 20}, code=self.app.setup_code)
        self.assertEqual(st, 200, res)
        self.assertIn("BirdNET-Go config not found", res["notes"][0])
        self.assertNotIn(["docker", "restart", "birdnet-go"], self.calls)
        st, res, _ = self.req("POST", "/api/config", {"name": "x"}, code=self.app.setup_code)
        self.assertNotIn("notes", res)

    def test_config_rejects_bad_values(self):
        st, _, _ = self.req("POST", "/api/config", {"latitude": 123}, code=self.app.setup_code)
        self.assertEqual(st, 400)
        st, _, _ = self.req("POST", "/api/config", {"apiKey": "a\nsource = csv"}, code=self.app.setup_code)
        self.assertEqual(st, 400)

    def test_wrong_codes_are_rate_limited(self):
        for _ in range(wnbase.FAIL_LIMIT):
            self.assertEqual(self.req("POST", "/api/ack", {"cursor": 1}, code="BAD")[0], 403)
        self.assertEqual(self.req("POST", "/api/ack", {"cursor": 1}, code=self.app.setup_code)[0], 429)

    def test_pickup_and_ack(self):
        st, res, _ = self.req("GET", "/api/detections?limit=50", code=self.app.setup_code)
        self.assertEqual(st, 200)
        self.assertEqual(res["cursor"], {"d": 4})
        self.assertEqual([e["eventId"] for e in res["events"]], ["birdnet-go:station1:77", "birdnet-go:station1:d4"])
        st, _, _ = self.req("POST", "/api/ack", {"cursor": {"d": 99}}, code=self.app.setup_code)
        self.assertEqual(st, 409)
        st, ack, _ = self.req("POST", "/api/ack", {"cursor": res["cursor"]}, code=self.app.setup_code)
        self.assertEqual((st, ack), (200, {"ok": True, "advanced": True}))
        st, res, _ = self.req("GET", "/api/detections", code=self.app.setup_code)
        self.assertEqual((res["cursor"], res["events"]), (None, []))

    def test_each_phone_gets_every_detection(self):
        code = self.app.setup_code
        ids = ["birdnet-go:station1:77", "birdnet-go:station1:d4"]
        st, a, _ = self.req("GET", "/api/detections?phone=phone-aaaa1111", code=code)
        self.assertEqual((st, [e["eventId"] for e in a["events"]]), (200, ids))
        st, ack, _ = self.req("POST", "/api/ack", {"cursor": a["cursor"], "phone": "phone-aaaa1111"}, code=code)
        self.assertEqual((st, ack["advanced"]), (200, True))
        # The first phone is done, and the shared queue (uploader, older BirdEcho) moved past the batch too ...
        self.assertEqual(self.req("GET", "/api/detections?phone=phone-aaaa1111", code=code)[1]["cursor"], None)
        self.assertEqual(self.req("GET", "/api/detections", code=code)[1]["cursor"], None)
        # ... but a second phone still gets both detections, and acknowledges them without moving anything back.
        st, b, _ = self.req("GET", "/api/detections?phone=phone-bbbb2222", code=code)
        self.assertEqual([e["eventId"] for e in b["events"]], ids)
        st, ack, _ = self.req("POST", "/api/ack", {"cursor": b["cursor"], "phone": "phone-bbbb2222"}, code=code)
        self.assertEqual((st, ack["advanced"]), (200, False))
        self.assertEqual(self.req("GET", "/api/detections?phone=phone-bbbb2222", code=code)[1]["cursor"], None)
        # A cursor served to one phone cannot be acknowledged by another.
        st, c, _ = self.req("GET", "/api/detections?phone=phone-cccc3333", code=code)
        self.assertEqual(self.req("POST", "/api/ack", {"cursor": c["cursor"], "phone": "phone-dddd4444"}, code=code)[0], 409)

    def test_new_phone_starts_a_week_back(self):
        con = sqlite3.connect(f"{self.tmp}/data/birdnet.db")
        con.execute("UPDATE detections SET detected_at = ? WHERE id = 1", (int(time.time()) - 8 * 86400,))
        con.commit()
        con.close()
        st, res, _ = self.req("GET", "/api/detections?phone=phone-eeee5555", code=self.app.setup_code)
        self.assertEqual([e["eventId"] for e in res["events"]], ["birdnet-go:station1:d4"])

    def test_device_key_needs_the_code_or_token(self):
        self.assertEqual(self.req("POST", "/api/device-key", {})[0], 401)
        self.assertEqual(self.req("POST", "/api/device-key", {}, code="WRONGWRONG")[0], 403)
        st, res, _ = self.req("POST", "/api/device-key", {}, code=self.app.setup_code)
        self.assertEqual((st, res), (404, {"error": "this Base is not registered with Wildlife Network yet"}))
        Path(self.ini).write_text(Path(self.ini).read_text() + "device_id = dev-1\n")
        st, res, _ = self.req("POST", "/api/device-key", {}, token=self.app.token())
        self.assertEqual((st, res), (200, {"deviceId": "dev-1", "apiKey": "wn_secret_key"}))

    def test_bad_phone_id(self):
        self.assertEqual(self.req("GET", "/api/detections?phone=x", code=self.app.setup_code)[0], 400)
        self.assertEqual(self.req("POST", "/api/ack", {"cursor": 1, "phone": "../etc"}, code=self.app.setup_code)[0], 400)

    def test_limit_moves_cursor_only_past_returned_events(self):
        st, res, _ = self.req("GET", "/api/detections?limit=1", code=self.app.setup_code)
        self.assertEqual((len(res["events"]), res["cursor"]), (1, {"d": 3}))  # skipped rows 2 and 3 ride along

    def test_pickup_skips_detections_at_or_before_start_after(self):
        # Row 1 was shared from the phone already; rows 2 and 3 are skipped anyway; only row 4 is new.
        cut = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(time.time()) - 1500))
        Path(self.ini).write_text(Path(self.ini).read_text() + f"start_after = {cut}\n")
        st, res, _ = self.req("GET", "/api/detections?limit=50", code=self.app.setup_code)
        self.assertEqual((res["cursor"], [e["eventId"] for e in res["events"]]), ({"d": 4}, ["birdnet-go:station1:d4"]))
        st, res, _ = self.req("GET", "/api/detections?limit=1", code=self.app.setup_code)
        self.assertEqual(len(res["events"]), 1)

    def test_pickup_with_everything_before_start_after_still_moves_the_cursor(self):
        Path(self.ini).write_text(Path(self.ini).read_text() + "start_after = 2999-01-01T00:00:00Z\n")
        st, res, _ = self.req("GET", "/api/detections", code=self.app.setup_code)
        self.assertEqual((res["cursor"], res["events"]), ({"d": 4}, []))
        st, ack, _ = self.req("POST", "/api/ack", {"cursor": res["cursor"]}, code=self.app.setup_code)
        self.assertEqual((st, ack["advanced"]), (200, True))
        st, res, _ = self.req("GET", "/api/detections", code=self.app.setup_code)
        self.assertEqual(res["cursor"], None)

    def test_status(self):
        st, res, _ = self.req("GET", "/api/status")
        self.assertEqual(st, 200)
        self.assertEqual((res["kind"], res["queue"]["pending"]), ("device-status", 2))
        self.assertIn("network", res)

    def test_recent(self):
        st, res, _ = self.req("GET", "/api/recent?hours=24")
        self.assertEqual(st, 200)
        rows = res["detections"]
        self.assertEqual([r["id"] for r in rows], [4, 3, 1])  # newest first, the noise label left out
        self.assertEqual(rows[-1]["clip"], "a.wav")

    def test_clips(self):
        self.assertEqual(self.req("GET", "/clips/a.wav")[0], 401)    # home network: the code or token is needed
        st, data, r = self.req("GET", "/clips/a.wav", token=self.app.token())
        self.assertEqual((st, data, r.getheader("content-type")), (200, b"RIFF0000WAVEdata", "audio/wav"))
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", "/clips/a.wav", headers={"Range": "bytes=4-7", "X-Setup-Code": self.app.setup_code})
        r = c.getresponse()
        self.assertEqual((r.status, r.read()), (206, b"0000"))
        c.close()
        for bad in ("/clips/..%2Fetc%2Fpasswd", "/clips/..%2Fsecret.wav", "/clips/../secret.wav",
                    "/clips/%2E%2E%2F%2E%2E%2Fsecret.wav", "/clips/.hidden.wav"):
            st, _, _ = self.req("GET", bad, code=self.app.setup_code)
            self.assertIn(st, (400, 404), bad)
        self.assertEqual(self.req("GET", "/clips/missing.wav", code=self.app.setup_code)[0], 404)

    def test_dashboard(self):
        st, data, r = self.req("GET", "/")
        self.assertEqual(st, 200)
        self.assertTrue(r.getheader("content-type").startswith("text/html"))
        self.assertIn(b"Wildlife Network Base", data)
        local = data.replace(b"http://10.42.0.1", b"").replace(b"http://www.w3.org/2000/svg", b"")  # SVG namespace, not a URL to load
        self.assertNotIn(b"http://", local)  # nothing loaded from elsewhere
        self.assertNotIn(b"https://", local)
        self.assertNotIn("\u2014".encode(), data)

    def test_dashboard_carries_the_logo(self):
        logo = (ROOT / "assets" / "logo.svg").read_text()
        self.assertEqual(wnbase.LOGO_SVG, logo)
        st, data, _ = self.req("GET", "/")
        html = data.decode()
        self.assertIn("<title>Wildlife Network Base</title>", html)
        self.assertIn(logo, html)
        self.assertIn('rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg', html)
        href = html.split('rel="icon" type="image/svg+xml" href="', 1)[1].split('"', 1)[0]
        self.assertNotIn("#", href)

    def test_unknown_path(self):
        self.assertEqual(self.req("GET", "/api/nope")[0], 404)

    def test_exact_location_needs_the_code_or_token(self):
        Path(self.ini).write_text(Path(self.ini).read_text().replace("latitude = 42.36", "latitude = 42.361234"))
        st, info, _ = self.req("GET", "/api/info")
        self.assertEqual((info["latitude"], info.get("locationRounded")), (42.36, True))
        st, info, _ = self.req("GET", "/api/info", code=self.app.setup_code)
        self.assertEqual(info["latitude"], 42.361234)
        self.assertNotIn("locationRounded", info)
        st, info, _ = self.req("GET", "/api/info", token=self.app.token())
        self.assertEqual(info["latitude"], 42.361234)
        st, info, _ = self.req("GET", "/api/info", token="0" * 64)   # wrong token: rounded, not an error
        self.assertEqual((st, info["latitude"]), (200, 42.36))

    def test_detections_need_the_code_or_token(self):
        self.assertEqual(self.req("GET", "/api/detections")[0], 401)
        self.assertEqual(self.req("GET", "/api/detections", code="WRONGWRONG")[0], 403)
        st, res, _ = self.req("GET", "/api/detections", token=self.app.token())
        self.assertEqual((st, res["cursor"]), (200, {"d": 4}))

    def test_token_is_worked_out_from_the_code(self):
        info = self.req("GET", "/api/info")[1]
        a = info["auth"]
        self.assertEqual((a["token"], a["kdf"]["alg"], a["salt"]), (1, "scrypt", "wlnw-base-1:" + self.app.hw.lower()))
        key = bleproto.setup_key(display_code_lower(self.app.setup_code), a["salt"])
        self.assertEqual(bleproto.lan_token(key), self.app.token())
        st, res, _ = self.req("POST", "/api/config", {"name": "By token"}, token=self.app.token())
        self.assertEqual(st, 200, res)
        self.assertEqual(self.req("POST", "/api/config", {"name": "x"}, token="ab" * 32)[0], 403)

    def test_no_cors_and_no_foreign_host_names(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("OPTIONS", "/api/config", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
        r = c.getresponse()
        r.read()
        c.close()
        self.assertEqual(r.status, 405)
        self.assertIsNone(r.getheader("access-control-allow-origin"))
        for ok in ("10.42.0.1", "192.168.1.20:80", "wildnetwork-base-ab12.local", "wildnetwork-base-ab12", "[fe80::1]:80",
                   "localhost", "base.home.arpa"):
            self.assertEqual(self.req("GET", "/api/status", host=ok)[0], 200, ok)
        for bad in ("evil.example", "rebind.attacker.com:80"):   # a public name pointed at the Base (DNS rebinding)
            self.assertEqual(self.req("GET", "/api/status", host=bad)[0], 421, bad)

    def test_wrong_tokens_from_everywhere_are_limited_too(self):
        now = time.monotonic()
        self.app.fails_all.extend([now] * wnbase.FAIL_LIMIT_ALL)
        self.assertEqual(self.req("POST", "/api/config", {"name": "x"}, code=self.app.setup_code)[0], 429)


def display_code_lower(code):
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4)).lower()   # typed with dashes, lower case


class SetupCode(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = f"{self.tmp}/setup-code"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_new_codes_are_12_characters_shown_in_groups(self):
        code, made = wnbase.ensure_setup_code(self.path)
        self.assertTrue(made)
        self.assertEqual(len(code), 12)
        self.assertRegex(wnbase.display_code(code), r"^[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}$")
        self.assertEqual(wnbase.hotspot_password(code), "wn-" + wnbase.display_code(code))

    def test_older_8_character_codes_are_kept(self):
        Path(self.path).write_text("ABCD2345\n")
        self.assertEqual(wnbase.ensure_setup_code(self.path), ("ABCD2345", False))
        self.assertEqual(wnbase.hotspot_password("ABCD2345"), "wn-ABCD2345")   # the label of an older Base stays right
        code, made = wnbase.ensure_setup_code(self.path, renew=True)
        self.assertTrue(made and len(code) == 12 and code != "ABCD2345")


class Registration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        make_db(f"{self.tmp}/birdnet.db")
        self.ini = f"{self.tmp}/wdx-agent.ini"
        self.write_ini("api_key =\nstation_name = Hill top\nlatitude = 51.5\nlongitude = -0.12\n")
        self.posts, self.calls, self.reply = [], [], (201, {
            "deviceId": "wnb_abc", "apiKey": "wn_SECRET_KEY_123", "source": "wildnetwork-base",
            "eventsEndpoint": "https://example.org/api/v1/events", "statusEndpoint": "https://example.org/api/v1/devices/status"})
        cfg = wnbase.Config(None, agent_config=self.ini, agent_module=AGENT, setup_code_file=f"{self.tmp}/setup-code")
        self.app = wnbase.App(cfg, runner=self.fake_run, http_post=self.fake_post)

    def write_ini(self, extra):
        Path(self.ini).write_text(
            "[agent]\nendpoint = https://example.org/api/v1/events\nsource = birdnet-go\n"
            f"path = {self.tmp}/birdnet.db\nstation_id = station1\nstate_file = {self.tmp}/state.json\n{extra}")

    def fake_run(self, args, timeout=30):
        self.calls.append(args)
        return 0, ""

    def fake_post(self, url, body, timeout=30):
        self.posts.append((url, body))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def agent_ini(self):
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(self.ini)
        return cp["agent"]

    def run_logged(self, fn):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            res = fn()
        return res, out.getvalue()

    def test_registers_once_and_writes_the_ini(self):
        wait, logs = self.run_logged(self.app.register_once)
        self.assertEqual(self.posts, [("https://example.org/api/v1/devices",
                                       {"name": "Hill top", "model": "wildnetwork-base", "hardwareId": self.app.hw})])
        a = self.agent_ini()
        self.assertEqual((a["api_key"], a["device_id"], a["system"]), ("wn_SECRET_KEY_123", "wnb_abc", "wildnetwork-base"))
        self.assertEqual((a["station_name"], a["latitude"]), ("Hill top", "51.5"))  # other keys kept
        self.assertIn(["systemctl", "restart", "wdx-agent"], self.calls)
        info = self.app.info()
        self.assertEqual((info["registration"], info["deviceId"]), ("registered", "wnb_abc"))
        self.assertNotIn("wn_SECRET_KEY_123", logs + json.dumps(info))
        self.assertEqual(wait, wnbase.REGISTER_EVERY)
        self.run_logged(self.app.register_once)
        self.assertEqual(len(self.posts), 1)  # a key now exists: never again

    def test_existing_key_from_the_field_app_is_kept(self):
        self.write_ini("api_key = wn_from_app\nstation_name = Hill top\nlatitude = 51.5\nlongitude = -0.12\n")
        self.run_logged(self.app.register_once)
        self.assertEqual((self.posts, self.agent_ini()["api_key"]), ([], "wn_from_app"))
        self.assertEqual(self.app.info()["registration"], "registered")

    def test_waits_for_name_and_location(self):
        self.write_ini("api_key =\nstation_name = Hill top\n")
        self.run_logged(self.app.register_once)
        self.write_ini("api_key =\nstation_name =\nlatitude = 51.5\nlongitude = -0.12\n")
        self.run_logged(self.app.register_once)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.app.info()["registration"], "waiting-for-setup")

    def test_network_errors_back_off_to_an_hour(self):
        self.reply = urllib.error.URLError("no route")
        waits = [self.run_logged(self.app.register_once)[0] for _ in range(6)]
        self.assertEqual(waits, [300, 600, 1200, 2400, 3600, 3600])
        self.assertEqual(self.app.info()["registration"], "waiting-for-internet")
        self.assertEqual(self.agent_ini()["api_key"], "")
        self.reply = TimeoutError()
        self.run_logged(self.app.register_once)
        self.assertEqual(self.app.info()["registration"], "waiting-for-internet")

    def test_rate_limit_waits_an_hour(self):
        self.reply = (429, {"error": "too many registrations from this address today"})
        wait, logs = self.run_logged(self.app.register_once)
        self.assertEqual(wait, 3600)
        self.assertTrue(self.app.info()["registration"].startswith("error: "))
        self.assertIn("5 new devices", logs)
        self.assertEqual(self.agent_ini()["api_key"], "")

    def test_refusal_is_reported_without_writing(self):
        self.reply = (400, {"error": "name must be at least 3 characters"})
        self.run_logged(self.app.register_once)
        self.assertEqual(self.app.info()["registration"], "error: name must be at least 3 characters")
        self.assertNotIn("device_id", self.agent_ini())


if __name__ == "__main__":
    unittest.main()


class TestStation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        make_db(f"{self.tmp}/birdnet.db")
        self.ini = f"{self.tmp}/wdx-agent.ini"
        Path(self.ini).write_text(
            "[agent]\nendpoint = https://example.org/api/v1/events\nsource = birdnet-go\napi_key = wn_KEY\n"
            f"device_id = wnb_1\npath = {self.tmp}/birdnet.db\nstation_id = s1\nstate_file = {self.tmp}/state.json\n"
            "station_name = Hill top\nlatitude = 51.5\nlongitude = -0.12\n")
        self.posts, self.reply = [], (200, {"ok": True})
        cfg = wnbase.Config(None, agent_config=self.ini, agent_module=AGENT, setup_code_file=f"{self.tmp}/code",
                            state_dir=f"{self.tmp}/state")
        self.app = wnbase.App(cfg, runner=lambda a, t=30: (127, ""), http_post=self.fake_post)

    def fake_post(self, url, body, timeout=30, token=None):
        self.posts.append((url, body, token))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def ini_value(self, key):
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(self.ini)
        return cp["agent"].get(key)

    def test_off_by_default(self):
        self.assertIs(self.app.info()["test"], False)
        self.assertIn("Test station, not on the public map", wnbase.DASHBOARD)

    def test_switch_on_then_off_with_retry(self):
        self.app.configure({"test": True})
        self.assertEqual(self.ini_value("test"), "yes")
        self.assertIs(self.app.info()["test"], True)
        self.reply = OSError("offline")
        self.assertFalse(self.app.sync_settings())          # offline: kept for later
        self.assertTrue(os.path.exists(self.app.pending_settings_path()))
        self.app.configure({"test": False})                  # changed again while offline: newest value wins
        self.assertEqual(self.ini_value("test"), "no")
        self.reply = (200, {"ok": True})
        self.assertTrue(self.app.sync_settings())
        self.assertEqual(self.posts[-1], ("https://example.org/api/v1/devices/wnb_1/settings", {"test": False}, "wn_KEY"))
        self.assertFalse(os.path.exists(self.app.pending_settings_path()))
        n = len(self.posts)
        self.assertTrue(self.app.sync_settings())            # nothing waiting: no request
        self.assertEqual(len(self.posts), n)

    def test_refused_is_kept(self):
        self.app.configure({"test": True})
        self.reply = (503, {"error": "busy"})
        self.assertFalse(self.app.sync_settings())
        self.assertTrue(os.path.exists(self.app.pending_settings_path()))

    def test_waits_for_registration(self):
        Path(self.ini).write_text(Path(self.ini).read_text().replace("api_key = wn_KEY", "api_key ="))
        self.app.queue_settings({"test": False})
        self.assertFalse(self.app.sync_settings())
        self.assertEqual(self.posts, [])

    def test_bad_value(self):
        with self.assertRaises(wnbase.ApiError):
            self.app.configure({"test": "yes"})

    def test_agent_sends_the_flag(self):
        self.app.configure({"test": True})
        s = self.app.settings()
        if not hasattr(s, "test"):
            self.skipTest("wdx-agent older than 0.4.4")
        ev = next(e for _, e in self.app.agent.pending_batch(s) if e)
        self.assertIs(ev["test"], True)


    def test_pause_alerts_queued_and_retried(self):
        self.assertEqual(self.app.info()["alerts"], {"paused": False, "pausedUntil": None, "forever": False, "sent": True})
        self.reply = OSError("offline")
        self.app.configure({"alertsPausedUntil": "2099-01-01T00:00:00Z"})
        self.assertFalse(self.app.sync_settings())
        a = self.app.info()["alerts"]
        self.assertEqual((a["paused"], a["pausedUntil"], a["forever"], a["sent"]), (True, "2099-01-01T00:00:00Z", True, False))
        self.reply = (200, {"ok": True})
        self.assertTrue(self.app.sync_settings())
        self.assertEqual(self.posts[-1], ("https://example.org/api/v1/devices/wnb_1/settings",
                                          {"alertsPausedUntil": "2099-01-01T00:00:00Z"}, "wn_KEY"))
        self.assertIs(self.app.info()["alerts"]["sent"], True)
        self.app.configure({"alertsPausedUntil": None})        # turn alerts back on
        self.assertTrue(self.app.sync_settings())
        self.assertEqual(self.posts[-1][1], {"alertsPausedUntil": None})
        self.assertEqual(self.app.info()["alerts"]["paused"], False)

    def test_pause_normalised_to_utc(self):
        future = time.strftime("%Y", time.gmtime(time.time() + 400 * 86400))
        self.reply = OSError("offline")
        self.app.configure({"alertsPausedUntil": f"{future}-06-01T05:30:00.123+05:30"})
        pending = json.loads(Path(self.app.pending_settings_path()).read_text())
        self.assertEqual(pending, {"alertsPausedUntil": f"{future}-06-01T00:00:00Z"})
        self.assertIs(self.app.info()["alerts"]["forever"], False)

    def test_pause_sent_together_with_test_and_newest_wins(self):
        self.reply = OSError("offline")
        self.app.configure({"test": True, "alertsPausedUntil": "2099-01-01T00:00:00Z"})
        self.app.configure({"alertsPausedUntil": None})
        self.reply = (200, {"ok": True})
        self.assertTrue(self.app.sync_settings())
        self.assertEqual(self.posts[-1][1], {"test": True, "alertsPausedUntil": None})

    def test_pause_bad_values(self):
        for v in ("tomorrow", "2020-01-01T00:00:00Z", "2099-01-01T00:00:00", 5, True):
            with self.assertRaises(wnbase.ApiError, msg=v):
                self.app.configure({"alertsPausedUntil": v})
        self.assertFalse(os.path.exists(self.app.pending_settings_path()))
        for text in ("Pause the emails about it", "Pause for 1 day", "Pause for 1 week", "Pause for 1 month",
                     "Pause until I turn them back on", "Turn alerts back on", "2099-01-01T00:00:00Z"):
            self.assertIn(text, wnbase.DASHBOARD)


class Health(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        make_db(f"{self.tmp}/birdnet.db")
        self.ini = f"{self.tmp}/wdx-agent.ini"
        Path(self.ini).write_text(
            "[agent]\nendpoint = https://example.org/api/v1/events\nsource = birdnet-go\napi_key = wn_KEY\n"
            f"device_id = wnb_1\npath = {self.tmp}/birdnet.db\nstation_id = s1\nstate_file = {self.tmp}/state.json\n"
            "latitude = 51.5\nlongitude = -0.12\n")
        self.posts, self.reply = [], (200, {})
        cfg = wnbase.Config(None, agent_config=self.ini, agent_module=AGENT, setup_code_file=f"{self.tmp}/code",
                            state_dir=f"{self.tmp}/state")
        self.app = wnbase.App(cfg, runner=self.fake_run, http_post=self.fake_post)

    def fake_run(self, args, timeout=30):
        if args[:3] == ["nmcli", "-t", "-f"] and "--active" in args:
            return 0, "wn-uplink:802-11-wireless:wlan0\n"
        if args[:5] == ["nmcli", "-t", "-f", "ACTIVE,SIGNAL", "device"]:
            return 0, "no:40\nyes:67\n"
        if args[:1] == ["arecord"]:
            return 0, "card 1: Device [USB Lavalier Microphone], device 0: USB Audio [USB Audio]\n"
        if args[:2] == ["sh", "-c"]:
            return 0, "capture started\n"
        return 127, ""

    def fake_post(self, url, body, timeout=30, token=None):
        self.posts.append((url, body, token))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def test_report_fields(self):
        rec = self.app.health()
        self.assertEqual(set(rec["software"]), {"wnbase", "wdx-agent", "birdnet-go"})
        self.assertEqual(rec["network"], {"type": "wifi", "signal": 67, "signalUnit": "percent"})
        self.assertIs(rec["microphone"]["active"], True)
        self.assertTrue(rec["microphone"]["lastDetectionAt"].endswith("Z"))
        self.assertIn("pending", rec["queue"])
        self.assertIn("freeMb", rec["storage"])
        text = json.dumps(rec)
        self.assertNotIn("51.5", text)       # no location
        self.assertNotIn("wn_KEY", text)

    def test_queue_while_offline_then_send_all(self):
        self.reply = OSError("offline")
        for i in range(3):
            self.assertFalse(self.app.send_health({"at": f"t{i}"}))
        self.reply = (200, {})
        self.assertTrue(self.app.send_health({"at": "t3"}))
        url, body, token = self.posts[-1]
        self.assertEqual(url, "https://example.org/api/v1/devices/wnb_1/health")
        self.assertEqual(token, "wn_KEY")
        self.assertEqual([r["at"] for r in body], ["t0", "t1", "t2", "t3"])
        self.assertTrue(self.app.send_health({"at": "t4"}))
        self.assertEqual(self.posts[-1][1], {"at": "t4"})   # a single report is one object

    def test_queue_is_capped(self):
        self.reply = OSError("offline")
        for i in range(wnbase.HEALTH_QUEUE_MAX + 5):
            self.app.send_health({"at": str(i)})
        q = json.loads(Path(self.app.health_queue_path()).read_text())
        self.assertEqual(len(q), wnbase.HEALTH_QUEUE_MAX)
        self.assertEqual(q[0]["at"], "5")

    def test_not_registered_keeps_queue(self):
        Path(self.ini).write_text(Path(self.ini).read_text().replace("api_key = wn_KEY", "api_key ="))
        self.assertFalse(self.app.send_health({"at": "x"}))
        self.assertEqual(self.posts, [])


class Mdns(unittest.TestCase):
    def test_service_file(self):
        import xml.etree.ElementTree as ET
        tmp = tempfile.mkdtemp()
        ini = f"{tmp}/wdx-agent.ini"
        Path(ini).write_text(f"[agent]\nendpoint = https://example.org/api/v1/events\nsource = birdnet-go\n"
                             f"path = {tmp}/db\nstation_name = Hill <top> & co\n")
        os.makedirs(f"{tmp}/avahi")
        cfg = wnbase.Config(None, agent_config=ini, agent_module=AGENT, setup_code_file=f"{tmp}/code",
                            avahi_service_file=f"{tmp}/avahi/wlnw-base.service", state_dir=f"{tmp}/state")
        app = wnbase.App(cfg, runner=lambda a, t=30: (127, ""))
        app.write_mdns()
        root = ET.fromstring(Path(cfg.avahi_service_file).read_text())
        svc = root.find("service")
        self.assertEqual(svc.findtext("type"), "_wlnw-base._tcp")
        self.assertEqual(svc.findtext("port"), "80")
        txt = dict(t.text.split("=", 1) for t in svc.findall("txt-record"))
        self.assertEqual(txt["name"], "Hill <top> & co")
        self.assertEqual((txt["model"], txt["version"], txt["path"], txt["test"]),
                         ("wildnetwork-base", wnbase.VERSION, "/api/info", "no"))
        app.configure({"name": "Ridge"})
        txt = dict(t.text.split("=", 1) for t in ET.fromstring(Path(cfg.avahi_service_file).read_text())
                   .find("service").findall("txt-record"))
        self.assertEqual(txt["name"], "Ridge")


class Uplink(unittest.TestCase):
    def test_info_reports_profile_and_ssid(self):
        tmp = tempfile.mkdtemp()
        Path(f"{tmp}/ini").write_text(f"[agent]\nendpoint = https://example.org/api/v1/events\nsource = birdnet-go\npath = {tmp}/db\n")

        def run(args, timeout=30):
            if "--active" in args:
                return 0, "wn-hotspot:802-11-wireless:wlan0\nwn-uplink:802-11-wireless:wlan0\n"
            if args[:3] == ["nmcli", "-g", "802-11-wireless.ssid"]:
                return 0, "Farm office\n"
            return 127, ""
        app = wnbase.App(wnbase.Config(None, agent_config=f"{tmp}/ini", agent_module=AGENT, setup_code_file=f"{tmp}/code",
                                       state_dir=f"{tmp}/state", avahi_service_file=""), runner=run)
        self.assertEqual(app.info()["uplink"], {"type": "wifi", "profile": "wn-uplink", "ssid": "Farm office"})


class AutoUpdate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        make_db(f"{self.tmp}/birdnet.db")
        self.ini = f"{self.tmp}/wdx-agent.ini"
        Path(self.ini).write_text(f"[agent]\nendpoint = https://example.org/api/v1/events\nsource = birdnet-go\n"
                                  f"path = {self.tmp}/birdnet.db\nstate_file = {self.tmp}/state.json\n")
        self.wnini = f"{self.tmp}/wnbase.ini"
        Path(self.wnini).write_text("[base]\ntimezone =\n")
        cfg = wnbase.Config(self.wnini, agent_config=self.ini, agent_module=AGENT, setup_code_file=f"{self.tmp}/code",
                            state_dir=f"{self.tmp}/state", avahi_service_file="")
        self.app = wnbase.App(cfg, runner=lambda a, t=30: (127, ""))

    def test_default_on_and_switch(self):
        up = self.app.info()["update"]
        self.assertIs(up["auto"], True)
        self.assertEqual(up["current"]["wnbase"], wnbase.VERSION)
        self.assertIsNone(up["lastCheck"])
        self.app.configure({"autoUpdate": False})
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(self.wnini)
        self.assertEqual(cp["base"]["auto_update"], "no")
        self.assertEqual(cp["base"]["timezone"], "")            # other keys kept
        self.assertIs(self.app.info()["update"]["auto"], False)
        self.app.configure({"autoUpdate": True})
        self.assertIs(self.app.info()["update"]["auto"], True)
        with self.assertRaises(wnbase.ApiError):
            self.app.configure({"autoUpdate": "yes"})
        self.assertIn("Keep the Base up to date automatically", wnbase.DASHBOARD)

    def test_reports_last_result(self):
        os.makedirs(f"{self.tmp}/state")
        Path(f"{self.tmp}/state/update.json").write_text(json.dumps(
            {"lastCheck": "2026-11-21T02:14:00Z", "lastResult": "up to date", "latest": {"wnbase": "0.3.0"}}))
        up = self.app.info()["update"]
        self.assertEqual((up["lastCheck"], up["lastResult"], up["latest"]), ("2026-11-21T02:14:00Z", "up to date", {"wnbase": "0.3.0"}))
