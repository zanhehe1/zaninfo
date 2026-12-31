import requests, json, base64, time, struct, datetime, re, uuid, random
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from protobuf_decoder.protobuf_decoder import Parser
from typing import Dict, Any, Optional, Tuple, Union, TypedDict, List
from dataclasses import dataclass
from enum import IntEnum
import hashlib
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


class ProtoBuf:
    def __init__(self, data):
        self.data = data

    def varint(self, buffer: bytes, pos: int = 0) -> Tuple[int, int]:
        result, shift = 0, 0
        while shift < 64 and pos < len(buffer):
            byte = buffer[pos]
            pos += 1
            result |= (byte & 0x7F) << shift
            if not (byte & 0x80):
                return result, pos
            shift += 7
        return result, pos

    def repeated(self, data: bytes) -> List[int]:
        pos, out = 0, []
        while pos < len(data):
            val, pos = self.varint(data, pos)
            out.append(val)
        return out

    def string(self, buffer: bytes, pos: int) -> Tuple[str, int]:
        length, pos = self.varint(buffer, pos)
        newpos = min(pos + length, len(buffer))
        value = buffer[pos:newpos]
        try:
            value = value.decode("utf-8")
        except Exception:
            pass
        return value, newpos

    def fixed32(self, buffer: bytes, pos: int) -> Tuple[int, int]:
        return (struct.unpack("<I", buffer[pos:pos + 4])[0], pos + 4) if pos + 4 <= len(buffer) else (0, pos)

    def fixed64(self, buffer: bytes, pos: int) -> Tuple[int, int]:
        return (struct.unpack("<Q", buffer[pos:pos + 8])[0], pos + 8) if pos + 8 <= len(buffer) else (0, pos)

    def parse_field(self, buffer: bytes, pos: int) -> Tuple[int, Any, int]:
        if pos >= len(buffer):
            return 0, None, pos
        key, pos = self.varint(buffer, pos)
        field_number, wire_type = key >> 3, key & 0x7
        try:
            if wire_type == 0:
                value, pos = self.varint(buffer, pos)
            elif wire_type == 1:
                value, pos = self.fixed64(buffer, pos)
            elif wire_type == 2:
                value, pos = self.string(buffer, pos)
            elif wire_type == 5:
                value, pos = self.fixed32(buffer, pos)
            else:
                return field_number, None, pos
        except (struct.error, IndexError):
            return field_number, None, pos
        return field_number, value, pos

    def protobuf(self, buffer: Optional[bytes] = None, offset: int = 0) -> Dict[str, Any]:
        if buffer is None:
            buffer = self.data
        result = {}
        while offset < len(buffer):
            field_number, value, offset = self.parse_field(buffer, offset)
            if isinstance(value, bytes) and value:
                try:
                    nested = self.protobuf(value)
                    if nested:
                        value = nested
                except Exception:
                    pass
            key = str(field_number)
            result.setdefault(key, []).append(value)
        return {k: v[0] if len(v) == 1 else v for k, v in result.items()}

    def fieldsRaw(self, buf: bytes, pos: int) -> Tuple[int, int, bytes, int, int]:
        start = pos
        key, pos = self.varint(buf, pos)
        num, wt = key >> 3, key & 0x7
        if wt == 0:
            _, end = self.varint(buf, pos)
        elif wt == 1:
            end = pos + 8
        elif wt == 2:
            length, lp = self.varint(buf, pos)
            end = lp + length
        elif wt == 5:
            end = pos + 4
        else:
            return num, wt, b'', pos, pos
        return num, wt, buf[start:end], pos, end

    def EXTRACT_FIELDS(self, fields: List[int], mode: str = "repeated") -> List:
        cur = self.data
        for depth, target in enumerate(fields):
            pos = 0
            found = False
            if depth == len(fields) - 1:
                results = []
                while pos < len(cur):
                    num, wt, raw, val_start, val_end = self.fieldsRaw(cur, pos)
                    if num == target:
                        if mode == "repeated":
                            if wt == 0:
                                val, _ = self.varint(cur, val_start)
                                results.append(val)
                            elif wt == 2:
                                _, lp = self.varint(cur, val_start)
                                packed = cur[lp:val_end]
                                results += self.repeated(packed)
                        elif mode == "bytes":
                            if wt == 2:
                                _, lp = self.varint(cur, val_start)
                                results.append(cur[lp:val_end])
                            else:
                                results.append(cur[val_start:val_end])
                    pos = val_end
                if len(results) == 0:
                    return []
                if len(results) == 1:
                    return results[0]
                return results
            else:
                while pos < len(cur):
                    num, wt, raw, val_start, val_end = self.fieldsRaw(cur, pos)
                    if num == target and wt == 2:
                        _, lp = self.varint(cur, val_start)
                        cur = cur[lp:val_end]
                        found = True
                        break
                    pos = val_end
                if not found:
                    return []
        return []


def Encrypt(value):
    value = int(value)
    result = []
    while value > 0x7F:
        result.append((value & 0x7F) | 0x80)
        value >>= 7
    result.append(value)
    return bytes(result)


def Decrypt(value):
    result, shift = 0, 0
    for byte in bytes.fromhex(value):
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            break
        shift += 7
    return result


def parse_results(parsed_results):
    result_dict = {}
    for result in parsed_results:
        if result.field not in result_dict:
            result_dict[result.field] = []
        field_data = {}
        if result.wire_type in ["varint", "string", "bytes"]:
            field_data = result.data
        elif result.wire_type == "length_delimited":
            field_data = parse_results(result.data.results)
        result_dict[result.field].append(field_data)
    return {
        key: value[0] if len(value) == 1 else value
        for key, value in result_dict.items()
    }


protobuf_dec = lambda data: json.dumps(parse_results(Parser().parse(data)), ensure_ascii=False)


def AES_CBC128(data, key, iv):
    cipher = AES.new(key, AES.MODE_CBC, iv)
    return cipher.encrypt(pad(data, 0x10))


def _scalar(v):
    while isinstance(v, (list, tuple)) and v:
        v = v[0]
    return v


def _as_bytes(v):
    v = _scalar(v)
    if v is None:
        return None
    if isinstance(v, bytes):
        return v
    if isinstance(v, bytearray):
        return bytes(v)
    if isinstance(v, str):
        return v.encode("latin-1")
    if isinstance(v, (list, tuple)):
        try:
            return bytes(v)
        except Exception:
            return None
    return None


def create_varint_field(field_number, value):
    field_header = (field_number << 3) | 0
    return Encrypt(field_header) + Encrypt(value)


def create_length_delimited_field(field_number, value):
    field_header = (field_number << 3) | 2
    encoded_value = value.encode() if isinstance(value, str) else value
    return Encrypt(field_header) + Encrypt(len(encoded_value)) + encoded_value


def pb_encode(fields):
    packet = bytearray()
    for field, value in fields.items():
        field = int(field)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    packet.extend(create_length_delimited_field(field, pb_encode(item)))
        elif isinstance(value, dict):
            nested_packet = pb_encode(value)
            packet.extend(create_length_delimited_field(field, nested_packet))
        elif isinstance(value, int):
            packet.extend(create_varint_field(field, value))
        elif isinstance(value, str) or isinstance(value, bytes):
            packet.extend(create_length_delimited_field(field, value))
    return bytes(packet)


class gayerr(Exception):
    pass


@dataclass
class account_data:
    access_token = ""
    open_id = ""
    platform = 0x4
    login_platform = 0x4
    main_active_platform = 0x4
    chat_ip = chat_port = online_ip = online_port = ""
    create_time = None
    expiry_time = None
    guild_id = None
    guild_code = None
    login_token = None
    account_id = None
    server = None
    base_url = None
    login_time = None
    key = None
    iv = None


class gringay:
    @staticmethod
    def tokendecode(token):
        if not token:
            return None
        try:
            parts = token.split(".")
            if len(parts) != 3:
                raise gayerr("Invalid token format")
            payload = parts[1]
            payload += "=" * (0x4 - len(payload) % 0x4)
            return json.loads(base64.urlsafe_b64decode(payload).decode('utf-8'))
        except (ValueError, json.JSONDecodeError):
            return None

    @staticmethod
    def format_timestamp(timestamp):
        if timestamp is None:
            return ""
        return time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(timestamp))


def storeApps(package):
    I = requests.get(f"https://play.google.com/store/apps/%s" % package)
    I = re.search(r'\[\[\["(\d+\.\d+\.\d+)"\]\]', I.text)
    if I:
        return I.group(1)
    return None


def bdversion(ver: str = None):
    try:
        if not ver:
            try:
                from google_play_scraper import app as play_store_app
                result = play_store_app('com.dts.freefireth', lang="fr", country='fr')
                ver = result['version']
            except Exception:
                ver = "1.135.3"
        r = requests.get(
            f'https://version.ggwhitehawk.com/live/ver.php?version={ver}&lang=en&device=android&channel=android&appstore=googleplay&region=ME&whitelist_version=1.3.0&whitelist_sp_version=1.0.0&device_name=google%20G011A&device_CPU=ARMv7%20VFPv3%20NEON%20VMH&device_GPU=Adreno%20(TM)%20640&device_mem=1993',
            verify=False, timeout=10
        ).json()
        data = {
            "server_url": r.get('server_url') or "https://loginbp.ppmainecoonghj.com/",
            "latest_release_version": r.get('latest_release_version') or "OB56",
            "remote_version": r.get('remote_version') or "1.135.3"
        }
        return data
    except Exception:
        return {
            "server_url": "https://loginbp.ppmainecoonghj.com/",
            "latest_release_version": "OB56",
            "remote_version": "1.135.3"
        }


GAME_VER = "1.135.3"
GAME_VER_CODE = "2019121489"
GF57 = "7428b253defc164018c604a1ebbfebdf"
GF74 = "/data/app/com.dts.freefireth-IvlePL3CBy1rVOMJGfd-wA==/lib/arm64"
GF77 = "2005116b63d621a3d42d55a46afff998|/data/app/com.dts.freefireth-IvlePL3CBy1rVOMJGfd-wA==/base.apk"
GF94 = "KqsHT60SZJ2vbUIUIKXlL1vAhOPCowY+c96F3FQ1xVV6FLAULrqvG8rcurMU2tygUYH9ae+rcUYyH9rNoJ/pdHo7KP0="
GF102 = bytes.fromhex("42501612005d5e004a570f445e07160e4a6e0f020f5d0f7d5c0f7c0b535d6d0f0262")
GF106 = "https://dl.ak.freefiremobile.com/live/ABHotUpdates/|https://core-ak.freefiremobile.com/live/ABHotUpdates/|6a424c8e961f5b2ca2bb70259b5a2685"
GF107 = "1.108e74e66cea27d2"
GF108 = bytes.fromhex(
    "47475245010101007a020000cff8833a5bee5906e5491c638e6fa114a744e3e5e131eac82310a768847fb8358a817489c1945625a1344568c754ead36f88f25313b5749eecaaaa3a81f91d6bf2efab57aec61f459261933d46ac0835f156906845d2bf0a36bc2dcbfaecd52f398451f027a960103c56929296c279bb428a2fb877d51a453853da6dae08a5cf7177ff990b78adcf8e13e4ec37ba9d6573f3fcbb33f24c455cdf062fec3ff9c2f920dbec40bd27f1703dbf258c6a335cfcc6a1da0ea6d8f1398c3c30cb71664fda515b81ea574bd5e9d17e0f4893a1fcbc9ad0397476ae29c6181d6bdaaef5139dda6120f23ba15654edbbf9b656ad8892debe8e2ca14be60c59ef8e02af8521c3fc7b6ca72be69a0124992a6149ce372031053a0de911d0b69fdab5eb3111e7bca4214ec70c770d025496730de0e0674e3a9574872596193b399aa4ac78a77ba91499bb9eddd50d5bb76b74ed9bb34ffddfad145caa8c627e09b1b9845c71a38bc4b8551d706a8bcb7906a1db46a8e28b93110e64aafe19c65fca22871b347a1bb1274ef34aa3dca5a13538039969970023565968470f021627f84062e8d6a86a527fd61e8bf0e5fe6a76a06bf338f4369ab0ebe1f1968d814ced7504ccc7fe6af86bb1eb3a2e243ededc38d72b41b414c398500d3132147b991c589cd1096b1d3d777c2cfae8076f044e1812cdfc645af4eeacaa57ebc8636ae5390c52b7206754ed5674b94cdf124878f56682cfc10b4c9c2695a74afb63a47b106ad76688cf936554d9dca3bcf20da3c5f52842dc7449c32c4323bb748753eb5839303c482e3b25471ab4f75c507354a478f1f0c6cab601d4e63653c5bc756dd5cd687d47b0825bda0b728faef36a9db60cd2e8e2dfe001a94fc5f7773117c13ca7d97ea3578ef3933ce6db8f5394665aebebd4ea34b7e009744519255da18e0e8c11cd3e54"
)


class APIClient:
    def __init__(self):
        self._data = account_data()
        self.logindata = {}
        detail_vers = bdversion()
        self.is_emulator = False
        self.language = "vn"
        self.base_url = detail_vers["server_url"]
        self.client_version = detail_vers.get("remote_version") or "1.135.3"
        self.release_version = detail_vers.get("latest_release_version") or "OB56"
        self.key = b"4>!?DMF*4U+:T$.4"
        self.iv = b"tru1*eN!tIC.b}j~"
        self.device_id = "Google|6d586c06-4a7b-4c8e-b2f1-99ac04c10d31"
        host_name = "loginbp.ppmainecoonghj.com"
        self.session = requests.Session()
        try:
            from requests.adapters import HTTPAdapter
            from urllib3.util.retry import Retry
            _retry = Retry(total=3, backoff_factor=0.5,
                           status_forcelist=[429, 500, 502, 503, 504],
                           allowed_methods=["POST", "GET"])
            _ad = HTTPAdapter(max_retries=_retry, pool_connections=10, pool_maxsize=10)
            self.session.mount("https://", _ad)
            self.session.mount("http://", _ad)
        except Exception as _e:
            print("[RetryAdapter]", _e)
        self.session.headers.update({
            "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
            "X-GA": "v1 1",
            "X-GA-SV": str(int(time.time())),
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept-Encoding": "deflate, gzip",
            "Accept": "*/*",
            "X-Unity-Version": "2018.4.12f1",
            "Host": host_name,
            "ReleaseVersion": self.release_version
        })

    def auth_guest_token(self, uid, password):
        payload = {
            "uid": str(uid), "password": str(password),
            "response_type": "token", "client_type": "2", "client_id": "100067",
            "client_secret": "2ee44819e9b4598845141067b281621874d0d5d7af9d8f7e00c1e54715b7d1e3"
        }
        for attempt in range(5):
            try:
                r = requests.post(
                    "https://100067.connect.garena.com/oauth/guest/token/grant",
                    data=payload,
                    headers={
                        "Host": "100067.connect.garena.com",
                        "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 12; SM-G998B)",
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Accept-Encoding": "gzip, deflate, br",
                        "Connection": "close",
                    },
                    timeout=15, verify=False
                )
                if r.status_code == 403:
                    print("[auth_guest_token] 403 BANNED")
                    return "account not found"
                if r.status_code == 429:
                    print(f"[auth_guest_token] 429 retry {attempt+1}/5")
                    time.sleep(2.0 * (attempt + 1))
                    continue
                if r.status_code == 200:
                    data = r.json()
                    if "access_token" not in data:
                        print("[auth_guest_token] no access_token:", data)
                        return "account not found"
                    self._data.access_token = data["access_token"]
                    self._data.open_id = data["open_id"]
                    self._data.platform = data.get("platform", 0x4)
                    self._data.login_platform = data.get("login_platform", 0x4)
                    self._data.main_active_platform = data.get("main_active_platform")
                    self._data.create_time = data.get("create_time")
                    self._data.expiry_time = data.get("expiry_time")
                    return
            except Exception as e:
                print("[auth_guest_token]", e)
            time.sleep(1.0)
        return "account not found"

    def auth_token_inspect(self, access_token):
        try:
            data = requests.get(
                "https://auth.garena.com/oauth/token/inspect",
                params={"token": access_token},
                timeout=15, verify=False
            ).json()
            if "open_id" not in data:
                raise gayerr("Invalid access token")
            self._data.access_token = access_token
            self._data.open_id = data["open_id"]
            self._data.platform = data.get("platform", 0x4)
            self._data.login_platform = data.get("login_platform", 0x4)
            self._data.main_active_platform = data.get("main_active_platform")
            self._data.create_time = data.get("create_time")
            self._data.expiry_time = data.get("expiry_time")
        except Exception:
            pass

    def MajorLogin(self):
        try:
            client_ip = ".".join(str(random.randint(1, 254)) for _ in range(4))
            open_id = str(self._data.open_id)
            access_token = str(self._data.access_token)
            fields = {
                3: datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                4: "free fire",
                5: 1,
                7: GAME_VER,
                8: "Android OS 9 / API-28 (PQ3A.190605.09022056/3793265)",
                9: "Handheld",
                10: "Verizon",
                11: "WIFI",
                12: 1280,
                13: 720,
                14: "240",
                15: "x86-64 SSE3 SSE4.1 SSE4.2 AVX | 2865 | 4",
                16: 7971,
                17: "Adreno (TM) 750",
                18: "OpenGL ES 3.1 v1",
                19: self.device_id,
                20: str(client_ip),
                21: self.language,
                22: str(open_id),
                23: "4",
                24: "Handheld",
                25: "Xiaomi 2210132C",
                26: "ME",
                29: str(access_token),
                30: 1,
                41: "Verizon",
                42: "WIFI",
                57: GF57,
                60: 51606,
                61: 48000,
                62: 2519,
                63: 726,
                64: 24030,
                65: 28234,
                66: 50282,
                67: 51606,
                73: 2,
                74: GF74,
                76: 1,
                77: GF77,
                78: 3,
                79: 2,
                81: "64",
                83: GAME_VER_CODE,
                85: 3,
                86: "OpenGLES2",
                87: 4095,
                88: 4,
                92: 7210,
                93: "android",
                94: GF94,
                95: 21111207,
                96: '{"cur_rate":null,"support_etc2":false}',
                97: 1,
                99: "4",
                100: "4",
                102: GF102,
                104: 43321,
                105: 1,
                106: GF106,
                107: GF107,
                108: GF108,
            }
            login_url = self.base_url if str(self.base_url).endswith("/") else str(self.base_url) + "/"
            response = self.session.post(
                "%sMajorLogin" % login_url,
                data=AES_CBC128(pb_encode(fields), self.key, self.iv),
                timeout=30, verify=False
            )
            if getattr(response, "status_code", 0) != 200:
                print(f"[MajorLogin] status {response.status_code}")
                return
            raw = response.content or b""
            pb = ProtoBuf(raw)
            res = pb.protobuf()
            if len(raw) > 64:
                pb2 = ProtoBuf(raw[64:])
                res2 = pb2.protobuf()
                if res2.get("8") or res2.get("1"):
                    pb, res = pb2, res2
            tok = _scalar(res.get("8"))
            if isinstance(tok, bytes):
                tok = tok.decode("utf-8", "replace")
            if not (isinstance(tok, str) and tok.count(".") == 2):
                print("[MajorLogin] rejected")
                return
            self._data.account_id = _scalar(res.get("1"))
            self._data.server = _scalar(res.get("3"))
            self._data.login_token = tok
            bu = _scalar(res.get("10"))
            if isinstance(bu, bytes):
                bu = bu.decode("utf-8", "replace")
            self._data.base_url = bu
            self._data.login_time = _scalar(res.get("21"))
            self._data.key = _as_bytes(pb.EXTRACT_FIELDS([22], mode="bytes"))
            self._data.iv = _as_bytes(pb.EXTRACT_FIELDS([23], mode="bytes"))
            if not self._data.key:
                self._data.key = self.key
            if not self._data.iv:
                self._data.iv = self.iv
        except Exception as e:
            print("[MajorLogin]", e)

    def GetLoginData(self):
        if not self._data.login_token:
            print("[GetLoginData] login_token is None")
            return
        try:
            client_ip = ".".join(str(random.randint(1, 254)) for _ in range(4))
            open_id = str(self._data.open_id)
            access_token = str(self._data.access_token)
            fields = {
                3: datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                4: "free fire",
                5: 1,
                7: GAME_VER,
                8: "Android OS 9 / API-28 (PQ3A.190605.09022056/3793265)",
                9: "Handheld",
                10: "Verizon",
                11: "WIFI",
                12: 1280,
                13: 720,
                14: "240",
                15: "x86-64 SSE3 SSE4.1 SSE4.2 AVX | 2865 | 4",
                16: 7971,
                17: "Adreno (TM) 750",
                18: "OpenGL ES 3.1 v1",
                19: self.device_id,
                20: str(client_ip),
                21: self.language,
                22: str(open_id),
                23: "4",
                24: "Handheld",
                25: "Xiaomi 2210132C",
                26: "ME",
                29: str(access_token),
                30: 1,
                41: "Verizon",
                42: "WIFI",
                57: GF57,
                60: 51606,
                61: 48000,
                62: 2519,
                63: 726,
                64: 24030,
                65: 28234,
                66: 50282,
                67: 51606,
                73: 2,
                74: GF74,
                76: 1,
                77: GF77,
                78: 3,
                79: 2,
                81: "64",
                83: GAME_VER_CODE,
                85: 3,
                86: "OpenGLES2",
                87: 4095,
                88: 4,
                92: 7210,
                93: "android",
                94: GF94,
                95: 21111207,
                96: '{"cur_rate":null,"support_etc2":false}',
                97: 1,
                99: "4",
                100: "4",
                102: GF102,
                104: 43321,
                105: 1,
                106: GF106,
                107: GF107,
                108: GF108,
            }
            base = str(self._data.base_url or "")
            url = base.rstrip("/") + "/GetLoginData"
            host_header = base.replace("https://", "").replace("http://", "").rstrip("/")
            response = self.session.post(
                url,
                headers={
                    "Authorization": "Bearer %s" % self._data.login_token,
                    "Host": host_header
                },
                data=AES_CBC128(pb_encode(fields), self.key, self.iv),
                timeout=30, verify=False
            )
            data = json.loads(protobuf_dec(response.content.hex()))
            self.logindata = data
            self._data.guild_id = data.get("20")
            self._data.guild_code = data.get("55")
            sv, chat = _scalar(data.get("14")), _scalar(data.get("32"))
            sv, chat = str(sv or ""), str(chat or "")
            if len(chat) > 6:
                self._data.chat_port, self._data.chat_ip = chat[-5:], chat[:-6]
            if len(sv) > 6:
                self._data.online_port, self._data.online_ip = sv[-5:], sv[:-6]
        except Exception as e:
            print("[GetLoginData]", e)

    def _auth_packet(self, fox=True):
        regions = self.logindata.get("19") or []
        if isinstance(regions, dict):
            regions = [regions]
        esid = lambda rec: (
            lambda s: s[str(rec).upper()] if str(rec).upper() in s else None)(
            {str(x["2"]).upper(): x["1"] for x in regions if isinstance(x, dict) and "1" in x and "2" in x}
        )
        tok = self._data.login_token
        if isinstance(tok, bytes):
            tok = tok.decode("utf-8", "replace")
        encrypts = AES_CBC128(str(tok).encode(), self._data.key, self._data.iv)
        region = int(_scalar(esid(self._data.server)) or 1)
        aid = int(_scalar(self._data.account_id) or 0)
        kts = int(_scalar(self._data.login_time) or 0)
        cmd = 1 if fox else (101 + (aid % 50))
        hdr = (
            bytes([cmd & 0xFF, region & 0xFF])
            + struct.pack(">Q", aid)
            + struct.pack(">I", kts & 0xFFFFFFFF)
        )
        if fox:
            return hdr + struct.pack(">I", len(encrypts)) + encrypts
        return hdr + struct.pack(">Q", len(encrypts)) + encrypts

    def TAO_PACKET_XT(self) -> str:
        try:
            return self._auth_packet(True)
        except Exception as e:
            print(e)

    def TAO_PACKET_LOBBY(self):
        try:
            return self._auth_packet(False)
        except Exception as e:
            print(e)

    def auth(self, access_token, is_emulator=False):
        try:
            self.is_emulator = is_emulator
            if ":" in access_token:
                uid, password = access_token.split(":")
                res = self.auth_guest_token(int(uid), password)
                if res == "account not found":
                    return "account not found"
            else:
                self.auth_token_inspect(access_token)
            self.MajorLogin()
            if not self._data.login_token:
                return "account not found"
            self.GetLoginData()
            if not self.logindata:
                return "account not found"
            pkt = self.TAO_PACKET_XT()
            if not pkt:
                return "account not found"
            return self._build_api_response(pkt)
        except Exception as e:
            print("[auth]", e)

    def _build_api_response(self, authpacket):
        if not self._data.login_token or not authpacket:
            return "account not found"
        if not self._data.key or not self._data.iv:
            return "account not found"
        tok = self._data.login_token
        if isinstance(tok, bytes):
            tok = tok.decode("utf-8", "replace")
        data = gringay.tokendecode(tok)
        if self._data.guild_id:
            guild = {}
            guild["id"] = self._data.guild_id
            guild["secret_code"] = self._data.guild_code
        else:
            guild = False

        saddress = {}
        saddress["chatip"] = self._data.chat_ip
        saddress["chatport"] = self._data.chat_port
        saddress["onlineip"] = self._data.online_ip
        saddress["onlineport"] = self._data.online_port
        response = {}
        response["CreateTime"] = gringay.format_timestamp(self._data.create_time)
        response["ExpiryTime"] = gringay.format_timestamp(self._data.expiry_time)
        response["UserAuthPacket"] = list(authpacket)
        lobby_pkt = self.TAO_PACKET_LOBBY()
        response["UserAuthPacketLobby"] = list(lobby_pkt) if lobby_pkt else list(authpacket)
        response["UserAuthToken"] = tok
        response["LoginTime"] = self._data.login_time
        response["UserNickName"] = data.get("nickname") if data else None
        response["UserAccountUID"] = data.get("account_id") if data else None
        response["LockRegion"] = data.get("lock_region") if data else None
        response["ClientVersion"] = data.get("client_version") if data else None
        response["IsEmulator"] = data.get("is_emulator") if data else None
        response["GuildData"] = guild
        response["BaseUrl"] = self._data.base_url or ""
        response["key"] = list(self._data.key)
        response["iv"] = list(self._data.iv)
        response["logindata"] = self.logindata
        response["GameServerAddress"] = saddress
        return response


class FreeFireAPI:
    def __init__(self):
        self.client = APIClient()

    def get(self, target: str, is_emulator: bool = False):
        return self.client.auth(target, is_emulator)
