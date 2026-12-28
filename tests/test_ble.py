"""Bluetooth pickup protocol (base/bleproto.py). No Bluetooth needed: a small phone stand-in talks to the protocol,
and the last tests run it against a real wnbase local API, the way wnble.py does on a Base."""

import hashlib
import hmac
import json
import os
import secrets
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "base"))
sys.path.insert(0, str(ROOT / "tests"))
import bleproto  # noqa: E402
import test_wnbase  # noqa: E402

CODE = "ABCD2345"
LAN_TOKEN_VECTOR = "c29d477774b02b87"


class FakeBackend:
    def __init__(self):
        self.acked = []
        self.batches = [{"cursor": {"d": 2}, "events": [{"eventId": "birdnet-go:s:d1"}, {"eventId": "birdnet-go:s:d2"}]},
                        {"cursor": None, "events": []}]

    def info(self):
        return {"hardwareId": "10000000abcd1234", "name": "Hill top"}

    def status(self):
        return {"queue": {"pending": 2}}

    def detections(self, limit, phone=None):
        return self.batches[min(len(self.acked), len(self.batches) - 1)]

    def device_key(self):
        return {"deviceId": "dev-1", "apiKey": "wn_k"}

    def ack(self, cursor, phone=None):
        if cursor != self.batches[len(self.acked)]["cursor"]:
            raise bleproto.BackendError(409, "cursor does not match the last /api/detections response")
        self.acked.append(cursor)
        return {"ok": True, "advanced": True}


class Phone:
    """What BirdEcho does (src/lib/bleFrame.ts), in Python."""

    def __init__(self, proto, device="/org/bluez/hci0/dev_AA", code=CODE, mtu=23, v=2):
        self.proto, self.device, self.code, self.mtu, self.v = proto, device, code, mtu, v
        self.cid = secrets.token_hex(4)
        self.keys = None

    def send(self, req: dict, drop: set | None = None) -> list[bytes]:
        frames = self.proto.handle_write(self.device, json.dumps(req).encode(), self.mtu)
        return [f for i, f in enumerate(frames) if not drop or i not in drop]

    def read(self, frames: list[bytes]) -> dict:
        flags, msgno, payload = bleproto.join(frames)
        if flags & bleproto.FLAG_ENCRYPTED:
            plain = bleproto.open_sealed(self.keys, msgno, payload)
            assert plain is not None, "tag does not match"
            return bleproto.decode_json(plain)
        return bleproto.decode_json(payload)

    def ask(self, req: dict) -> dict:
        return self.read(self.send(req))

    def sign_in(self) -> dict:
        hello = self.ask({"op": "hello", "cid": self.cid})
        if "error" in hello:
            return hello
        mine = secrets.token_bytes(16)
        if self.v == 2:
            assert hello["v"] >= 2 and hello["kdf"] == bleproto.KDF
            key = bleproto.setup_key(self.code, hello["salt"])
            keys = bleproto.session_keys_v2(key, bytes.fromhex(hello["nonce"]), mine)
            frames = self.send({"op": "auth", "v": 2, "nonce": mine.hex(), "mac": keys["phone"].hex()})
        else:   # BirdEcho before 0.5: no "v"
            keys = bleproto.session_keys(self.code, bytes.fromhex(hello["nonce"]), mine)
            frames = self.send({"op": "auth", "nonce": mine.hex(), "mac": keys["phone"].hex()})
        flags, _, _ = bleproto.join(frames)
        if flags & bleproto.FLAG_ENCRYPTED:
            self.keys = keys
        res = self.read(frames)
        if res.get("ok"):
            assert hmac.compare_digest(bytes.fromhex(res["mac"]), keys["base"]), "the Base proved the code too"
        return res


def make(backend=None, **kw):
    return bleproto.Protocol(backend or FakeBackend(), lambda: CODE, "1234", **kw)


class Framing(unittest.TestCase):
    def test_split_and_join_round_trip_at_any_mtu(self):
        payload = os.urandom(5000)
        for mtu in (23, 27, 185, 247, 517):
            frames = bleproto.split(1, 7, payload, mtu)
            self.assertTrue(all(len(f) <= mtu - 3 for f in frames))
            self.assertEqual(bleproto.join(list(reversed(frames))), (1, 7, payload))   # order does not matter

    def test_missing_frame_is_detected(self):
        frames = bleproto.split(0, 1, os.urandom(300), 23)
        with self.assertRaises(ValueError):
            bleproto.join(frames[:-1])

    def test_seal_detects_damage_and_wrong_keys(self):
        keys = bleproto.session_keys(CODE, b"a" * 16, b"b" * 16)
        sealed = bleproto.seal(keys, 3, b"hello detections")
        self.assertEqual(bleproto.open_sealed(keys, 3, sealed), b"hello detections")
        self.assertIsNone(bleproto.open_sealed(keys, 4, sealed))                       # other message number
        self.assertIsNone(bleproto.open_sealed(keys, 3, bytes([sealed[0] ^ 1]) + sealed[1:]))
        other = bleproto.session_keys(CODE, b"c" * 16, b"b" * 16)
        self.assertIsNone(bleproto.open_sealed(other, 3, sealed))

    def test_code_is_compared_like_the_wifi_api(self):
        a = bleproto.session_keys(" abcd2345 ", b"n" * 16, b"m" * 16)
        self.assertEqual(a, bleproto.session_keys(CODE, b"n" * 16, b"m" * 16))

    def test_name(self):
        self.assertEqual(bleproto.ble_name("10000000abcd12ef"), "WLNW-12EF")

    def test_setup_key_ignores_case_spaces_and_dashes(self):
        a = bleproto.setup_key("abcd-efgh-jk23", "wlnw-base-1:x")
        self.assertEqual(a, bleproto.setup_key("ABCDEFGHJK23", "wlnw-base-1:x"))
        self.assertNotEqual(a, bleproto.setup_key("ABCDEFGHJK23", "wlnw-base-1:y"))   # salted per Base
        # Fixed vector, so BirdEcho (tests/ble.test.ts) can check it works out the same key and token.
        k = bleproto.setup_key("ABCD2345", "wlnw-base-1:10000000abcd1234")
        self.assertEqual(bleproto.lan_token(k)[:16], LAN_TOKEN_VECTOR)


class Protocol(unittest.TestCase):
    def test_sign_in_then_pickup(self):
        backend = FakeBackend()
        phone = Phone(make(backend), mtu=185)
        self.assertTrue(phone.sign_in()["ok"])
        self.assertEqual(phone.ask({"op": "info"})["name"], "Hill top")
        batch = phone.ask({"op": "fetch", "limit": 50})
        self.assertEqual(len(batch["events"]), 2)
        self.assertEqual(phone.ask({"op": "ack", "cursor": batch["cursor"]})["advanced"], True)
        self.assertEqual(phone.ask({"op": "fetch"})["cursor"], None)
        self.assertEqual(backend.acked, [{"d": 2}])

    def test_signed_in_phone_gets_the_device_key(self):
        phone = Phone(make(FakeBackend()))
        self.assertIn("error", phone.ask({"op": "key"}))
        self.assertTrue(phone.sign_in()["ok"])
        self.assertEqual(phone.ask({"op": "key"}), {"re": "key", "deviceId": "dev-1", "apiKey": "wn_k"})

    def test_wrong_code_is_refused_and_gets_nothing(self):
        backend = FakeBackend()
        proto = make(backend)
        phone = Phone(proto, code="WRONG234")
        self.assertEqual(phone.sign_in()["error"], "wrong setup code")
        for op in ("info", "status", "fetch"):
            self.assertEqual(phone.ask({"op": op})["error"], "not signed in")
        self.assertEqual(phone.ask({"op": "ack", "cursor": {"d": 2}})["error"], "not signed in")
        self.assertEqual(backend.acked, [])

    def test_older_phones_sign_in_the_version_1_way(self):
        self.assertTrue(Phone(make(), v=1).sign_in()["ok"])
        self.assertTrue(Phone(make(), v=2).sign_in()["ok"])
        self.assertIn("update BirdEcho", Phone(make(legacy_auth=False), v=1).sign_in()["error"])
        self.assertTrue(Phone(make(legacy_auth=False), v=2).sign_in()["ok"])

    def test_requests_before_hello_are_refused(self):
        phone = Phone(make())
        self.assertEqual(phone.ask({"op": "info", "cid": phone.cid})["error"], "say hello first")

    def test_wrong_codes_lock_sign_in_for_everyone(self):
        now = [1000.0]
        proto = make(fail_limit=3, fail_window=600, clock=lambda: now[0])
        for i in range(3):
            self.assertEqual(Phone(proto, device=f"/d{i}", code="WRONG234").sign_in()["error"], "wrong setup code")
        locked = Phone(proto, device="/good")
        self.assertIn("too many", locked.sign_in()["error"])           # even with the right code
        now[0] += 601
        self.assertTrue(Phone(proto, device="/good").sign_in()["ok"])

    def test_one_phone_at_a_time(self):
        now = [0.0]
        proto = make(idle_seconds=120, clock=lambda: now[0])
        first = Phone(proto, device="/one")
        self.assertTrue(first.sign_in()["ok"])
        self.assertEqual(Phone(proto, device="/two").sign_in()["error"], "busy")
        proto.disconnect("/one")
        self.assertTrue(Phone(proto, device="/two").sign_in()["ok"])
        now[0] += 121                                                       # an idle session is let go
        self.assertTrue(Phone(proto, device="/three").sign_in()["ok"])

    def test_listening_phone_cannot_read_another_session(self):
        proto = make()
        phone = Phone(proto, mtu=100)
        phone.sign_in()
        frames = phone.send({"op": "fetch"})
        snoop = Phone(proto, device="/snoop")
        snoop.keys = bleproto.session_keys(CODE, b"x" * 16, b"y" * 16)   # even knowing the code, not this session
        with self.assertRaises(AssertionError):
            snoop.read(frames)
        flags, msgno, payload = bleproto.join(frames)
        self.assertNotIn(b"birdnet-go", payload)

    def test_resend_after_lost_frames(self):
        backend = FakeBackend()
        backend.batches[0]["events"] = [{"eventId": f"birdnet-go:s:d{i}", "note": os.urandom(8).hex()} for i in range(60)]
        phone = Phone(make(backend), mtu=23)
        phone.sign_in()
        got = phone.send({"op": "fetch"}, drop={3, 4})                    # two frames never arrived
        _, msgno, _, total = bleproto.HEADER.unpack(got[0][:bleproto.HEADER.size])
        self.assertGreater(total, 5)
        rest = phone.send({"op": "resend", "msg": msgno, "from": 3})
        frames = {bleproto.HEADER.unpack(f[:7])[2]: f for f in got + rest}
        batch = phone.read(list(frames.values()))
        self.assertEqual(len(batch["events"]), 60)
        self.assertEqual(phone.ask({"op": "resend", "msg": 999})["error"], "gone")

    def test_dropped_connection_never_acks(self):
        """A batch whose ack never arrived is served again: only acked batches count as picked up."""
        backend = FakeBackend()
        proto = make(backend)
        phone = Phone(proto)
        phone.sign_in()
        first = phone.ask({"op": "fetch"})
        proto.disconnect(phone.device)                                     # gone before the ack
        again = Phone(proto)
        again.sign_in()
        self.assertEqual(again.ask({"op": "fetch"}), first)
        self.assertEqual(backend.acked, [])

    def test_backend_errors_are_passed_on(self):
        phone = Phone(make())
        phone.sign_in()
        res = phone.ask({"op": "ack", "cursor": {"d": 99}})
        self.assertEqual((res["status"], res["re"]), (409, "ack"))

    def test_garbage_is_ignored(self):
        proto = make()
        self.assertEqual(proto.handle_write("/x", b"\xff\x00", 23), [])
        self.assertEqual(proto.handle_write("/x", b"[1,2]", 23), [])
        self.assertEqual(proto.handle_write("/x", b"x" * 600, 23), [])


class OverTheLocalApi(unittest.TestCase):
    """The way wnble.py runs: Bluetooth requests go to wnbase's own API, so both transports share one cursor."""

    setUp = test_wnbase.Server.setUp
    tearDown = test_wnbase.Server.tearDown
    fake_run = test_wnbase.Server.fake_run
    req = test_wnbase.Server.req

    def phone(self):
        api = bleproto.LocalApi(self.port, self.app.cfg.setup_code_file)
        proto = bleproto.Protocol(api, api.code, "1234")
        p = Phone(proto, code=self.app.setup_code, mtu=247)
        self.assertTrue(p.sign_in()["ok"])
        return p

    def test_bluetooth_ack_then_wifi_continues_after_it(self):
        p = self.phone()
        self.assertEqual(p.ask({"op": "info"})["model"], "wildnetwork-base")
        batch = p.ask({"op": "fetch", "limit": 50})
        self.assertEqual([e["eventId"] for e in batch["events"]], ["birdnet-go:station1:77", "birdnet-go:station1:d4"])
        self.assertEqual(p.ask({"op": "ack", "cursor": batch["cursor"]})["advanced"], True)
        st, res, _ = self.req("GET", "/api/detections", code=self.app.setup_code)   # Wi-Fi pickup sees nothing left
        self.assertEqual((res["cursor"], res["events"]), (None, []))

    def test_same_batch_by_bluetooth_and_wifi_is_one_batch(self):
        """Bluetooth fetch, connection lost before the ack, then Wi-Fi: the same events (same eventIds) come again,
        and acking once over Wi-Fi moves the shared cursor once. Wildlife Network keeps one copy per eventId."""
        p = self.phone()
        by_ble = p.ask({"op": "fetch", "limit": 50})
        st, by_wifi, _ = self.req("GET", "/api/detections?limit=50", code=self.app.setup_code)
        by_ble.pop("re")
        self.assertEqual(by_wifi, by_ble)
        st, ack, _ = self.req("POST", "/api/ack", {"cursor": by_wifi["cursor"]}, code=self.app.setup_code)
        self.assertEqual(ack, {"ok": True, "advanced": True})
        self.assertEqual(p.ask({"op": "fetch"})["events"], [])

    def test_info_reports_bluetooth_name(self):
        st, info, _ = self.req("GET", "/api/info")
        self.assertEqual(info["ble"], {"enabled": True, "name": f"WLNW-{self.app.hw[-4:].upper()}"})


if __name__ == "__main__":
    unittest.main()
