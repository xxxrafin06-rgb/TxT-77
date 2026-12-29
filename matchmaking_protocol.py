# -*- coding: utf-8 -*-
"""
Craftland & Free Fire OB56 Matchmaking Protocol Codec & State Machine.

Verified against OB56 BD capture (CF OB56.pcapng, Account UID 19377837647, BD Region)
and OB55 CMF.pcapng baseline.
"""

from __future__ import annotations

import itertools
import random
import struct
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from message_ids import MESSAGE_ID_TO_NAME
import JXETeam_pb2

# ==================== PROTOCOL CONSTANTS (VERIFIED FROM CMF.pcapng) ====================
CMD_KEEPALIVE = 0x02
CMD_PLAYER_PROFILE = 0x03
CMD_MATCH_RESULT = 0x04
CMD_ROOM_STATUS = 0x05
CMD_SOCIAL_SYNC = 0x08
CMD_ROOM_CONFIG_SYNC = 0x0B
CMD_LOBBY_RECONNECT = 0x0D
CMD_MATCHMAKING = 0x0E
CMD_MATCHMAKING_CANCEL = 0x0F
CMD_PLAYER_STATUS = 0x10
CMD_CHAT_CHANNEL = 0x12
CMD_CHAT_ACK = 0x19
CMD_LOBBY_RPC = 0x1D
CMD_ROOM_CREATION = 0x25
CMD_SETTINGS_SYNC = 0x27
CMD_TELEMETRY = 0x28

# OB56 TCP auth handshake commands verified on 202.81.106.63:39698 & 202.81.106.105:39800
CMD_AUTH_ONLINE = 0x8D
CMD_AUTH_CHAT = 0x79
LEGACY_CMD_AUTH_ONLINE = 0x71
LEGACY_CMD_AUTH_CHAT = 0x92

# OB56 RUDP match exit & sync commands verified in CF OB56.pcapng
CMD_UDP_BYEBYE = 4
CMD_RUDP_PLAYER_QUIT = 102
CMD_RUDP_MATCH_END = 103
CMD_RUDP_PLAYER_QUIT_REQ = 191
CMD_RUDP_PLAYER_QUIT_RES = 192
CMD_RUDP_UGC_SYNC_SCORE = 720
CMD_RUDP_QUIT_FEEDBACK = 771

# OB55 BD / SG routing flag byte observed on all C->S Lobby & Chat frames
REGION_TCP_FLAGS: Dict[str, int] = {
    "BD": 0x19,
    "ID": 0x19,
    "SG": 0x19,
    "IND": 0x14,
    "IN": 0x14,
}
DEFAULT_TCP_FLAG = 0x19

# Matchmaking modes & queues verified from CMF.pcapng (0x03 sub4=7, 0x0e sub4=2/16, UDP 448)
CRAFTLAND_MODE_ID = 25
CRAFTLAND_QUEUE_ID = 53
WORKSHOP_START_ACTION = 51
DEFAULT_CRAFTLAND_MAP_CODE = "9A882B03B35E14585D76F7907FC25C2FK675"
LONE_WOLF_MODE_ID = 11
LONE_WOLF_QUEUE_ID = 43

DEFAULT_CLIENT_VERSION = "1.135.8"
DEFAULT_CLIENT_VERSION_CODE = "2019121489"
DEFAULT_AVATAR_ID = 902000030
DEFAULT_HELLO_SUFFIX = "5025"
DEFAULT_RELAY_ADDRS = (
    "csoversea.stronghold.freefiremobile.com;"
    "0.0.0.0;34.126.76.45;34.87.177.14;34.87.170.230;35.185.183.57"
)
DEFAULT_SESSION_NONCE_64 = 1278598836776033540

# RUDP constants (match main.py & verified CMF.pcapng)
CRC7_TABLE = bytes([
    0, 9, 18, 27, 36, 45, 54, 63, 72, 65, 90, 83, 108, 101, 126, 119,
    25, 16, 11, 2, 61, 52, 47, 38, 81, 88, 67, 74, 117, 124, 103, 110,
    50, 59, 32, 41, 22, 31, 4, 13, 122, 115, 104, 97, 94, 87, 76, 69,
    43, 34, 57, 48, 15, 6, 29, 20, 99, 106, 113, 120, 71, 78, 85, 92,
    100, 109, 118, 127, 64, 73, 82, 91, 44, 37, 62, 55, 8, 1, 26, 19,
    125, 116, 111, 102, 89, 80, 75, 66, 53, 60, 39, 46, 17, 24, 3, 10,
    86, 95, 68, 77, 114, 123, 96, 105, 30, 23, 12, 5, 58, 51, 40, 33,
    79, 70, 93, 84, 107, 98, 121, 112, 7, 14, 21, 28, 35, 42, 49, 56,
    65, 72, 83, 90, 101, 108, 119, 126, 9, 0, 27, 18, 45, 36, 63, 54,
    88, 81, 74, 67, 124, 117, 110, 103, 16, 25, 2, 11, 52, 61, 38, 47,
    115, 122, 97, 104, 87, 94, 69, 76, 59, 50, 41, 32, 31, 22, 13, 4,
    106, 99, 120, 113, 78, 71, 92, 85, 34, 43, 48, 57, 6, 15, 20, 29,
    37, 44, 55, 62, 1, 8, 19, 26, 109, 100, 127, 118, 73, 64, 91, 82,
    60, 53, 46, 39, 24, 17, 10, 3, 116, 125, 102, 111, 80, 89, 66, 75,
    23, 30, 5, 12, 51, 58, 33, 40, 95, 86, 77, 68, 123, 114, 105, 96,
    14, 7, 28, 21, 42, 35, 56, 49, 70, 79, 84, 93, 98, 107, 112, 121,
])

_TEA_DELTA = 0x9E3779B9
_TEA_ROUNDS = 16
_RUDP_FIELD_SIZES = {0: 1, 1: 2, 2: 2, 3: 1, 4: 2}
_RUDP_FIELD_NAMES = {0: "sendOption", 1: "cmd", 2: "orderId", 3: "flags", 4: "length"}

# Matchmaking states (grounded in observed 0x0e / 0x0f / UDP lifecycle)
STATE_DISCONNECTED = "DISCONNECTED"
STATE_CONNECTED = "CONNECTED"
STATE_SEARCHING = "SEARCHING"
STATE_QUEUED = "QUEUED"
STATE_ROOM_PREPARED = "ROOM_PREPARED"
STATE_COUNTDOWN = "COUNTDOWN"
STATE_MATCH_DISPATCHED = "MATCH_DISPATCHED"
STATE_IN_MATCH = "IN_MATCH"
STATE_QUEUE_REJECTED = "QUEUE_REJECTED"
STATE_QUEUE_CANCELLED = "QUEUE_CANCELLED"
STATE_UNSUPPORTED_SERVER = "UNSUPPORTED_SERVER"


def redact_account_id(account_id: Any) -> str:
    """Return a masked identifier safe for diagnostic logs (never leaks full UID)."""
    s = str(account_id or "").strip()
    if not s:
        return "***"
    if len(s) <= 4:
        return "***"
    return f"***{s[-4:]}"


def get_region_tcp_flag(region: Optional[str]) -> int:
    """Return the verified C->S TCP header routing byte for the region."""
    reg = str(region or "BD").strip().upper()
    return REGION_TCP_FLAGS.get(reg, DEFAULT_TCP_FLAG)


# ==================== VARINT & PROTOBUF WIRE HELPERS ====================

def encode_varint(n: int) -> bytes:
    """Encode a non-negative integer as unsigned LEB128 varint."""
    if n < 0:
        raise ValueError(f"Varint cannot be negative: {n}")
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            b |= 0x80
        out.append(b)
        if not n:
            break
    return bytes(out)


def decode_varint(data: bytes, offset: int = 0) -> Tuple[Optional[int], int]:
    """Decode one unsigned LEB128 varint from data starting at offset."""
    result = 0
    shift = 0
    while offset < len(data):
        byte = data[offset]
        offset += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, offset
        shift += 7
        if shift > 70:
            return None, offset
    return None, offset


def encode_zigzag_length(length: int) -> bytes:
    """Encode string/bytes length with zigzag shift used by RUDP binary structs."""
    return encode_varint((int(length) << 1) & 0xFFFFFFFFFFFFFFFF)


def encode_protobuf_fields(fields: Dict[Any, Any]) -> bytes:
    """Serialize a field-number -> value mapping into Protobuf wire bytes."""
    packet = bytearray()
    for raw_field, value in fields.items():
        if value is None:
            continue
        field_num = int(raw_field)
        if isinstance(value, dict):
            nested = encode_protobuf_fields(value)
            tag = encode_varint((field_num << 3) | 2)
            packet.extend(tag + encode_varint(len(nested)) + nested)
        elif isinstance(value, list):
            for item in value:
                packet.extend(encode_protobuf_fields({field_num: item}))
        elif isinstance(value, bool):
            packet.extend(encode_varint((field_num << 3) | 0) + encode_varint(1 if value else 0))
        elif isinstance(value, int):
            packet.extend(encode_varint((field_num << 3) | 0) + encode_varint(value))
        elif isinstance(value, str):
            enc = value.encode("utf-8")
            packet.extend(encode_varint((field_num << 3) | 2) + encode_varint(len(enc)) + enc)
        elif isinstance(value, (bytes, bytearray)):
            enc = bytes(value)
            packet.extend(encode_varint((field_num << 3) | 2) + encode_varint(len(enc)) + enc)
    return bytes(packet)


def _is_clean_utf8(raw: bytes) -> Optional[str]:
    if not raw:
        return ""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if any(ord(ch) < 32 and ch not in "\r\n\t" for ch in text):
        return None
    return text


def decode_protobuf_strict(data: bytes, depth: int = 0, max_depth: int = 12) -> Optional[Dict[int, Any]]:
    """
    Strictly decode Protobuf wire format, requiring 100% consumption of data.
    Repeated field numbers are preserved as lists; single occurrences are scalar values.
    Returns None if data is not valid Protobuf wire bytes.
    """
    if depth > max_depth or not data:
        return None
    result: Dict[int, Any] = {}
    offset = 0
    total = len(data)
    while offset < total:
        tag, offset = decode_varint(data, offset)
        if tag is None:
            return None
        field_num, wire_type = tag >> 3, tag & 7
        if field_num <= 0 or field_num > 100000 or wire_type not in (0, 1, 2, 5):
            return None

        if wire_type == 0:
            val, offset = decode_varint(data, offset)
            if val is None:
                return None
        elif wire_type == 1:
            if offset + 8 > total:
                return None
            val = struct.unpack_from("<Q", data, offset)[0]
            offset += 8
        elif wire_type == 5:
            if offset + 4 > total:
                return None
            val = struct.unpack_from("<I", data, offset)[0]
            offset += 4
        else:  # wire_type == 2
            size, offset = decode_varint(data, offset)
            if size is None or size < 0 or offset + size > total:
                return None
            raw = data[offset:offset + size]
            offset += size
            if size == 0:
                val = ""
            else:
                text = _is_clean_utf8(raw)
                if text is not None:
                    val = text
                else:
                    nested = decode_protobuf_strict(raw, depth + 1, max_depth)
                    if nested is not None:
                        val = nested
                    else:
                        # Try packed varints only when at least 2 multi-byte or valid varints consume buffer
                        packed: List[int] = []
                        poff = 0
                        while poff < len(raw):
                            pv, poff = decode_varint(raw, poff)
                            if pv is None:
                                packed = []
                                break
                            packed.append(pv)
                        if packed and poff == len(raw) and len(packed) >= 2:
                            val = packed
                        else:
                            val = raw

        if field_num in result:
            existing = result[field_num]
            if isinstance(existing, list):
                existing.append(val)
            else:
                result[field_num] = [existing, val]
        else:
            result[field_num] = val

    if offset != total:
        return None
    return result


def pb_get(msg: Any, *path: int, default: Any = None) -> Any:
    """Safely traverse nested decoded protobuf dicts by integer field numbers."""
    cur = msg
    for key in path:
        if isinstance(cur, list):
            cur = cur[0] if cur else None
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


# ==================== TCP FRAMING & STREAM REASSEMBLY ====================

def aes_cbc_encrypt(plaintext: bytes, key: bytes, iv: bytes) -> bytes:
    """Encrypt plaintext with AES-128-CBC and PKCS7 padding."""
    return AES.new(key, AES.MODE_CBC, iv).encrypt(pad(plaintext, AES.block_size))


def build_tcp_auth_packet(
    account_id: int,
    token: str,
    server_time: int,
    key: bytes,
    iv: bytes,
    region: str = "BD",
    conn_type: str = "OnLine",
    cmd_override: Optional[int] = None,
) -> str:
    """
    Build TCP gateway/chat authentication handshake hex packet.

    Verified against live OB56 BD gateway (148.222.66.130:39698 & 202.81.106.81:39800):
    - OnLine (port 39698): [0x8d][flag][uid:8B BE][ts:4B BE][0000000000000000:8B][len:4B BE][enc]
    - ChaT   (port 39800): [0x79][flag][uid:8B BE][ts:4B BE][len:4B BE][enc]
    """
    flag = get_region_tcp_flag(region)
    is_online = str(conn_type).lower() == "online"
    cmd = cmd_override if cmd_override is not None else (CMD_AUTH_ONLINE if is_online else CMD_AUTH_CHAT)
    enc = aes_cbc_encrypt(token.encode("utf-8"), key, iv)
    header = bytearray([cmd & 0xFF, flag & 0xFF])
    header.extend(struct.pack(">QI", int(account_id), int(server_time) & 0xFFFFFFFF))
    if is_online:
        header.extend(b"\x00" * 8)
    header.extend(struct.pack(">I", len(enc)))
    return (bytes(header) + enc).hex()


def build_tcp_keepalive(region: str = "BD") -> bytes:
    """Build 2-byte gateway keepalive ping (e.g. 0x02 0x19 for BD)."""
    return bytes([CMD_KEEPALIVE, get_region_tcp_flag(region) & 0xFF])


def build_c2s_frame(
    cmd: int,
    plaintext_payload: bytes,
    key: bytes,
    iv: bytes,
    region: str = "BD",
    sub_flag: int = 0x00,
) -> bytes:
    """
    Build a 6-byte header C->S encrypted TCP frame verified from CMF.pcapng:
    [cmd:1B][region_flag:1B][sub_flag:1B][enc_len:3B BE][AES-CBC(plaintext_payload)]
    """
    enc = aes_cbc_encrypt(plaintext_payload, key, iv)
    region_flag = get_region_tcp_flag(region) & 0xFF
    length = len(enc)
    if length > 0xFFFFFF:
        raise ValueError(f"Frame payload too large: {length}")
    hdr = bytes([
        cmd & 0xFF,
        region_flag,
        sub_flag & 0xFF,
        (length >> 16) & 0xFF,
        (length >> 8) & 0xFF,
        length & 0xFF,
    ])
    return hdr + enc


def is_ascii_pong_token(body: bytes) -> bool:
    """Detect short ASCII alphanumeric latency pong tokens echoed by the gateway."""
    if not (1 <= len(body) <= 8):
        return False
    return all((48 <= b <= 57) or (65 <= b <= 90) or (97 <= b <= 122) for b in body)


class LobbyFrameBuffer:
    """
    Incremental reassembler for S->C Free Fire TCP frames:
    [cmd:1B][seq:1B][flag:1B][len:2B BE][body:len bytes]
    Handles coalesced frames and fragmented multi-packet reads safely.
    """

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, chunk: bytes) -> List[Dict[str, Any]]:
        if chunk:
            self._buf.extend(chunk)
        frames: List[Dict[str, Any]] = []
        while len(self._buf) >= 5:
            cmd = self._buf[0]
            seq = self._buf[1]
            flag = self._buf[2]
            length = (self._buf[3] << 8) | self._buf[4]
            total = 5 + length
            if len(self._buf) < total:
                break
            raw = bytes(self._buf[:total])
            body = raw[5:]
            del self._buf[:total]

            pb = None
            pong = False
            if body:
                if cmd >= 0x80 and is_ascii_pong_token(body):
                    pong = True
                elif is_ascii_pong_token(body):
                    pb = decode_protobuf_strict(body)
                    pong = pb is None
                else:
                    pb = decode_protobuf_strict(body)

            frames.append({
                "cmd": cmd,
                "seq": seq,
                "flag": flag,
                "length": length,
                "body": body,
                "pb": pb,
                "is_pong": pong,
                "raw": raw,
            })
        return frames

    def pending_bytes(self) -> int:
        return len(self._buf)


# ==================== MATCHMAKING REQUEST BUILDERS ====================

# Client security/device telemetry template fields for StartMatch.main.field_12
# Derived from the original client's StartMatch structure (contains no user tokens or passwords;
# field 12.8 remote client version is always populated dynamically from runtime client_version).
_STARTMATCH_F12_1 = (
    b"088F82BF02A967670201010000000000001600010015000222F97EEE0F000000"
    b"4676251400000000000000000000000000000000000000ff00000000cacfa16d"
)
_STARTMATCH_F12_2 = 36
_STARTMATCH_F12_3 = bytes.fromhex(
    "735d5e571400024a775d45414d1a041b1c001f11010449715f4243481a001e1d071c1703004b1a40"
    "66785c524570735c51486775421b5c5a4c07504042685a63610816054e19025e75196001477c0151"
    "65406370195f5547404e4550640103020f1304064863754268676c755f65576e40467e5f0a417a47"
    "01026d675d6e73670b1108495a4c6a0b78470b740065645e525a057258425f584a447d4e6759440c"
    "11044e7c596d7f4b625f7d04055a47505c4e1d6b5b4107447d7201057d7f0f14084e430457674f7e"
    "517d72015172415d027473577c4d615f79535256780911030f4d5e027a797f614165067806505d53"
    "777750475e75064257076500460817014e741e7e5078487e7a7c465e7669767153497064605a7376"
    "677773550d160148037e18675966787f4c42607a645f577e7b441b460776026b18685d0b11020549"
    "0060020f70676175654674706671797f41067346677c4e06585e780f15074c57047b40517075415f"
    "6364027259674b5b0166407f7340600407770a"
)
_STARTMATCH_F12_4 = b"z]\\R"
_STARTMATCH_F12_6 = 11
_STARTMATCH_F12_7 = bytes.fromhex("16730506716272751613")
_STARTMATCH_F12_9 = 3
_STARTMATCH_F12_10 = 1
_STARTMATCH_F12_11 = bytes.fromhex(
    "03626253513635686e556f4e36416456324b796f566c636f477776484f624e56526c4d727073504b"
    "4f43654177616848494176795556497273743752737149734a7a786b3247525268377a2f63766462"
    "6d504f6a73552f79626d38547a4c69586d2f474351696d494b53486833447955726f39515152756c"
    "34545350626d6d624b7949565937545671577059455372323646572f59624578507338514f706d31"
    "7372785455736c30796a434144444d4f34616a654b615753366361496c554b4963797a494e396d52"
    "516f715277687939797257476d337a644345337a6a61436f492f5a585233656f65365a42647a6467"
    "7654636b6b665733356e4d4c6a6a565072564b6433523172756174394e50514150724a5546627859"
    "696c4c5a3859707336654d5447666b6649793574666a526c314d4648706b51774c63733744396563"
    "78566c41636f374e664f6d2b30654756466c4434744478706771385533595973587645384842502f"
    "70666c767a737138316a32524f4d7857437556445442492f684735625462773166456e4249725162"
    "762b636144775147696f74554e316d4c4b77734379456f4766706746614251457645672b736a764c"
    "4c78704743334c304a5344532f74526169504354553344374e6249306547516651622f5a466f4c36"
    "455630775a324d6f583932414c572f5049752f56634663584e70596b356f7966326151416a536971"
    "486a2f363276354843644f525551303578754e617179525162565370465430313765523767525563"
    "6b4966366c6f447476342b514e4a4670766d74757077707774396a5a5974437a4b56743657726d6e"
    "36785837706658456251555434684f3758"
)
_STARTMATCH_PING_BYTES = bytes([1, 9, 10, 11, 18, 25, 32, 39])
_WORKSHOP_PING_BYTES = bytes([1, 7, 9, 10, 11, 18, 25, 26, 32, 39, 41])


def build_profile_sync_request(account_id: Optional[int] = None) -> bytes:
    """Build C->S 0x03 profile & playable modes schedule query: {1: 7}."""
    return encode_protobuf_fields({1: 7})


def build_catalog_sync_request(account_id: Optional[int] = None) -> bytes:
    """Build C->S 0x0e room modes & rules catalog query: {1: 32}."""
    return encode_protobuf_fields({1: 32})


def build_version_sync_request(client_version_code: str = DEFAULT_CLIENT_VERSION_CODE) -> bytes:
    """Build C->S 0x1d client version check payload captured from OB55 client."""
    ver_code = str(client_version_code or DEFAULT_CLIENT_VERSION_CODE).strip()
    return encode_protobuf_fields({
        1: 6,
        2: {1: 3, 2: ver_code, 3: 1, 4: 1},
    })


def format_workshop_share_tag(map_code: str) -> str:
    """Normalize a Craftland map code into the #FREEFIRE<code >/1 search tag."""
    mc = str(map_code or "").strip().lstrip("#")
    if mc.upper().startswith("FREEFIRE"):
        return f"#{mc}/1"
    return f"#FREEFIRE{mc}/1"


def build_workshop_matchmaking_request(
    map_code: str = DEFAULT_CRAFTLAND_MAP_CODE,
    client_version: str = DEFAULT_CLIENT_VERSION,
    language: str = "en",
    ping_bytes: Optional[bytes] = None,
    include_security_telemetry: bool = False,
) -> bytes:
    """
    Build C->S 0x0E Craftland Workshop search/start request ({1: 51, 2: WorkshopStart}).

    Verified against decrypted OB55 Android gateway traffic and live BD server dispatch
    (`ROOM_PREPARED -> COUNTDOWN -> DISPATCH` for mode=25, queue=53).
    Minimal field_15 (`{8: client_version}`) matches live server requirements cleanly without
    shipping stale session-specific anticheat tokens.
    """
    mc = str(map_code or DEFAULT_CRAFTLAND_MAP_CODE).strip().lstrip("#")
    if not mc:
        mc = DEFAULT_CRAFTLAND_MAP_CODE
    ver = str(client_version or DEFAULT_CLIENT_VERSION).strip()
    lang = str(language or "en").strip() or "en"
    pings = ping_bytes if ping_bytes is not None else _WORKSHOP_PING_BYTES

    workshop_main = encode_protobuf_fields({
        1: 1,
        2: mc,
        5: pings,
        6: 6,
        7: 1,
        8: lang,
        14: 1,
        15: _build_startmatch_field12(ver, include_security_telemetry=include_security_telemetry),
        17: encode_protobuf_fields({
            1: "Craftland_Search",
            2: format_workshop_share_tag(mc),
        }),
    })
    return encode_protobuf_fields({
        1: WORKSHOP_START_ACTION,
        2: workshop_main,
    })


def build_cancel_queue_request(account_id: Optional[int] = None) -> bytes:
    """Build C->S 0x0f queue cancel/exit request: {1: 1}."""
    return encode_protobuf_fields({1: 1})


_startmatch_seq = 700


def _get_next_startmatch_counter() -> int:
    global _startmatch_seq
    val = _startmatch_seq
    _startmatch_seq += 1
    return val


CMD_SECURITY_CHALLENGE = 0x28

_ANTICHEAT_0X28_PAYLOAD = bytes.fromhex(
    "54706ec8a80b7a09e80b7ba942c54d2b650b1300c91a00006db490eb6b72a3f87d1ad5762b2a1595"
    "6a83d1cb24b97da3ba0297095b3bdab4853bb96ef348e31a890f7c7ca0843296dae39ad23669bc9d"
    "4020340a8f049fdd6aa293511619abcdbfe1db6c62563ace7754bca9ee9092f11b7ed1e65ef47f7c"
    "7b7e1160cb44e7a46e37d39ad2a184305570505364c9de662de5ef9feca99ae9f703954731080f40"
    "9143c54f8b9b63df59e0fa44f44c7e87b6adc1c0138208006ccb68f63fe9565401e7208f82c4df6f"
    "77a1fd6d008f3271b61890425308ee33fafdd8a1ed1c616ba583478feef906a7e0b5773c603e35cf"
    "bfce17a82bd76dc8e8b82019787e178c6563f86274e7fd5e5080464f82ba980b4a3a157e652dbc59"
    "ef1b709e6d8b9e381c99f69ecdb694aaae8787bf1b24eca43b32d01b0b0cbb3ce533a419766c35e8"
    "07ee138892ba8d0d369586e429a21aac216d0f5b484375271500f8422afa4f1366c9fd6810e22ef9"
    "016ab90afe1292989c219b82d00dded1dfe9b4acd1df3912f8bd947196e92ce04fa600eb2792aaee"
    "9777d2dcfb60b6ee5642c6195c55222930b935f370d40d2377c48c3eeb1433ebd7ff598638737d07"
    "5b0e4aafd90b64899c20ec1e1ce785184d4dcd984cd925d9ed8fd67df86fe4e5a0850c21a896d83c"
    "7d9ef6a454c2d2302471a2367ec4c7224e9688176d835b79aa4a3504ecfa0749e816cbbe94c55e15"
    "aba87e1b1457f25eef82c895eaea19031dca7ebb4c4699450c45062b847a4c3e9e1734946b49e330"
    "ed3cdc7794d90c7c11a476b8f24271903be40d883b9ab484369fbb1d1671bc85d08ed1c86591c20d"
    "61ce446f5a70ea2c6dc399951df94e6f61a00516f04fe270bfb83aa94160a256b3ceabede653d626"
    "2637603aadfb71ccf1800e04cace97cda44adfc63b7ea08c0d558bb0f4244c1314b929f578cd453a"
    "d7106162b2332a6dbe37a7ab6a060efb6df6a8c1d6693120a34de7156bb5de43e2f6666c6fcb2df5"
    "c6c4d376424bfa004df43e0e71c4ce5d41c8c6f10f41611e78ee484bb7494f1283036720199a4a77"
    "6d437976d1ce34111016fa9c27e053fc39c633f26f7ba618beca918ab0e420cf78df6da3c72f883f"
    "c85b5d59ae384c3e81dc87be3878daf6323ed81c170ca923d15fca76190230a254b84693c3a98e03"
    "3891c6ea20b546b0275612601968276b5750a60962e9510e2ac1ea6410b82ebb2d318b65907c90f5"
    "94658680dd1dd2cadae2f2b7c7d93b5ffcfc9575adb95ea378f26feb499089b28277d2c1f13ca3b0"
    "4e72a875333a4d6465ee6eb62f8f5c2577d2c73bdb0639afd7fb658b33343c0d5b4c5cb4e35c12e6"
    "f24cef1e1ce3821a0213fbca7fcb17d3fbe4d86dde76d6b18dd4613fa79be67c4780c6f2008dbd3c"
    "433ef8672a98f9631ec4c9592fd14a77861c4455c3a868418417a6f284df4c1fb0b9440e1e54f204"
    "c39df6c5de852f545a882ee0166581450355462380684c6a84b20f225b741165ee9fb0e6c7b6cfc4"
    "5687e3259a0ec051f93a09fa0c178a0da558b089ad5e17411356c7bc796ebc841df5fea1b8eaa9fc"
    "9952a74eca01585c4b5203f3f61c13defd6d1e08bee9e711905fed5554c3e8a2380de29c46542404"
    "4c7c24482f813a001f9f8a787787de26e4aacd8d252bd8e50787b5425afcd68110af23a0ca539f7e"
    "e6c3c27784ad32794066a23fe40fd175abf98b887e8e47bbd3d7cdd9709895095740c70307b1dc83"
    "8a6162c382c433bc9200fed00ff7759d06dabdd610c049b273af1fbac545501a5fb562d3dca197cb"
    "4ae0c35ae12609de793f391a8cdb98c1e7a64c7e1309757bdd5d07b7623b509b69bf7ee8f28c34a8"
    "deea53770f300e23b6d1e4be9aa0fc9d3d8f8f24f407b955f83008b7686ae77ce113b2e7ab376728"
    "1f5dc6b57a6180de40acaee2eeaf81a6d41dfd1c89187b0512045facef5c3cb7fb091d66baea961f"
    "9c5ca2080f95eefd7e53b3cc0201274208066709328948691a94e67968c0f14fe3cecee32029aff9"
    "038cbe0f4ae0b4c45eb62aa4c854eb71e3cadd64c7e150754664a422f448f061a5e08b8d788f25a1"
    "c59c88cb7391f91d1410d60801a4bec2d8786bc29ed604f88401efd163e61989448facdc0bdb25a6"
    "2ff25ba9cf403c0e07fc22c0d2b2e5cf46a7c158e72509de793f3b1888da98c1e7a64e7c180a757b"
    "dd5d14a8786860d87fbe6d9699f84ca76851d5d3c4216fda1533fd9a660d222e27d38a1b481cfdf5"
    "e3ecffe9c31e220242880ce086478166d47ca9720aef8661760e3a5109ee26d0267441736ae9f9b7"
    "56c0062573aeeec44a4d928d81e33580d4a0a854aec2a101c0e9f3da48220c91bc01f62b69e4f810"
    "fa2b429c8d6dc850e7cd19eb7a7db4298c08a13a0e9c3e9c037e6539416936b390a56761b126dd3c"
    "3cb4fdf5d610400ebfa90d014dafbcf41712d845e3b3698eefce0c7882dd7eb0a69c37e31d53ac1c"
    "54ddba5ea35997409bdc2feb62db86ca719582e82dd1ce7c5a617713e6bfac4bbcea51e2bb8d10e5"
    "466c3c6fdba979d7b69dd83ef08937d64192030d07304c414517369a71ac5f1bef4159c5711da56a"
    "b075d62dc2945d731eef39edaf1f37d76bb24c883a9ef8ef3fa3e9721d68b9da8d8f82c07dc19257"
    "308415205d3cbc2c29ae9eae1093502323f95c19a449e739abaf7cfb2e7fab6fe7a2acf5ba07d773"
    "23323174f7ed37f0e7d51e5add81c186e73b83943f69e4da5915b6e296213d1346e862e0458d422d"
    "8e07243ce26e452fe76eeca06a0641936acca1c1c16d5b23a84abc0371e0d51be3aa3a0635de7199"
    "d2c4937b0704ac4b0e85625c75ddda5f1481fba46d41101d35bb1447e80b4c2f83103b4f53cd027e"
    "2c05282294a93c454216a7c820ab3dab489431fe6e16f21deec98bdaf0f10cc074843de6dd36da68"
    "8a0f1b04e4272221efdfe0f0752483a5722e81161012f860ac18ca2f640927a55eb100978bb7d614"
    "6bc5cde339f70da02e3a425d1849257d5652a41f68a51f4b6ad8d4655cac7fa21770a73ca0238ca0"
    "cb2a9285c01ad9d9ccfab4b8d1c07d50e6a4834491e473f60aa92cf41fc585b18774c1cdfb2fa5b0"
    "5e729a69006364307b991bcd76cb75397ad1d538f72e35aaddfb549a3f237b134e0f4eb2d20a2eb9"
    "c211b84543fcd2431321fec757d22ac8f88fd069f076d2ba9ad63c7eba93d12536d3f6ad1396af70"
    "242db6346ac2a22106c8d54f2bce092aa71f6555e2a12648c916b6a2cac27114e0e6034b1942af1c"
    "84c4ca90b19814080f8c7ea9462d894950441f7bd922723f665f899ad02163d0036bff9b2259792c"
    "27c59843351cb1fee3e7eef7d45b4d5059871ce79051d225d173a72117fed26e2001304c16e1708e"
    "7b6049643ee8e9a8448c7b6c73f2af82595a94919ebd768588afba41e485a65e9efdf9c552394f9c"
    "ea5ae5277ddaef05f56e15c2976fca02a1874dbb6e21a9339f46b32d15d83a9b0d2c30314a7738ba"
    "81b52c3bef35997a26aae7b3805b5405b2b11b4746f3aab01517884ffcf528dfa6da0474d3d82ff6"
    "bf8e7b8c4045a0135989b45fa809c347d18526f436d9d5de259f91ba7b84cd79037b721ab1eaf919"
    "e3ec49e7bf800de2406d6a3882f924d6e0cddf6cabc13c8e1ac655515564054f42003ecb72b90d43"
    "e68dedbd746a84a5736484094310e778bd08f0737e4d32a002e34990d8e6d0576cc5cdb539f45cf2"
    "653a14021b0370300259e8026bf75e4a7b9ab66e48a169aa4330ec60f82f8ff49b60c9df8d478188"
    "c5a0a8b9dacc3411bceadb22c4bc31ed15f93eea4dc7d8edd228d099fc7ea9ac0f7ec0750f277e3c"
    "36f738f774da412b779dd76ae55f3aafd6d8539c383134105b215fabe81d2cb8de0fb05f5dfcc243"
    "434eabc951d83a98bb91c329fc3a8fe4c2836421b79189312a83fdf45482a0681220bb6f3a9dfd70"
    "1acf9155629e1674b04d5415cfe82b3dcf52d7ef85d35c18f0f252155a17a31985c6d7c3e581410e"
    "0c932be61d288e19555e1d2f9522263eec1359992447f163e776ce2b93955b261ca430eebc1c31d5"
    "6fb44ad8689ff2b966f3a6761230ed8889dd84da709e974d3893082f0e63bf782eaa9cb415c34626"
    "3ef84a4baa40e532f7e871a02c34a339aea5ade6ee51d02276796c20ffbf37a1aed145568e8dc098"
    "a92dd5ca3a64eec55c14e9b3ce2223130ba661e3418b172a9550233ce5751731a934ebf06c514f89"
    "6c98a194d86a5e25ef1ebd1872e6d001e9f3611c6fc929cfd5c3c934410ef84a52c23000638edd52"
    "519eeaaf6d42091a65b95946e0141c2cd25e3b4d569b5d212809647193f43d404315a0cb7ff93bf0"
    "529030fb2746af19ea9399dbe4b16e986f897de3df79d86cc70b180aac3c263be3dee9b7706a87ac"
    "7160d50a0b0fef79b35ef77077077ba05cb74c9690e4cf5f6dcdcde371f75ff7363d190848547030"
    "4a54ae0c68f159532bd2be3d48f33cb74520f877bb12c6e5967fc9d68d4fd4dc82a0f8eb84c9330f"
    "bfe2d638dea975cc56e965f84f94c5ecdd238697a730e6a90429c37e5f3b2b6076f47bec74da496b"
    "24928371a6193bb5ddbc00cc6c7d64500c4c1deb8c4d61f4c33ebd440be880005c1bf7dc49997e9e"
    "b9959235bf64cfa6cc976933e5c38c7b2189aaf50688ae2b0f2fe45e2d82dc7f01849001268b4b2a"
    "fb153947b0b32b0cc517b6b4ca94025bb2ac481e451ea61d88c285d4e8c62855589c25e70c3b845f"
    "32696568ce203f2d83a1361670247437a0c6f5e0daced9d92b8e9e2ce713db0d9f6256f37d65907a"
    "f90aef84f46e533c1156d9a62531aebb30b5a7e2eea0f1a7d615ff1e8c00195e495b09f1fa555ed2"
    "821f7d6ebae3930b8445f26d44d1cbe97059acdf5743061a581f6e1a71d1652c5bc1b26a75d6d017"
    "b3bcb9f02c3adae50786b90b48b491c652b478a6c606896bf5909c0392ab32794a73b5759214dd32"
    "b3e188906ace1fd19dc099c17a859b585558b65615a7dcd6c0612b87dcd776ec8a18a7bc72b2059d"
    "4ae8bd976ebe39b22dfb0eac9a4644646f9b33cbbadff9db42a89459e7742cdd2e30391bde85e1c4"
    "8fc1216f07636911cb5004e0693c729501d813f9f0e928c2c8e154200e372870b7dae7b69ffa8b92"
    "3de8e049e742a541b12917a42c2bd57be40abbf4c0604971455cb8e12507f09045a7ade3e9a9f1a0"
    "bd5a954cd74355096b5a01c2e8174db1ff021e67baee8b558a4bb34b49eccfa86852a2cf040b5447"
    "06096202308532671e95e17e7bd8930dbf9a8f943422dff815dee17619a39cd050bf2ea6cf569372"
    "e5c7de79d5b063100b32da31fc4d9c75ff9adbdf2dd147adc18b999519c8cd4e4c09df091bbf90a3"
    "85272c9b8cdc75fc880af0c23db435f91cd3bdd602ce47f16bb926ed925746081fe5708196c2d78b"
    "50a6d04bfa302f8f1d657c4199d9fac2eba84d7d1b0f49748a5e52b26a3b20d172e02eafab9a10ff"
    "2508d89c892e2f8d437ae3d0360a297a6c9bdf430251f5adadb3bff495407c421ed34ab6cb068b6d"
    "ce1dfc2f56b8887c2d5e794e44a225cb2d3f1f7e3fbaa6e1078b576c25aaf8d80c1bc7d28ce32e8a"
    "82b5d93eafa7b41c82e9e5da0f765a87a906f62b6999f61eab376d9edc3fda46f38e44bf6077bc31"
    "8259a12160cf7cdf1870734206297ae4d1d17c68b86bb7727fe1baf5cf302463eae77d1455befbbd"
    "505aa81fbdf47e86f8897539c2ac25e9e6c737d51502ea7806c9ec0ff04cc736df915eb523c486c1"
    "4c9c9cd17fcee92149602149f3b98d58f59f16b3f5d552ad01306d78c6c17593b69bd828adaf7cc3"
    "35c2434655331212124541c136f15e1fb24228d46770e232ec3dc071848314573ad97892f17e7d91"
    "1df90ae53e96a5a966f2f7234869a986d688c88a2f8ec60968c34668152eef3971e0c9a442c10d6f"
    "6ca7080de801e272aee521aa6725fa6af0edf9a9be15897a6c733d25bfa662fcee881205c3df86c9"
    "a47ddfd62d39b59b4545b5efcf78765114bb2be454d74c30cc0c7072fa340760ba25e6a8670d13d8"
    "3dc8e8909c2b0163f420ac4576a0d448daf96c4660cf21d8c8c7c6464156f0065bf437097483d65c"
    "58d6ffb52418525262fb4241a45c5a289e147e1b0e944c6470506875c0e422020e51f9ca21e87cb4"
    "0c9b6dac3541c85ae997db95bdeb3dcf35ca76b889589f35d8534855a46d7e7fed80b9e32168c6fa"
    "2e24c8141b4cb338f733f028255c61f116de0eca80b28b0426d284a734a203952d7b03051b0f3871"
    "1416e6673fe71f5d6a9ebd2346b86ce7502ef626ba3ef1a89e7fc0ce965393cad4fdff92da8f681e"
    "beebd623cbb339a312ff6cf8548085b19c58dccbbc74f5bc113f812b2a66733276e269a93bca492d"
    "50c5cc7fbe407ae4e0d35b9a3e3b77591c501de3c05e0d94984fed6c6fe2f518484fd79c098c7d91"
    "bae19122ae578aefcbf5622ae1b4ca2c79dee7f1018ab6333b75d23a7dc4db254e9d846365c40058"
    "ee692f50a8d26c4e8c17a4ced98d1f4882ed1a4b5564d56f86b799c4c4f3405d288e2de7652ad61d"
    "52601971c525533f6a58c2bfd67830df7724fc8d75580c2c3ed883775b00f6f7a4eeaeee941f2904"
    "4bfd11a6d316976d8c71ff2b44e2886620446f1441a52fd06c25146a6aea8bb120c81339618dcb80"
    "2e47959193c007dfc4acca46fcd2fc12d6f8acc0083b4cd2a50de77473d9ef5ee82615cf9f67c84c"
    "f58e02bd6877b4359e4be23049956a93587f3331486837cb8ebd2537ee34a72f25adebc7824c524a"
    "bfbe1a4664faa4ff5a1fde13aba82d85bb92522881dd7bb8b18870fc1441f40b5f89e80ba15b9643"
    "9f842bfc64d083c723cc9ab67d8b9b7e0235771fbbeafa68b7e654e9b08b7ee74f69703b99b62fda"
    "e5cef96af28a728306974e054a644b4c4509379874ea0400ee92e0f0746a83ba777e815359169a7d"
    "b45ceb20200035f506e54ed893e3d75a24969eb077fd4aef6a60527346507d3d455ba71d78fd5208"
    "23eae76a5cac6df8506a9525bf03d7aa8e67cac09611f9ddd2f6f2af9c97650ebffec474bfe465fa"
    "41b27de0488ed7b0bd41fecefd26f5a40d31d52b0d69533130aa7bbf3b9d0c6b73c3c609fd0033e4"
    "8eae16cc313c36086d015df9865f61f4cf16b95f46a1c50e444ca59d008a7d92bc96992dac2f82e3"
    "ce866129f8d6db236dd5d4a15298b73d4f71ac367bc2af245484de42218b697dab0d2148aea06c4f"
    "831ea7b8dc8e025ba3ac4a290e5ef2088ac39dc2b284475f58923db65072bd4d15480a70d63e776e"
    "b54644c56754bf30ed239e7a828446760fec61bbe85f619630ac0af168aaf0a1318ddc2f757c90ac"
    "e7a4c8d63e95e00e3d970a795a2deb6378ecc3e80184197260ac311aee5fbb22feb878f52c7fa22b"
    "afb3fda9be2a886561256e64eea723f4f3963b07dedbd692e63991dc36039e891b45f6bb9b383150"
    "1aae17e44ada02739a275723fb620560a33dcfa869414c94758bec83803c3874e35de51c2eeb831d"
    "b4ac3403229932cfc6e2cf7d521ba3570e9a6b5621db8a0b1d9cbbb62432524f77fa051ef207066f"
    "961c7a1e07ac7d3a22013631d6f028083c4df8da78a820ea12806a833857ff08b6c285d4baea3cc1"
    "10d278e5c53ddc7686567d5dba615d7ab3cee2be6836ddf13303c5091a47f876bf40b7280b5d66f8"
    "0de21584cfe5ce483991cbed228b09a06a33030d4f5271605007a4553cf75b012e9fee2f52b43ab5"
    "1f679e26a02380fd8e7fd6ced31edcddf5f0f7be9c97707afdb7833ab4e273f605e77dbc19cb8796"
    "8a66db8da47be5ad0b24c37259393e7731a030f15fd3412e3c8a9171a6033fabc1d8568f3a716f53"
    "12405cb2db0105b7de17fd1710e1801b4649a39b089766d8e7cdc557fc7adef6c5971763bd848c00"
    "20fda0981396af760e2cf1422183ec334284df1234a05b2ae1177850f8a13c1cd10af7bbd1e9484a"
    "f0ed03564554f85dd580e783ec974a405f923da7417a8662004d4d68ce33706087ff04324d282867"
    "e78fb1e6dbfdc8c32b989e63b1729607b9675ea4657d882eb45ce0f9ee72426c0456dae72735ee8c"
    "00e4b3b5abfca4f68954ab59d1035d5a4a5a1fbff44d09f2ad615a36ffa8f4139c4bb34d52d5cfa7"
    "070deddf0f0257430c0a6c002e927c2d47e7b43b31c69343e2c6cfe12e2bdbe3058fba0a4ce6c6ca"
    "5bba2fb9dc00c732b285813a83b13279507dbb31a00fd932ffbff6c9259f5fa4c79e8dcd7d9e8b1f"
    "1207c74a52ef9795800d2d9e8cdc66ec9c18af9431a72deb19d9face08d557a737eb19ed9b141376"
    "52aa74d3dca1e29800f99c0891672c9b3926240bcc8abe9e92fa18235f1d0f6fcb4a14f23f7979cb"
    "24d13db7e88f56f69ea5103504296179ed8dbee1cbe892db79d9dd7cab5a9a0ca3655cee3571c425"
    "b807a3fab9754e734e1581e52528e2d245a0a4e7eda1f2a1d910e20fd0424847475300d3ad025ebb"
    "fb001763b3ede11b9154bd1b54d2e4aa3c09c8925a5a454e0c11765067d17a2b67c1b12d21d68b4c"
    "fbd7909f776c8cbc63dee05b5aeac2c146af7afd9f10cc22919d8f32d5e3206f503cf670ae18f139"
    "f592fc9e729f47bbd3c5d0a823cef44a54488d1b0dbfae9b9b262ad3ec9330badf54a0ac1e8d09e8"
    "22f6d1c3509711e474a747f19105094c0387429d83e6d5d930e9861db97c35a4035c5b65eba196d8"
    "b1e8093944511a24871643f06a4b51f97dd03dbaa4c618ff250c93dfb52675c90529a6d33d0d237d"
    "778dc65e191fa3f4f7e6e3a8935d7b594b9257bbda109738a11fc76272bf85613140611540a861ea"
    "27225b6378b0aefd0497457b35b4efc51c1cc0c58cec2f9483eeba36a2b6ad1ec7bea8944a5a4197"
    "b800a8516bd6b549ab3d0596c1239d1bb7df08e43729f845ef15b63c43cf6b8b6a252664017a4cfe"
    "c8f37a62a144c5323cfabae1fa181140eee943531ee9bce206449c1fa8f96889ee9f456b88dc7bba"
    "a69c25cf0238f84d3bd2e408b305934296d128f367da85cb3f8fdff73cc6ca256f6c2e4da2e6ff1f"
    "bcec53e4b58d08e0597b7a63e9ee7bacb28dda33ead62ec8248501060c66275e4f65259e73a70f4e"
    "f31317952714a56bfe7f8727c6c05e2449b83181a30158c069b34c9503d9fa8725f1be741e3deddc"
    "c3dd80947dc4db4b31c8167a0f3feb3129e099fd14944c273ef95149c05fad5ceda77bf42c0db133"
    "dfb3a2e8eb54d92069366476f9b37df5e5d24f0e868cc7d4e76982986062e4dc5b1de3b1f7363f7f"
    "4ae96bb514e30273e4472637ee774534e267f5f53e53439c2591afc8dc3b0b25f203ef5126e58818"
    "b1a231073c8f188898fd8228050ea0391c910e4521df8e0f13cca8f06044065235be1e17e8121f7f"
    "d046525d16dd153a76546e5cd2f42a190657e7da78a820ea08b16fa42c40c742e39cccd4e8b57f88"
    "31ce6c9b8673852ed15a4c1ef0333123dd314cca871c828eb8568c72c47ba2481f4ede9e5d2568fb"
    "e2a376746de4eeaef0add12b2f3dceb13ef7997446ccb96a1f0dc0303fa33b3ce2aeb4daaba65fe6"
    "21c2430e5224fc43b2ee35f0fa37c49da38abfa5b2ba324076d2dd1d0c8e339c10be0cc4b1c8f7b2"
    "2b73ef9f5a7adda9b531b27fae33573a6056aaa43c10cc77fbefe7d084e7aa071d80743c71eeed33"
    "c03b1212f9c0e64408b42a989fd6a5e66ff412d45e11c200b43f1078d2de53e32444838afe1c69a8"
    "19"
)


def build_security_challenge_response(action: int = 5, payload: Optional[bytes] = None) -> bytes:
    """Build C->S 0x28 anticheat response frame: {1: 5, 2: {1: payload}}."""
    p = payload if payload is not None else _ANTICHEAT_0X28_PAYLOAD
    return encode_protobuf_fields({
        1: action,
        2: encode_protobuf_fields({1: p}),
    })

def _build_startmatch_field12(client_version: str, include_security_telemetry: bool = False) -> bytes:
    """Encode StartMatch.main.field_12 with dynamic client_version and preserved wire bytes."""
    ver_bytes = str(client_version or DEFAULT_CLIENT_VERSION).strip().encode("utf-8")
    if not include_security_telemetry:
        return encode_protobuf_fields({8: ver_bytes})
    # Encode strictly matching verified wire order so nested bytes are never split into varints
    parts = [
        encode_varint((1 << 3) | 2) + encode_varint(len(_STARTMATCH_F12_1)) + _STARTMATCH_F12_1,
        encode_varint((2 << 3) | 0) + encode_varint(_get_next_startmatch_counter()),
        encode_varint((3 << 3) | 2) + encode_varint(len(_STARTMATCH_F12_3)) + _STARTMATCH_F12_3,
        encode_varint((4 << 3) | 2) + encode_varint(len(_STARTMATCH_F12_4)) + _STARTMATCH_F12_4,
        encode_varint((6 << 3) | 0) + encode_varint(_STARTMATCH_F12_6),
        encode_varint((7 << 3) | 2) + encode_varint(len(_STARTMATCH_F12_7)) + _STARTMATCH_F12_7,
        encode_varint((8 << 3) | 2) + encode_varint(len(ver_bytes)) + ver_bytes,
        encode_varint((9 << 3) | 0) + encode_varint(_STARTMATCH_F12_9),
        encode_varint((10 << 3) | 0) + encode_varint(_STARTMATCH_F12_10),
        encode_varint((11 << 3) | 2) + encode_varint(len(_STARTMATCH_F12_11)) + _STARTMATCH_F12_11,
    ]
    return b"".join(parts)


def build_craftland_matchmaking_request(
    account_id: Optional[int] = None,
    region: str = "BD",
    client_version: str = DEFAULT_CLIENT_VERSION,
    mode_id: int = CRAFTLAND_MODE_ID,
    queue_id: int = CRAFTLAND_QUEUE_ID,
    map_code: str = "",
    map_name: str = "",
    use_envelope: bool = False,
    include_security_telemetry: bool = False,
) -> bytes:
    """
    Build the C->S 0x0E StartMatch matchmaking request verified against live gateway & JXETeam_pb2.

    Verified C->S schema: top-level {1: 1 (action=StartMatch), 2: StartMatch.main} with NO
    {1: uid, 2: 0x0e, 4: 1, 5: ...} S->C wrapper (which caused the server to drop requests).
    All StartMatch.main fields (1=mode bytes, 2=queue_id, 7=region_list, 8=1, 9=packed ping IDs,
    11=1, 12=client version + security telemetry, 20=IDC latencies) live cleanly inside field 2.

    Note: C->S 0x0e (1440B) in CMF.pcapng carried additional workshop map metadata (~150B)
    encrypted under a session key absent from the capture. Undocumented inner fields for custom
    map selection are intentionally NOT fabricated here; use_envelope is kept only as a
    deprecated compatibility flag (default False).
    """
    reg = str(region or "BD").strip().upper()
    ver = str(client_version or DEFAULT_CLIENT_VERSION).strip()

    main_fields: Dict[int, Any] = {
        1: bytes([int(mode_id) & 0xFF]),
        2: int(queue_id),
        7: [
            {1: "IDC1", 2: 40, 3: reg},
            {1: "IDC2", 2: 45, 3: reg},
        ],
        8: 1,
        9: _STARTMATCH_PING_BYTES,
        11: 1,
        12: _build_startmatch_field12(ver, include_security_telemetry=include_security_telemetry),
        20: [
            {1: 3, 2: 45},
            {1: 4, 2: 50},
            {1: 5, 2: 60},
            {1: 29, 2: 55},
            {1: 22, 2: 40},
            {1: 14, 2: 50},
            {1: 21},
        ],
    }

    start_match_bytes = encode_protobuf_fields({
        1: 1,
        2: encode_protobuf_fields(main_fields),
    })

    if not use_envelope:
        return start_match_bytes

    env: Dict[int, Any] = {
        2: CMD_MATCHMAKING,
        4: 1,
        5: start_match_bytes,
    }
    if account_id is not None and int(account_id) > 0:
        env[1] = int(account_id)
    return encode_protobuf_fields(env)


# ==================== S->C MATCHMAKING STATE MACHINE ====================

@dataclass
class MatchmakingResult:
    state: str
    event: str
    message: str
    room_id: Optional[int] = None
    match_id: Optional[int] = None
    server_ip_port: Optional[str] = None
    udp_key: Optional[str] = None
    match_code: Optional[str] = None
    mode_id: Optional[int] = None
    queue_id: Optional[int] = None
    map_code: Optional[str] = None
    map_name: Optional[str] = None
    opponent_name: Optional[str] = None
    countdown: Optional[int] = None
    status_code: Optional[int] = None
    legacy_token: str = ""
    level: Optional[int] = None
    exp: Optional[int] = None
    gained_exp: Optional[int] = None
    dispatch_valid: bool = False


def validate_match_dispatch(
    server_ip_port: Any,
    udp_key: Any,
    match_code: Any,
    match_id: Any,
) -> Tuple[bool, str]:
    """Verify that a 0x0e sub_action=16 dispatch contains valid UDP handoff parameters."""
    if not isinstance(server_ip_port, str) or ":" not in server_ip_port:
        return False, f"invalid server_ip_port={server_ip_port!r}"
    host, port_s = server_ip_port.rsplit(":", 1)
    if not host.strip():
        return False, "empty server host"
    try:
        port = int(port_s)
        if not (1 <= port <= 65535):
            return False, f"out-of-range port {port}"
    except ValueError:
        return False, f"non-numeric port {port_s!r}"

    if not isinstance(udp_key, str) or len(udp_key) not in (32, 64):
        return False, f"invalid udp_key length ({len(str(udp_key or ''))})"
    try:
        bytes.fromhex(udp_key)
    except ValueError:
        return False, "udp_key is not valid hex"

    if not isinstance(match_code, str) or len(match_code.strip()) != 5:
        return False, f"invalid match_code={match_code!r}"
    digits = [ch for ch in match_code.strip()]
    if sorted(digits) != ["0", "1", "2", "3", "4"]:
        return False, f"match_code must be permutation of 0..4, got {match_code!r}"

    if not isinstance(match_id, int) or match_id <= 0:
        return False, f"invalid match_id={match_id!r}"

    return True, "ok"


@dataclass
class MatchmakingStateMachine:
    """
    Deterministic Craftland / Free Fire matchmaking state machine grounded in CMF.pcapng.
    Prevents false-positive MATCH FOUND logs on 0x03 profile syncs and prevents
    duplicate 0x0e search requests while a room is prepared, counting down, or active.
    """

    account_id: Optional[int] = None
    expected_map_code: str = ""
    expected_map_name: str = ""
    state: str = STATE_DISCONNECTED
    catalog_synced: bool = False
    modes_synced: bool = False
    room_id: Optional[int] = None
    match_id: Optional[int] = None
    mode_id: Optional[int] = None
    queue_id: Optional[int] = None
    map_code: Optional[str] = None
    map_name: Optional[str] = None
    opponent_name: Optional[str] = None
    countdown: Optional[int] = None
    last_error: Optional[str] = None
    last_search_sent_at: float = 0.0
    last_queue_ack_at: float = 0.0
    dispatched_match_ids: List[int] = field(default_factory=list)

    def mark_connected(self) -> None:
        self.state = STATE_CONNECTED
        self.last_error = None
        self.room_id = None
        self.match_id = None
        self.countdown = None

    def mark_searching(self, now: Optional[float] = None) -> None:
        self.state = STATE_SEARCHING
        self.last_error = None
        self.last_search_sent_at = time.monotonic() if now is None else now
        self.last_queue_ack_at = 0.0

    def mark_queued(self, now: Optional[float] = None) -> None:
        self.state = STATE_QUEUED
        self.last_queue_ack_at = time.monotonic() if now is None else now

    def mark_in_match(self) -> None:
        self.state = STATE_IN_MATCH

    def mark_match_finished(self) -> None:
        self.state = STATE_CONNECTED
        self.room_id = None
        self.countdown = None

    def can_send_search(self, now: float, interval_sec: float = 0.0) -> bool:
        """
        Return True ONLY when idle/cancelled/rejected — NEVER resend non-idempotent 0x0e
        while already awaiting ACK (SEARCHING), queued (QUEUED), or preparing a match.
        """
        if self.state in (
            STATE_SEARCHING,
            STATE_QUEUED,
            STATE_ROOM_PREPARED,
            STATE_COUNTDOWN,
            STATE_MATCH_DISPATCHED,
            STATE_IN_MATCH,
            STATE_UNSUPPORTED_SERVER,
        ):
            return False
        if self.state in (STATE_CONNECTED, STATE_QUEUE_REJECTED, STATE_QUEUE_CANCELLED):
            return True
        return False

    def is_ack_timed_out(self, now: float, ack_timeout_sec: float) -> bool:
        return (
            self.state == STATE_SEARCHING
            and self.last_search_sent_at > 0
            and (now - self.last_search_sent_at) >= ack_timeout_sec
        )

    def is_search_timed_out(self, now: float, timeout_sec: float) -> bool:
        if self.state == STATE_SEARCHING:
            return self.last_search_sent_at > 0 and (now - self.last_search_sent_at) >= timeout_sec
        if self.state == STATE_QUEUED:
            ref = self.last_queue_ack_at or self.last_search_sent_at
            return ref > 0 and (now - ref) >= timeout_sec
        return False

    def on_frame(self, frame: Dict[str, Any]) -> Optional[MatchmakingResult]:
        """Interpret one decoded S->C frame and advance state deterministically."""
        cmd = frame.get("cmd")
        if frame.get("is_pong"):
            return MatchmakingResult(
                state=self.state,
                event="PONG",
                message=f"Gateway keepalive PONG ({frame.get('length', 0)}B)",
            )
        if cmd in (CMD_KEEPALIVE, 0xA3, 0xAA, 0xB5, 0xC3, 0xDE, 0xF7):
            return MatchmakingResult(
                state=self.state,
                event="PONG",
                message=f"Gateway heartbeat frame cmd=0x{int(cmd):02x} ({frame.get('length', 0)}B)",
            )

        pb = frame.get("pb")
        if not isinstance(pb, dict):
            return MatchmakingResult(
                state=self.state,
                event="DECODE_FAILED",
                message=f"Failed to parse protobuf frame (cmd=0x{int(cmd or 0):02x}, len={frame.get('length', 0)}B)",
            )

        sub4 = pb_get(pb, 4)
        body = pb_get(pb, 5)

        # 0x03: Playable modes schedule & profile (NOT a match found packet!)
        if cmd == CMD_PLAYER_PROFILE:
            status_code = pb_get(pb, 3)
            if isinstance(status_code, int) and status_code != 0:
                return MatchmakingResult(
                    state=self.state,
                    event="PROFILE_REJECTED",
                    message=f"0x03 profile/action rejected (status_code={status_code})",
                    status_code=status_code,
                )
            self.modes_synced = True
            return MatchmakingResult(
                state=self.state,
                event="MODES_SCHEDULE_SYNC",
                message=f"Playable modes & profile sync received (sub={sub4}, len={frame.get('length', 0)}B)",
            )

        # 0x1D: MRPC module archive / RPC
        if cmd == CMD_LOBBY_RPC:
            return MatchmakingResult(
                state=self.state,
                event="LOBBY_RPC_SYNC",
                message=f"Lobby RPC sync (sub={sub4}, len={frame.get('length', 0)}B)",
            )

        # 0x25 / 0x08 / 0x0D / 0x27 / 0x12: OB56 post-match & lobby state syncs
        if cmd == CMD_ROOM_CREATION:
            return MatchmakingResult(
                state=self.state,
                event="ROOM_STATE_SYNC",
                message=f"Room creation/state sync (0x25 sub={sub4}, len={frame.get('length', 0)}B)",
            )
        if cmd == CMD_SOCIAL_SYNC:
            return MatchmakingResult(
                state=self.state,
                event="SOCIAL_SYNC",
                message=f"Social/reward unlock sync (0x08 sub={sub4}, len={frame.get('length', 0)}B)",
            )
        if cmd == CMD_LOBBY_RECONNECT:
            return MatchmakingResult(
                state=self.state,
                event="LOBBY_RECONNECT_SYNC",
                message=f"Lobby reconnect sync (0x0d sub={sub4}, len={frame.get('length', 0)}B)",
            )
        if cmd == CMD_SETTINGS_SYNC:
            return MatchmakingResult(
                state=self.state,
                event="SETTINGS_SYNC",
                message=f"Settings/guild sync (0x27 sub={sub4}, len={frame.get('length', 0)}B)",
            )
        if cmd == CMD_CHAT_CHANNEL:
            return MatchmakingResult(
                state=self.state,
                event="CHAT_CHANNEL_SYNC",
                message=f"Chat channel update (0x12 sub={sub4}, len={frame.get('length', 0)}B)",
            )
        if cmd == 0x11:
            return MatchmakingResult(
                state=self.state,
                event="LOBBY_RPC_SYNC",
                message=f"Lobby inventory/config sync (0x11 sub={sub4}, len={frame.get('length', 0)}B)",
            )

        # 0x0F: Queue cancel / exit
        if cmd == CMD_MATCHMAKING_CANCEL:
            status_code = pb_get(pb, 3)
            if isinstance(status_code, int) and status_code != 0:
                return MatchmakingResult(
                    state=self.state,
                    event="QUEUE_CANCEL_REJECTED",
                    message=f"Queue cancel returned status_code={status_code}",
                    status_code=status_code,
                )
            if sub4 == 1:
                self.state = STATE_QUEUE_CANCELLED
                self.room_id = None
                self.countdown = None
                return MatchmakingResult(
                    state=self.state,
                    event="QUEUE_CANCELLED",
                    message="Matchmaking queue exited / cancelled by server (0x0f sub=1)",
                )
            return MatchmakingResult(
                state=self.state,
                event="UNSUPPORTED_RESPONSE",
                message=f"Unhandled 0x0f sub={sub4} (len={frame.get('length', 0)}B)",
            )

        # 0x0B: Room config / auth kick / post-match level & EXP sync
        if cmd == CMD_ROOM_CONFIG_SYNC:
            if sub4 == 11:
                return MatchmakingResult(
                    state=self.state,
                    event="SESSION_KICKED",
                    message="Gateway rejected session or flagged account (0x0b sub=11)",
                    status_code=11,
                )
            if isinstance(body, dict) and sub4 == 4:
                lvl = pb_get(body, 2)
                exp = pb_get(body, 4)
                if isinstance(exp, int):
                    return MatchmakingResult(
                        state=self.state,
                        event="EXP_SYNC",
                        message=f"Post-match EXP sync (0x0b sub=4): level={lvl}, exp={exp}",
                        level=lvl if isinstance(lvl, int) else None,
                        exp=exp,
                    )
            return None

        # 0x04: Post-match account summary & gained EXP
        if cmd == CMD_MATCH_RESULT and isinstance(body, dict):
            lvl = pb_get(body, 7, 6)
            exp = pb_get(body, 7, 8)
            gained = pb_get(body, 7, 109, 7)
            match_id = pb_get(body, 2) or pb_get(body, 8, 177)
            mode_id = pb_get(body, 8, 38)
            queue_id = pb_get(body, 8, 37)
            map_name = pb_get(body, 8, 132, 7) or pb_get(body, 8, 147)
            if isinstance(exp, int) or isinstance(gained, int):
                return MatchmakingResult(
                    state=self.state,
                    event="POST_MATCH_RESULT",
                    message=(
                        f"Post-match summary (0x04 sub={sub4}): level={lvl}, exp={exp}, "
                        f"gained={gained}, match_id={match_id}"
                    ),
                    match_id=match_id if isinstance(match_id, int) else None,
                    mode_id=mode_id if isinstance(mode_id, int) else None,
                    queue_id=queue_id if isinstance(queue_id, int) else None,
                    map_name=map_name if isinstance(map_name, str) else None,
                    level=lvl if isinstance(lvl, int) else None,
                    exp=exp if isinstance(exp, int) else None,
                    gained_exp=gained if isinstance(gained, int) else None,
                )
            return None

        # 0x0E: Craftland / Matchmaking / Mode Dispatch
        if cmd == CMD_MATCHMAKING:
            status_code = pb_get(pb, 3)
            if isinstance(status_code, int) and status_code != 0:
                if status_code == 10:
                    self.state = STATE_QUEUE_REJECTED
                    self.last_error = "Server rejected queue (status_code=10: lobby mode not selected)"
                elif status_code == 47:
                    self.state = STATE_QUEUE_REJECTED
                    self.last_error = "Server rejected queue (status_code=47: match/room already active)"
                elif status_code == 64:
                    self.state = STATE_QUEUE_REJECTED
                    self.last_error = "Server rejected Workshop search (status_code=64: cooldown or entry unavailable)"
                else:
                    self.state = STATE_QUEUE_REJECTED
                    self.last_error = f"Matchmaking rejected by server (status_code={status_code})"
                return MatchmakingResult(
                    state=self.state,
                    event="QUEUE_REJECTED",
                    message=self.last_error,
                    status_code=status_code,
                )

            if sub4 == 1:
                notice = pb_get(body, 2) if isinstance(body, dict) else None
                self.mark_queued()
                suffix = f" | notice_field5_2={notice}" if isinstance(notice, int) else ""
                return MatchmakingResult(
                    state=self.state,
                    event="QUEUE_JOINED",
                    message=f"Matchmaking queue entered (0x0e sub=1){suffix}",
                    status_code=notice if isinstance(notice, int) else None,
                )

            if sub4 == 32:
                self.catalog_synced = True
                return MatchmakingResult(
                    state=self.state,
                    event="ROOM_CATALOG_SYNC",
                    message=f"Room modes & rules catalog synced (0x0e sub=32, {frame.get('length', 0)}B)",
                )

            if sub4 == 2 and isinstance(body, dict):
                room_id = pb_get(body, 1)
                mode_id = pb_get(body, 4)
                queue_id = pb_get(body, 5)
                match_id = pb_get(body, 31)
                map_name = pb_get(body, 27, 2)
                map_code = pb_get(body, 27, 9) or pb_get(body, 27, 48)
                opponent = pb_get(body, 27, 10)

                if self.state not in (STATE_MATCH_DISPATCHED, STATE_IN_MATCH):
                    self.state = STATE_ROOM_PREPARED
                self.room_id = room_id if isinstance(room_id, int) else self.room_id
                self.mode_id = mode_id if isinstance(mode_id, int) else self.mode_id
                self.queue_id = queue_id if isinstance(queue_id, int) else self.queue_id
                self.match_id = match_id if isinstance(match_id, int) else self.match_id
                self.map_code = map_code if isinstance(map_code, str) else self.map_code
                self.map_name = map_name if isinstance(map_name, str) else self.map_name
                self.opponent_name = opponent if isinstance(opponent, str) else None

                mismatch_note = ""
                if self.expected_map_code and self.map_code and self.map_code != self.expected_map_code:
                    mismatch_note = f" [MAP MISMATCH: expected={self.expected_map_code}, got={self.map_code}]"
                elif self.expected_map_name and self.map_name and self.map_name != self.expected_map_name:
                    mismatch_note = f" [MAP MISMATCH: expected={self.expected_map_name!r}, got={self.map_name!r}]"

                return MatchmakingResult(
                    state=self.state,
                    event="ROOM_PREPARED",
                    message=(
                        f"Room prepared (0x0e sub=2): room={self.room_id}, mode={self.mode_id}, "
                        f"queue={self.queue_id}, map={self.map_name!r} ({self.map_code}), "
                        f"opponent={self.opponent_name!r}{mismatch_note}"
                    ),
                    room_id=self.room_id,
                    match_id=self.match_id,
                    mode_id=self.mode_id,
                    queue_id=self.queue_id,
                    map_code=self.map_code,
                    map_name=self.map_name,
                    opponent_name=self.opponent_name,
                )

            if sub4 == 17 and isinstance(body, dict):
                room_id = pb_get(body, 1)
                countdown = pb_get(body, 2)
                if self.state not in (STATE_MATCH_DISPATCHED, STATE_IN_MATCH):
                    self.state = STATE_COUNTDOWN
                if isinstance(room_id, int):
                    self.room_id = room_id
                self.countdown = countdown if isinstance(countdown, int) else None
                return MatchmakingResult(
                    state=self.state,
                    event="COUNTDOWN",
                    message=f"Matchmaking countdown tick (0x0e sub=17): room={self.room_id}, t={self.countdown}",
                    room_id=self.room_id,
                    countdown=self.countdown,
                )

            if sub4 == 8 and isinstance(body, dict):
                return MatchmakingResult(
                    state=self.state,
                    event="ROOM_PLAYER_SYNC",
                    message=f"Room player state sync (0x0e sub=8)",
                    room_id=self.room_id,
                )

            if sub4 == 25:
                return MatchmakingResult(
                    state=self.state,
                    event="ROOM_PLAYER_SYNC",
                    message=f"Craftland map/room metadata sync (0x0e sub=25, len={frame.get('length', 0)}B)",
                    room_id=self.room_id,
                )

            if sub4 == 16 and isinstance(body, dict):
                match_id = pb_get(body, 1)
                server_ip_port = pb_get(body, 2)
                udp_key = pb_get(body, 3)
                legacy_token = pb_get(body, 4)
                mode_id = pb_get(body, 6)
                queue_id = pb_get(body, 7)
                map_code = pb_get(body, 19) or pb_get(body, 52)
                map_name = pb_get(body, 20)
                match_code = pb_get(body, 42)

                valid, reason = validate_match_dispatch(server_ip_port, udp_key, match_code, match_id)
                if not valid:
                    self.last_error = f"Invalid match dispatch (0x0e sub=16): {reason}"
                    return MatchmakingResult(
                        state=self.state,
                        event="INVALID_DISPATCH",
                        message=self.last_error,
                        dispatch_valid=False,
                    )

                self.match_id = match_id
                if isinstance(mode_id, int):
                    self.mode_id = mode_id
                if isinstance(queue_id, int):
                    self.queue_id = queue_id
                if isinstance(map_code, str):
                    self.map_code = map_code
                if isinstance(map_name, str):
                    self.map_name = map_name

                if match_id in self.dispatched_match_ids:
                    return MatchmakingResult(
                        state=self.state,
                        event="DUPLICATE_DISPATCH",
                        message=f"Ignoring duplicate dispatch for match_id={match_id}",
                        match_id=match_id,
                        dispatch_valid=False,
                    )

                self.dispatched_match_ids.append(match_id)
                if len(self.dispatched_match_ids) > 20:
                    self.dispatched_match_ids.pop(0)
                self.state = STATE_MATCH_DISPATCHED

                return MatchmakingResult(
                    state=self.state,
                    event="MATCH_DISPATCHED",
                    message=(
                        f"Match dispatched (0x0e sub=16): match_id={match_id}, server={server_ip_port}, "
                        f"mode={self.mode_id}, queue={self.queue_id}, map={self.map_name!r}, code={match_code}"
                    ),
                    room_id=self.room_id,
                    match_id=match_id,
                    server_ip_port=server_ip_port,
                    udp_key=udp_key,
                    match_code=match_code,
                    mode_id=self.mode_id,
                    queue_id=self.queue_id,
                    map_code=self.map_code,
                    map_name=self.map_name,
                    legacy_token=legacy_token if isinstance(legacy_token, str) else "",
                    dispatch_valid=True,
                )

            return MatchmakingResult(
                state=self.state,
                event="UNSUPPORTED_RESPONSE",
                message=f"Unhandled 0x0e sub={sub4} (len={frame.get('length', 0)}B)",
                status_code=status_code if isinstance(status_code, int) else None,
            )

        # 0x28: Security telemetry challenge / anticheat ACK
        if cmd in (CMD_TELEMETRY, 0x28):
            if sub4 == 6:
                return MatchmakingResult(
                    state=self.state,
                    event="TELEMETRY_ACK",
                    message=f"Server telemetry ACK received (cmd=0x28 sub=6, len={frame.get('length', 0)}B)",
                )
            return MatchmakingResult(
                state=self.state,
                event="SECURITY_CHALLENGE",
                message=f"Server anticheat challenge received (cmd=0x28 sub={sub4}, len={frame.get('length', 0)}B)",
            )

        return MatchmakingResult(
            state=self.state,
            event="UNSUPPORTED_RESPONSE",
            message=f"Unhandled lobby frame cmd=0x{int(cmd or 0):02x} sub={sub4} (len={frame.get('length', 0)}B)",
        )


# ==================== UDP RUDP CODEC & 68-FIELD JOIN STRUCT ====================

_RUDP_JOIN_STR_FIELDS = {18, 27, 28, 29, 35, 37, 38, 46, 56, 66, 67, 68}


def build_rudp_ugc_res_sync(stage: int, account_id: int, match_id: int) -> bytes:
    """
    Build RUDP_SYNC_UGC_RES_DOWNLOAD_CLIENT_STATE_REQ (cmd=3043) body.
    Verified byte-for-byte against CMF.pcapng #6353 (stage=1) and #6357 (stage=2).
    """
    return bytes([int(stage) & 0xFF]) + encode_varint(int(account_id)) + encode_varint(int(match_id))


def build_rudp_join_match_post(
    account_id: int,
    match_id: int,
    mode_id: int = CRAFTLAND_MODE_ID,
    queue_id: int = CRAFTLAND_QUEUE_ID,
    region: str = "BD",
    client_version: str = DEFAULT_CLIENT_VERSION,
    client_version_code: str = DEFAULT_CLIENT_VERSION_CODE,
    relay_addrs: str = DEFAULT_RELAY_ADDRS,
    map_code: str = "",
    map_name: str = "",
    server_ip: str = "0.0.0.0",
    access_token: str = "",
    legacy_token: str = "",
    nickname: str = "",
    avatar_id: int = DEFAULT_AVATAR_ID,
    session_nonce_64: Optional[int] = None,
    include_legacy_field_68: bool = False,
    field_overrides: Optional[Dict[int, Any]] = None,
) -> bytes:
    """
    Serialize the OB56 67-field RUDP_JOIN_MATCH_POST (cmd=448) sequential binary payload.
    Verified against live OB56 BD capture (CF OB56.pcapng pkts 1717, 3645, 4983).
    """
    clean_ip = str(server_ip or "0.0.0.0").split(":")[0]
    nonce_val = (
        int(session_nonce_64)
        if session_nonce_64 is not None
        else random.randint(1200000000000000000, 1399999999999999999)
    )
    nick_str = str(nickname or "").strip()
    values: Dict[int, Any] = {
        1: int(account_id),
        2: int(match_id),
        3: 1,
        4: int(queue_id),
        5: int(match_id),
        6: int(mode_id),
        7: 0,
        8: 1001,
        9: int(avatar_id),
        10: 0,
        11: 1,
        12: 0,
        13: 1,
        14: 2,
        15: 3,
        16: 1,
        17: 1,
        18: str(region or "BD"),
        19: 0,
        20: 1,
        21: 3,
        22: 0,
        23: 1,
        24: 0,
        25: 0,
        26: 4,
        27: str(client_version or DEFAULT_CLIENT_VERSION),
        28: str(client_version_code or DEFAULT_CLIENT_VERSION_CODE),
        29: str(relay_addrs or ""),
        30: 0,
        31: 0,
        32: 3,
        33: 0,
        34: int(account_id) if nick_str else 0,
        35: nick_str,
        36: 0,
        37: str(map_code or ""),
        38: str(map_name or ""),
        39: 0,
        40: 0,
        41: 0,
        42: 0,
        43: 0,
        44: 0,
        45: 0,
        46: "",
        47: 0,
        48: 0,
        49: 1,
        50: 0,
        51: 0,
        52: 814,
        53: 0,
        54: 0,
        55: 0,
        56: "",
        57: 0,
        58: 0,
        59: 0,
        60: 0,
        61: 12,
        62: 0,
        63: nonce_val,
        64: 2,
        65: 0,
        66: clean_ip,
        67: str(access_token or ""),
    }
    max_field = 67
    if include_legacy_field_68 or (field_overrides and 68 in field_overrides):
        values[68] = str(legacy_token or "")
        max_field = 68
    if field_overrides:
        for fk, fv in field_overrides.items():
            values[int(fk)] = fv

    out = bytearray()
    for idx in range(1, max_field + 1):
        val = values[idx]
        if idx in _RUDP_JOIN_STR_FIELDS:
            raw = str(val).encode("utf-8")
            out.extend(encode_zigzag_length(len(raw)))
            out.extend(raw)
        else:
            out.extend(encode_varint(int(val)))
    return bytes(out)


def build_rudp_quit_feedback_packet(
    order_id: int,
    ru_layout: List[int],
    key: bytes,
    feedback_id: int = 1,
    msg_key: int = 0x63,
) -> bytes:
    """Build RUDP_C2S_QuitFeedbackSelected (cmd=771) sent right before quitting a match."""
    body = encode_protobuf_fields({1: int(feedback_id)})
    return build_rudp_packet_sync(
        msg_key, ru_layout, 2, CMD_RUDP_QUIT_FEEDBACK, order_id, 1, body, key
    )


def build_rudp_player_quit_req_packet(
    order_id: int,
    ru_layout: List[int],
    key: bytes,
    reason: int = 1,
    msg_key: int = 0x5E,
) -> bytes:
    """Build RUDP_PLAYER_QUIT_REQ (cmd=191) to request clean match exit."""
    body = encode_protobuf_fields({1: int(reason)})
    return build_rudp_packet_sync(
        msg_key, ru_layout, 2, CMD_RUDP_PLAYER_QUIT_REQ, order_id, 1, body, key
    )


def build_rudp_raw_body_packet(
    order_id: int,
    ru_layout: List[int],
    cmd: int,
    raw_body: bytes,
    key: bytes,
    msg_key: int = 0x5E,
    send_option: int = 2,
    flags: int = 1,
) -> bytes:
    """Wrap a pre-encrypted gameplay RUDP body (e.g. session-keyed cmd=191) with match RUDP header and CRC7."""
    return build_rudp_packet_sync(
        msg_key, ru_layout, send_option, cmd, order_id, flags, bytes(raw_body), key, encrypted=False
    )


def build_rudp_ack_packet(next_order_id: int, nr_layout: List[int], key: bytes, msg_key: int = 0x68) -> bytes:
    """Build nonRUDP cumulative UDP_ACK (cmd=2) packet matching real client capture."""
    content = struct.pack("<H", int(next_order_id) & 0xFFFF)
    return build_rudp_packet_sync(msg_key, nr_layout, 0, 2, None, 1, content, key, encrypted=True)


def build_udp_sync_time_packet(tick_val: int, nr_layout: List[int], key: bytes, msg_key: int = 0x62) -> bytes:
    """Build nonRUDP UDP_SYNC_SERVER_TIME (cmd=2000) unencrypted packet."""
    content = encode_varint(max(0, int(tick_val)))
    return build_rudp_packet_sync(msg_key, nr_layout, 0, 2000, None, 0, content, key, encrypted=False)


def decode_rudp_join_match_post(data: bytes) -> Dict[str, Any]:
    """Decode the 67-field OB56 (or 68-field legacy) RUDP_JOIN_MATCH_POST (cmd=448) binary payload."""
    out: Dict[str, Any] = {}
    offset = 0
    for idx in range(1, 69):
        if idx == 68 and offset == len(data):
            break
        val, offset = decode_varint(data, offset)
        if val is None:
            raise ValueError(f"Unexpected EOF decoding RUDP_JOIN_MATCH_POST field {idx}")
        if idx in _RUDP_JOIN_STR_FIELDS:
            slen = val >> 1
            if offset + slen > len(data):
                raise ValueError(f"Truncated string at RUDP_JOIN_MATCH_POST field {idx}")
            out[str(idx)] = data[offset:offset + slen].decode("utf-8", errors="replace")
            offset += slen
        else:
            out[str(idx)] = val
    if offset != len(data):
        raise ValueError(f"Trailing {len(data) - offset} bytes in RUDP_JOIN_MATCH_POST")
    return out


# ==================== TEA-CBC / CRC7 / RUDP PACKET CODEC ====================

def tea_enc_sync(v0: int, v1: int, k0: int, k1: int, k2: int, k3: int) -> Tuple[int, int]:
    s = 0
    for _ in range(_TEA_ROUNDS):
        s = (s + _TEA_DELTA) & 0xFFFFFFFF
        v0 = (v0 + (((((v1 << 4) & 0xFFFFFFFF) + k0) & 0xFFFFFFFF) ^
                    ((v1 + s) & 0xFFFFFFFF) ^
                    (((v1 >> 5) + k1) & 0xFFFFFFFF))) & 0xFFFFFFFF
        v1 = (v1 + (((((v0 << 4) & 0xFFFFFFFF) + k2) & 0xFFFFFFFF) ^
                    ((v0 + s) & 0xFFFFFFFF) ^
                    (((v0 >> 5) + k3) & 0xFFFFFFFF))) & 0xFFFFFFFF
    return v0, v1


def tea_dec_sync(v0: int, v1: int, k0: int, k1: int, k2: int, k3: int) -> Tuple[int, int]:
    s = (_TEA_DELTA * _TEA_ROUNDS) & 0xFFFFFFFF
    for _ in range(_TEA_ROUNDS):
        v1 = (v1 - (((((v0 << 4) & 0xFFFFFFFF) + k2) & 0xFFFFFFFF) ^
                    ((v0 + s) & 0xFFFFFFFF) ^
                    (((v0 >> 5) + k3) & 0xFFFFFFFF))) & 0xFFFFFFFF
        v0 = (v0 - (((((v1 << 4) & 0xFFFFFFFF) + k0) & 0xFFFFFFFF) ^
                    ((v1 + s) & 0xFFFFFFFF) ^
                    (((v1 >> 5) + k1) & 0xFFFFFFFF))) & 0xFFFFFFFF
        s = (s - _TEA_DELTA) & 0xFFFFFFFF
    return v0, v1


def tea_cbc_encrypt_sync(padded: bytes, key_bytes: bytes) -> bytes:
    k0, k1, k2, k3 = (struct.unpack_from("<I", key_bytes, o)[0] for o in (0, 4, 8, 12))
    out = bytearray(len(padded))
    prev_cipher = bytearray(8)
    prev_intermediate = bytearray(8)
    for i in range(0, len(padded), 8):
        xored = bytearray(padded[i + j] ^ prev_cipher[j] for j in range(8))
        e0, e1 = tea_enc_sync(
            struct.unpack_from("<I", xored, 0)[0],
            struct.unpack_from("<I", xored, 4)[0],
            k0, k1, k2, k3,
        )
        enc = struct.pack("<II", e0, e1)
        for j in range(8):
            out[i + j] = enc[j] ^ prev_intermediate[j]
        prev_cipher[:] = out[i:i + 8]
        prev_intermediate[:] = xored
    return bytes(out)


def tea_cbc_decrypt_sync(body: bytes, key_bytes: bytes) -> bytes:
    k0, k1, k2, k3 = (struct.unpack_from("<I", key_bytes, o)[0] for o in (0, 4, 8, 12))
    out = bytearray(len(body))
    prev_intermediate = bytearray(8)
    prev_cipher = bytearray(8)
    for i in range(0, len(body), 8):
        xored = bytearray(body[i + j] ^ prev_intermediate[j] for j in range(8))
        d0, d1 = tea_dec_sync(
            struct.unpack_from("<I", xored, 0)[0],
            struct.unpack_from("<I", xored, 4)[0],
            k0, k1, k2, k3,
        )
        dec = struct.pack("<II", d0, d1)
        for j in range(8):
            out[i + j] = dec[j] ^ prev_cipher[j]
        prev_cipher[:] = body[i:i + 8]
        prev_intermediate[:] = dec
    return bytes(out)


def oicq_pad_sync(content: bytes) -> bytes:
    pad_len = (8 - (len(content) + 10) % 8) % 8
    return bytes([pad_len, 0, 0]) + (b"\x00" * pad_len) + content + (b"\x00" * 7)


def oicq_unpad_sync(padded: bytes) -> Optional[bytes]:
    if not padded or len(padded) < 8:
        return None
    if not all(padded[-1 - i] == 0 for i in range(7)):
        return None
    pad_len = padded[0] & 0x07
    start = 3 + pad_len
    end = len(padded) - 7
    return padded[start:end] if start <= end else None


def crc7_buff_sync(crc: int, buf: bytes) -> int:
    c = crc & 0x7F
    for b in buf:
        c = CRC7_TABLE[((2 * (c & 0xFF)) ^ (b & 0xFF)) & 0xFF] & 0x7F
    return c & 0x7F


def layouts_from_mask_sync(mask: str) -> Tuple[List[int], List[int]]:
    ru = [int(ch) for ch in str(mask).strip()]
    nr = [c for c in ru if c != 2]
    return ru, nr


def encode_rudp_header_sync(
    layout: List[int],
    send_option: int,
    cmd: int,
    order_id: Optional[int],
    flags: int,
    length: int,
    k: int,
    v80: int,
) -> bytes:
    out = bytearray()
    for code in layout:
        value = {0: send_option, 1: cmd, 2: order_id, 3: flags, 4: length}[code]
        if value is None:
            value = 0
        if _RUDP_FIELD_SIZES[code] == 1:
            out.append((value & 0xFF) ^ k)
        else:
            v = ((value & 0xFFFF) ^ v80) & 0xFFFF
            out.append(v & 0xFF)
            out.append((v >> 8) & 0xFF)
    return bytes(out)


def build_rudp_packet_sync(
    msg_key: int,
    layout: List[int],
    send_option: int,
    cmd: int,
    order_id: Optional[int],
    flags: int,
    content: bytes,
    key: bytes,
    encrypted: bool = True,
    extra_hdr: bytes = b"",
) -> bytes:
    k = key[0]
    v80 = ((k << 8) | k) & 0xFFFF
    body = tea_cbc_encrypt_sync(oicq_pad_sync(content), key) if encrypted else content
    hdr = bytearray([msg_key & 0xFF, 0])
    hdr.extend(encode_rudp_header_sync(layout, send_option, cmd, order_id, flags, len(body), k, v80))
    if extra_hdr:
        hdr.extend(bytes(b ^ k for b in extra_hdr))
    packet = bytearray(hdr) + body
    packet[1] = crc7_buff_sync(0, bytes(packet[2:])) & 0x7F
    return bytes(packet)


def try_rudp_header_sync(buf: bytes, layout: List[int], k: int, v80: int) -> Optional[Dict[str, Any]]:
    off = 2
    out: Dict[str, Any] = {}
    for code in layout:
        size = _RUDP_FIELD_SIZES[code]
        if off + size > len(buf):
            return None
        if size == 1:
            out[_RUDP_FIELD_NAMES[code]] = buf[off] ^ k
        else:
            out[_RUDP_FIELD_NAMES[code]] = ((buf[off] | (buf[off + 1] << 8)) ^ v80) & 0xFFFF
        off += size
    out["headerLen"] = off
    return out


def decode_rudp_packet_sync(packet: Any, key: bytes, mask: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    Decode Free Fire UDP/RUDP match packet.
    Supports both base RUDP/nonRUDP headers and flags&4 (+3 byte extended header)
    observed in CMF.pcapng. Returns validated CRC7 header frames even when
    inner gameplay ciphertext does not use handshake OICQ zero-padding.
    """
    data = bytes(packet) if isinstance(packet, (bytes, bytearray)) else bytes.fromhex(packet)
    if len(data) < 8:
        return None
    k = key[0]
    v80 = ((k << 8) | k) & 0xFFFF
    crc_ok = (data[1] & 0x7F) == crc7_buff_sync(0, data[2:])

    if mask:
        ru, nr = layouts_from_mask_sync(mask)
        layouts = [("RUDP", ru), ("nonRUDP", nr)]
    else:
        layouts = [("RUDP", list(p)) for p in itertools.permutations([0, 1, 2, 3, 4])]
        layouts += [("nonRUDP", list(p)) for p in itertools.permutations([0, 1, 3, 4])]

    candidates: List[Dict[str, Any]] = []
    for kind, layout in layouts:
        f = try_rudp_header_sync(data, layout, k, v80)
        if not f:
            continue
        if f["flags"] > 7 or f["sendOption"] > 7:
            continue

        hdr_len = f["headerLen"]
        extra_hdr = b""
        if f["length"] == len(data) - hdr_len:
            pass
        elif (f["flags"] & 4) and f["length"] == len(data) - (hdr_len + 3):
            extra_hdr = bytes(b ^ k for b in data[hdr_len:hdr_len + 3])
            hdr_len += 3
        else:
            continue

        body = data[hdr_len:hdr_len + f["length"]]
        content: Optional[bytes] = None
        padded: Optional[bytes] = None
        unpad_ok = True

        if f["flags"] & 1:
            if len(body) < 8 or len(body) % 8 != 0:
                continue
            padded = tea_cbc_decrypt_sync(body, key)
            content = oicq_unpad_sync(padded)
            if content is None:
                unpad_ok = False
                if not crc_ok:
                    continue
        else:
            content = body

        score = (4 if crc_ok else 0) + (2 if unpad_ok else 0) + (1 if kind == "RUDP" else 0)
        candidates.append({
            "kind": kind,
            "layout": layout,
            "headerLen": hdr_len,
            "extraHdr": extra_hdr,
            "msgKey": data[0],
            "cmd": f["cmd"],
            "cmdName": MESSAGE_ID_TO_NAME.get(f["cmd"], f"UNKNOWN_{f['cmd']}"),
            "flags": f["flags"],
            "sendOption": f["sendOption"],
            "orderId": f.get("orderId"),
            "length": f["length"],
            "content": content,
            "rawBody": body,
            "unpadOk": unpad_ok,
            "crcOk": crc_ok,
            "padded": padded,
            "score": score,
            "total": len(data),
        })

    if not candidates:
        return None
    candidates.sort(key=lambda c: c["score"], reverse=True)
    return candidates[0]
