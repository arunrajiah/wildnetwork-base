"""bleproto: the Bluetooth (BLE) pickup protocol of the Wildlife Network Base, without any Bluetooth code.

wnble.py runs it on the Base's radio (BlueZ over D-Bus); this file only turns phone requests into response frames,
so it can be tested on any computer. BirdEcho has the same protocol in src/lib/bleFrame.ts: change both together.

How it works (version 1):
  - The phone writes small JSON requests to the RX characteristic. The Base answers on the TX characteristic with
    notifications: one response = one message, cut into frames that fit the connection's MTU.
  - Frame = 7 byte header + data. Header: flags (1 byte, bit 0 = encrypted), message number (2 bytes), frame number
    (2 bytes), frame count (2 bytes), all big-endian. A lost frame is asked for again with {"op": "resend"}.
  - Message = zlib-compressed JSON. Before sign-in only short plain messages are sent (hello and errors), carrying
    the phone's random "cid" so a phone ignores answers meant for another phone. Notifications reach every phone
    that listens, which is why everything after sign-in is encrypted.
  - Sign-in proves both sides know the setup code (the one on the label and in wildnetwork-setup.txt) without
    sending it: hello gives the Base's random nonce, the phone sends its own nonce and an HMAC over both, the Base
    answers with its own HMAC. Both then derive the session keys.
  - Version 2 (Base 0.5.0): the HMAC key is not the setup code itself but scrypt(setup code, salt) (setup_key), so a
    recorded sign-in cannot be used to try every possible code quickly. hello carries the salt and the scrypt
    cost; the phone says {"op": "auth", "v": 2, ...}. A phone that leaves out "v" signs in the version 1 way while
    [ble] legacy_auth is on (the default, for older BirdEcho versions).
  - After sign-in each message is encrypted with an HMAC-SHA256 keystream (counter mode) and ends with a 16 byte
    HMAC tag, which is also the checksum of the whole message. Only the Python standard library is used.
  - Pickup is the Wi-Fi pickup: "fetch" is GET /api/detections and "ack" is POST /api/ack on the Base's own local
    API, so both transports share one cursor and the same "picked up" state. Detections only, never audio. A
    "phone" field in fetch and ack is passed on, giving that phone its own place in the queue. "key" is
    POST /api/device-key: the Base's Wildlife Network key, so a second phone can upload what it collects.
"""

import hashlib
import hmac
import json
import secrets
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import quote
import zlib

VERSION = 2
# scrypt over the setup code (setup_key): the same key signs Bluetooth sessions (version 2) and makes the token of
# the Wi-Fi API (lan_token). About 16 MB and a fraction of a second per try on a Raspberry Pi or a phone.
KDF = {"alg": "scrypt", "n": 2 ** 14, "r": 8, "p": 1}
SALT_PREFIX = "wlnw-base-1:"
SERVICE_UUID = "f6490001-d1ad-4be4-b50d-bf225680c607"
RX_UUID = "f6490002-d1ad-4be4-b50d-bf225680c607"     # phone -> Base: requests (write)
TX_UUID = "f6490003-d1ad-4be4-b50d-bf225680c607"     # Base -> phone: responses (notify)
HEADER = struct.Struct(">BHHH")                      # flags, message number, frame number, frame count
FLAG_ENCRYPTED = 1
TAG_LEN = 16
MAX_FRAME_DATA = 500       # bytes of message per frame, also when the MTU is larger
MAX_REQUEST = 512
NAME_PREFIX = "WLNW-"


class BackendError(Exception):
    """A refusal from the Base's local API (status and message are passed on to the phone)."""

    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status, self.msg = status, msg


def ble_name(hw: str) -> str:
    """Advertised name: the same 4 characters as the hotspot name and the label, e.g. WLNW-AB12."""
    return f"{NAME_PREFIX}{hw[-4:].upper()}"


def _mac(key: bytes, *parts: bytes) -> bytes:
    return hmac.new(key, b"".join(parts), hashlib.sha256).digest()


def normalize_code(code: str) -> str:
    """The setup code the way it is compared everywhere: upper case, without spaces or dashes ("abcd-efgh")."""
    return "".join(str(code or "").split()).replace("-", "").upper()


def kdf_salt(hw: str) -> str:
    """scrypt salt of one Base: its hardware id (shown in /api/info), so no table of codes works for every Base."""
    return SALT_PREFIX + str(hw or "").strip().lower()


_key_cache: dict[tuple[str, str], bytes] = {}


def setup_key(code: str, salt: str) -> bytes:
    """scrypt(setup code, salt): slow on purpose, kept in memory once made (the code rarely changes)."""
    ck = (normalize_code(code), salt)
    if ck not in _key_cache:
        _key_cache.clear()
        _key_cache[ck] = hashlib.scrypt(ck[0].encode(), salt=salt.encode(), n=KDF["n"], r=KDF["r"], p=KDF["p"],
                                        maxmem=64 * 1024 * 1024, dklen=32)
    return _key_cache[ck]


def lan_token(key: bytes) -> str:
    """Token for the Wi-Fi API (Authorization: Bearer ...), worked out from the setup key on both sides."""
    return _mac(key, b"wlnw-lan-token-1").hex()


def _keys(k: bytes) -> dict:
    return {"phone": _mac(k, b"phone"), "base": _mac(k, b"base"), "enc": _mac(k, b"enc"), "tag": _mac(k, b"tag")}


def session_keys(code: str, base_nonce: bytes, phone_nonce: bytes) -> dict:
    """Version 1 keys (older BirdEcho): HMAC keyed with the setup code itself."""
    return _keys(_mac(normalize_code(code).encode(), b"wlnw-ble-1", base_nonce, phone_nonce))


def session_keys_v2(key: bytes, base_nonce: bytes, phone_nonce: bytes) -> dict:
    """Version 2 keys: HMAC keyed with setup_key(code, salt)."""
    return _keys(_mac(key, b"wlnw-ble-2", base_nonce, phone_nonce))


def keystream_xor(key: bytes, msgno: int, data: bytes) -> bytes:
    out = bytearray(len(data))
    for block in range(0, len(data), 32):
        ks = _mac(key, struct.pack(">HI", msgno, block // 32))
        for i, b in enumerate(data[block:block + 32]):
            out[block + i] = b ^ ks[i]
    return bytes(out)


def seal(keys: dict, msgno: int, plain: bytes) -> bytes:
    c = keystream_xor(keys["enc"], msgno, plain)
    return c + _mac(keys["tag"], struct.pack(">H", msgno), c)[:TAG_LEN]


def open_sealed(keys: dict, msgno: int, data: bytes) -> bytes | None:
    """The plain message, or None when the tag does not match (damaged, or not for this session)."""
    c, tag = data[:-TAG_LEN], data[-TAG_LEN:]
    if len(data) < TAG_LEN or not hmac.compare_digest(_mac(keys["tag"], struct.pack(">H", msgno), c)[:TAG_LEN], tag):
        return None
    return keystream_xor(keys["enc"], msgno, c)


def frame_size(mtu: int) -> int:
    """Message bytes per frame: a notification carries MTU - 3 bytes, minus our header."""
    return max(1, min(MAX_FRAME_DATA, int(mtu or 23) - 3 - HEADER.size))


def split(flags: int, msgno: int, payload: bytes, mtu: int) -> list[bytes]:
    size = frame_size(mtu)
    parts = [payload[i:i + size] for i in range(0, len(payload), size)] or [b""]
    if len(parts) > 0xFFFF:
        raise ValueError("message too large")
    return [HEADER.pack(flags, msgno, n, len(parts)) + p for n, p in enumerate(parts)]


def join(frames: list[bytes]) -> tuple[int, int, bytes]:
    """(flags, message number, payload) of a complete message; used by the tests and by tools."""
    heads = [HEADER.unpack(f[:HEADER.size]) for f in frames]
    flags, msgno, _, total = heads[0]
    if len(frames) != total or sorted(h[2] for h in heads) != list(range(total)):
        raise ValueError("incomplete message")
    by_seq = sorted(zip(heads, frames), key=lambda x: x[0][2])
    return flags, msgno, b"".join(f[HEADER.size:] for _, f in by_seq)


def encode_json(obj: dict) -> bytes:
    return zlib.compress(json.dumps(obj, separators=(",", ":")).encode(), 6)


def decode_json(data: bytes) -> dict:
    return json.loads(zlib.decompress(data))


class Session:
    def __init__(self, device: str, cid: str):
        self.device, self.cid = device, cid
        self.nonce = secrets.token_bytes(16)
        self.keys: dict | None = None
        self.msgno = 0
        self.last: tuple[int, list[bytes]] | None = None   # last message sent, for "resend"
        self.seen = time.monotonic()


class Protocol:
    """Turns requests into frames. One signed-in phone at a time; other phones get "busy" until it is done.

    backend: info(), status(), detections(limit, phone), ack(cursor, phone), device_key(), each returning a dict or raising BackendError.
    code: returns the current setup code (read when needed, so a new code on the Base applies at once).
    """

    def __init__(self, backend, code, short_id: str, max_batch: int = 200, fail_limit: int = 10,
                 fail_window: int = 600, idle_seconds: int = 120, clock=time.monotonic, salt: str = "",
                 legacy_auth: bool = True):
        self.backend, self.code, self.short_id = backend, code, short_id
        self.salt = salt or kdf_salt(short_id)
        self.legacy_auth = legacy_auth
        self.max_batch, self.fail_limit, self.fail_window, self.idle = max_batch, fail_limit, fail_window, idle_seconds
        self.clock = clock
        self.sessions: dict[str, Session] = {}
        self.fails: list[float] = []

    # --- sessions ---------------------------------------------------------------------------------------------

    def disconnect(self, device: str) -> None:
        self.sessions.pop(device, None)

    def busy_with(self, device: str) -> Session | None:
        """Another phone's signed-in session that is still in use."""
        now = self.clock()
        for d, s in list(self.sessions.items()):
            if now - s.seen > self.idle:
                del self.sessions[d]
            elif d != device and s.keys is not None:
                return s
        return None

    def locked(self) -> bool:
        now = self.clock()
        self.fails = [t for t in self.fails if now - t <= self.fail_window]
        return len(self.fails) >= self.fail_limit

    # --- messages ---------------------------------------------------------------------------------------------

    def _send(self, s: Session, obj: dict, mtu: int, sealed: bool) -> list[bytes]:
        s.msgno = (s.msgno + 1) & 0xFFFF
        plain = encode_json(obj)
        if sealed:
            frames = split(FLAG_ENCRYPTED, s.msgno, seal(s.keys, s.msgno, plain), mtu)
        else:
            frames = split(0, s.msgno, plain, mtu)
        s.last = (s.msgno, frames)
        return frames

    @staticmethod
    def _plain(cid: str, op: str, error: str, mtu: int) -> list[bytes]:
        return split(0, 0, encode_json({"re": op, "cid": cid, "error": error}), mtu)

    def handle_write(self, device: str, data: bytes, mtu: int = 23) -> list[bytes]:
        """Frames to notify in answer to one write; [] when the write is not a request we answer."""
        if len(data) > MAX_REQUEST:
            return []
        try:
            req = json.loads(data.decode())
        except (UnicodeDecodeError, ValueError):
            return []
        if not isinstance(req, dict) or not isinstance(req.get("op"), str):
            return []
        op = req["op"]
        s = self.sessions.get(device)
        if s:
            s.seen = self.clock()

        if op == "hello":
            cid = str(req.get("cid") or "")[:32]
            if self.busy_with(device):
                return self._plain(cid, op, "busy", mtu)
            s = self.sessions[device] = Session(device, cid)
            s.seen = self.clock()
            return self._send(s, {"re": "hello", "cid": cid, "v": VERSION, "id": self.short_id,
                                  "nonce": s.nonce.hex(), "salt": self.salt, "kdf": KDF}, mtu, sealed=False)
        if s is None:
            return self._plain(str(req.get("cid") or "")[:32], op, "say hello first", mtu)

        if op == "auth":
            if self.locked():
                return self._plain(s.cid, op, "too many wrong setup codes; wait 10 minutes", mtu)
            try:
                phone_nonce = bytes.fromhex(str(req.get("nonce", "")))
                mac = bytes.fromhex(str(req.get("mac", "")))
            except ValueError:
                return self._plain(s.cid, op, "bad request", mtu)
            if len(phone_nonce) < 16:
                return self._plain(s.cid, op, "bad request", mtu)
            if req.get("v") == 2:
                keys = session_keys_v2(setup_key(self.code(), self.salt), s.nonce, phone_nonce)
            elif self.legacy_auth:
                keys = session_keys(self.code(), s.nonce, phone_nonce)
            else:
                return self._plain(s.cid, op, "update BirdEcho to sign in to this Base", mtu)
            if not hmac.compare_digest(mac, keys["phone"]):
                self.fails.append(self.clock())
                return self._plain(s.cid, op, "wrong setup code", mtu)
            s.keys = keys
            return self._send(s, {"re": "auth", "ok": True, "mac": keys["base"].hex()}, mtu, sealed=True)

        if s.keys is None:
            return self._plain(s.cid, op, "not signed in", mtu)
        if op == "resend":
            if not s.last or s.last[0] != req.get("msg"):
                return self._send(s, {"re": "resend", "error": "gone"}, mtu, sealed=True)
            start = req.get("from") if isinstance(req.get("from"), int) else 0
            return s.last[1][max(0, start):]
        if op == "bye":
            self.disconnect(device)
            return []
        try:
            if op == "info":
                body = self.backend.info()
            elif op == "status":
                body = self.backend.status()
            elif op == "fetch":
                limit = req.get("limit") if isinstance(req.get("limit"), int) else self.max_batch
                phone = req.get("phone") if isinstance(req.get("phone"), str) else None
                body = self.backend.detections(max(1, min(self.max_batch, limit)), phone)
            elif op == "key":
                body = self.backend.device_key()
            elif op == "ack":
                if req.get("cursor") is None:
                    raise BackendError(400, "cursor is required")
                body = self.backend.ack(req["cursor"], req.get("phone") if isinstance(req.get("phone"), str) else None)
            else:
                raise BackendError(404, f"unknown request {op[:20]}")
        except BackendError as e:
            body = {"error": e.msg, "status": e.status}
        return self._send(s, {"re": op, **body}, mtu, sealed=True)


class LocalApi:
    """bleproto's backend: the Base's own HTTP API on this machine, with the setup code from its root-only file."""

    def __init__(self, port: int, code_file: str):
        self.url = f"http://127.0.0.1:{port}"
        self.code_file = code_file

    def code(self) -> str:
        with open(self.code_file) as f:
            return normalize_code(f.read())

    def call(self, method: str, path: str, body: dict | None = None, timeout: int = 30) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method)
        # The phone signed in with the setup code, so it may do what the code allows on the Wi-Fi API.
        req.add_header("X-Setup-Code", self.code())
        if body is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read() or b"{}").get("error") or e.reason
            except ValueError:
                msg = e.reason
            raise BackendError(e.code, str(msg))
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise BackendError(503, f"Base service not answering ({type(e).__name__})")

    def info(self) -> dict:
        return self.call("GET", "/api/info")

    def status(self) -> dict:
        return self.call("GET", "/api/status")

    def detections(self, limit: int, phone: str | None = None) -> dict:
        return self.call("GET", f"/api/detections?limit={limit}" + (f"&phone={quote(phone)}" if phone else ""))

    def device_key(self) -> dict:
        return self.call("POST", "/api/device-key", {})

    def ack(self, cursor, phone: str | None = None) -> dict:
        return self.call("POST", "/api/ack", {"cursor": cursor, **({"phone": phone} if phone else {})})
