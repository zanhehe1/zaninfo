import requests, json, base64, time, struct, datetime, re, hmac, hashlib, random, uuid, traceback
from urllib.parse import urlparse
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from protobuf_decoder.protobuf_decoder import Parser
from typing import Dict, Any, Optional, Tuple, Union, TypedDict, List
from dataclasses import dataclass
from enum import IntEnum
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


def log_all(tag: str, msg: str):
    ts = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
    print(f"[{ts}][{tag}] {msg}", flush=True)


def _request_direct(method: str, url: str, **kwargs):
    kwargs.pop("proxies", None)
    return requests.request(method, url, **kwargs)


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
            return num, wt, b"", pos, pos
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


protobuf_dec = lambda data: json.dumps(parse_results(
    Parser().parse(data)
), ensure_ascii=False)


def AES_CBC128(data, key, iv):
    key = (key[:16] if isinstance(key, (bytes, bytearray)) else bytes(key)[:16]).ljust(16, b"\x00")
    iv = (iv[:16] if isinstance(iv, (bytes, bytearray)) else bytes(iv)[:16]).ljust(16, b"\x00")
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
    access_token: str = ""
    open_id: str = ""
    platform: int = 0x4
    login_platform: int = 0x4
    main_active_platform: Optional[int] = 0x4
    chat_ip: str = ""
    chat_port: str = ""
    online_ip: str = ""
    online_port: str = ""
    create_time: Optional[int] = None
    expiry_time: Optional[int] = None
    guild_id: Any = None
    guild_code: Any = None
    login_token: Optional[str] = None
    account_id: Optional[str] = None
    server: Optional[str] = None
    base_url: Optional[str] = None
    login_time: Optional[int] = None
    key: Optional[bytes] = None
    iv: Optional[bytes] = None
    device_id: Optional[str] = None


class gringay:
    @staticmethod
    def tokendecode(token):
        try:
            parts = token.split(".")
            if len(parts) != 3:
                raise gayerr("Invalid token format")
            payload = parts[1]
            payload += "=" * (0x4 - len(payload) % 0x4)
            return json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
        except (ValueError, json.JSONDecodeError, gayerr) as e:
            log_all("tokendecode", f"ERR: {e}")
            return None

    @staticmethod
    def format_timestamp(timestamp):
        if timestamp is None:
            return ""
        return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(timestamp))


def storeApps(package):
    I = _request_direct("GET", f"https://play.google.com/store/apps/%s" % package, timeout=15)
    I = re.search(r'\[\[\["(\d+\.\d+\.\d+)"\]\]', I.text)
    if I:
        return I.group(1)
    return None


def bdversion(ver: str = None):
    try:
        if not ver:
            try:
                from google_play_scraper import app as play_store_app
                result = play_store_app("com.dts.freefireth", lang="fr", country="fr")
                ver = result["version"]
            except Exception:
                ver = "1.132.4"
        r = _request_direct(
            "GET",
            f"https://version.ggwhitehawk.com/live/ver.php?version={ver}&lang=en&device=android&channel=android&appsttore=googleplay&region=ME&whitelist_version=1.3.0&whitelist_sp_version=1.0.0&device_name=google%20G011A&device_CPU=ARMv7%20VFPv3%20NEON%20VMH&device_GPU=Adreno%20(TM)%20640&device_mem=1993",
            verify=False,
            timeout=15,
        ).json()
        log_all("bdversion", f"server_url={r.get('server_url')} ver={r.get('latest_release_version')}")
        return {
            "server_url": r["server_url"],
            "latest_release_version": r.get("latest_release_version") or "OB55",
            "remote_version": ver,
        }
    except Exception as e:
        log_all("bdversion", f"FALLBACK ({e})")
        return {
            "server_url": "https://loginbp.ppmainecoonghj.com/",
            "latest_release_version": "OB55",
            "remote_version": "1.132.4",
        }


def _parse_ip_port(raw_val: Any, fallback_ip: str = "", fallback_port: str = "") -> Tuple[str, str]:
    s = str(_scalar(raw_val) or "").strip()
    if not s:
        return fallback_ip, fallback_port
    if ":" in s:
        parts = s.rsplit(":", 1)
        ip_part = parts[0].strip()
        port_part = re.sub(r"\D", "", parts[1])
        if ip_part and port_part:
            return ip_part, port_part
    if len(s) > 6:
        port_part = s[-5:]
        ip_part = s[:-6] if s[-6] in (":", "_", "-", "|", "/") else s[:-5]
        if ip_part and port_part.isdigit():
            return ip_part, port_part
    return fallback_ip, fallback_port


class APIClient:
    def __init__(self):
        self._data = account_data()
        self.logindata = {}
        detail_vers = bdversion()
        self.is_emulator = False
        self.language = "bn"
        self.base_url = detail_vers["server_url"]
        self.client_version = "1.132.4"
        self.release_version = detail_vers.get("latest_release_version") or "OB55"
        self.key = bytes([89, 103, 38, 116, 99, 37, 68, 69, 117, 104, 54, 37, 90, 99, 94, 56])
        self.iv = bytes([54, 111, 121, 90, 68, 114, 50, 50, 69, 51, 121, 99, 104, 106, 77, 37])
        self.session = requests.Session()

    def _headers(self, host_name: str):
        h = {
            "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
            "X-GA": "v1 1",
            "X-GA-SV": str(int(time.time())),
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept-Encoding": "deflate, gzip",
            "Accept": "*/*",
            "X-Unity-Version": "2018.4.12f1",
            "Host": host_name,
            "ReleaseVersion": self.release_version,
        }
        return h

    def _valid_aes_16(self, val: Any, fallback: bytes) -> bytes:
        b = _as_bytes(val)
        return b if (b is not None and len(b) == 16) else fallback

    def auth_guest_token(self, uid, password):
        payload = {
            "uid": str(uid),
            "password": str(password),
            "response_type": "token",
            "client_type": "2",
            "client_id": "100067",
            "client_secret": bytes([50,101,101,52,52,56,49,57,101,57,98,52,53,57,56,56,52,53,49,52,49,48,54,55,98,50,56,49,54,50,49,56,55,52,100,48,100,53,100,55,97,102,57,100,56,102,55,101,48,48,99,49,101,53,52,55,49,53,98,55,100,49,101,51]).decode(),
        }
        try:
            resp = _request_direct(
                "POST",
                "https://auth.garena.com/oauth/guest/token/grant",
                data=payload,
                headers={
                    "Accept-Encoding": "gzip, deflate",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": "Mozilla/5.0 (Android 9; Mobile; rv:91.0) Gecko/91.0 Firefox/91.0",
                },
                timeout=36,
            )
            log_all("auth_guest_token", f"HTTP {resp.status_code}")
            data = resp.json()
            if "access_token" not in data:
                log_all("auth_guest_token", f"FAIL: {data}")
                return
            self._data.access_token = data["access_token"]
            self._data.open_id = data["open_id"]
            self._data.platform = data.get("platform", 0x4)
            self._data.login_platform = data.get("login_platform", 0x4)
            self._data.main_active_platform = data.get("main_active_platform")
            self._data.create_time = data.get("create_time")
            self._data.expiry_time = data.get("expiry_time")
        except Exception as e:
            log_all("auth_guest_token", f"EXC: {e}\n{traceback.format_exc()}")

    def auth_token_inspect(self, access_token):
        try:
            resp = _request_direct(
                "GET",
                "https://auth.garena.com/oauth/token/inspect",
                params={"token": access_token},
                timeout=36,
            )
            log_all("auth_token_inspect", f"HTTP {resp.status_code}")
            data = resp.json()
            if "open_id" not in data:
                raise gayerr(f"Invalid access token: {data}")
            self._data.access_token = access_token
            self._data.open_id = data["open_id"]
            self._data.platform = data.get("platform", 0x4)
            self._data.login_platform = data.get("login_platform", 0x4)
            self._data.main_active_platform = data.get("main_active_platform")
            self._data.create_time = data.get("create_time")
            self._data.expiry_time = data.get("expiry_time")
            if data.get("device_id") and not self._data.device_id:
                self._data.device_id = str(data["device_id"])
        except Exception as e:
            log_all("auth_token_inspect", f"EXC: {e}\n{traceback.format_exc()}")

    def MajorLogin(self):
        try:
            client_ip = "27.59.99.160"
            open_id = str(self._data.open_id)
            access_token = str(self._data.access_token)
            Fields = {
                3:  datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                4:  "free fire",
                5:  1,
                7:  "1.132.4",
                8:  "Android OS 15 / API-35 (AP3A.240617.008/T.R4T2.24e2a71-650ec)",
                9:  "Handheld",
                10: "airtel now cirkle",
                11: "WIFI",
                12: 1666,
                13: 750,
                14: "360",
                15: "ARM64 FP ASIMD AES | 2000 | 8",
                16: 7723,
                17: "Mali-G52 MC2",
                18: "OpenGL ES 3.2 v1.r49p1-03bet0.19498e0ae1d5dac223383c39a2e58f04",
                19: "Google|3744f365-78fe-424a-871e-f77a0a095356",
                20: str(client_ip),
                21: "bn",
                22: str(open_id),
                23: "8",
                24: "Handheld",
                25: "realme RMX3710",
                26: "BD",
                29: str(access_token),
                30: 1,
                41: "airtel now cirkle",
                42: "WIFI",
                57: "7428b253defc164018c604a1ebbfebdf",
                60: 225554,
                61: 155321,
                62: 733,
                64: 155845,
                65: 225554,
                66: 155845,
                67: 225554,
                73: 2,
                74: "/data/app/~~ln8dFa29BUuPBtG4A-WwXQ==/com.dts.freefireth-tXx7bnxvKbykwJzwnEHs2Q==/lib/arm64",
                76: 1,
                77: "b8e0cd5e295eee42f5860d3c86e483dd|/data/app/~~ln8dFa29BUuPBtG4A-WwXQ==/com.dts.freefireth-tXx7bnxvKbykwJzwnEHs2Q==/base.apk",
                78: 3,
                79: 2,
                81: "64",
                83: "2019121229",
                85: 3,
                86: "OpenGLES2",
                87: 8191,
                88: 8,
                92: 9754,
                93: "android",
                94: "KqsHT+PFj/2sTPjf+unI9C5rnnStUzOFVqOADw9TI8tgL2bTnmzrBM/dEzyqy4BtAVua+w9mgLRIMrjXa67/qXm0pz5uQWsxC6sd8Um7OmMNHRmy",
                95: 111207,
                96: '{"cur_rate":[60,45,90],"support_etc2":false}',
                97: 1,
                99: "4",
                100: "4",
                102: bytes.fromhex("4455414f055f5f0336"),
                104: 52972,
                105: 1,
                106: "https://dl-bs.ggpolarbear.com/live/ABHotUpdates/|https://core-bs.ggpolarbear.com/live/ABHotUpdates/|ac2c27398b1d5d95a4b6b6e04fa94066",
                107: "1.7808b26c4b1c200c",
            }
            self._data.device_id = Fields[19]

            payload = AES_CBC128(pb_encode(Fields), self.key, self.iv)
            url = "https://loginbp.ppmainecoonghj.com/MajorLogin"
            headers = {
                "X-Unity-Version": "2018.4.12f1",
                "ReleaseVersion": "OB55",
                "Content-Type": "application/x-www-form-urlencoded",
                "Authorization": "Bearer",
                "Accept": "*/*",
                "Expect": "100-continue",
                "X-GA": "v1 1",
                "X-GA-SV": str(int(time.time())),
                "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
                "Host": "loginbp.ppmainecoonghj.com",
                "Connection": "Keep-Alive",
                "Accept-Encoding": "deflate, gzip",
            }
            r = _request_direct("POST", url, headers=headers, data=payload, verify=False, timeout=36)
            log_all("MajorLogin", f"HTTP {r.status_code} len={len(r.content)}")
            if r.status_code != 200:
                log_all("MajorLogin", f"FAIL body={r.text[:300]}")
                return

            raw = r.content
            if b"Exploiting loopholes" in raw:
                log_all("MajorLogin", "❌ IP bị flag — Exploiting loopholes")
                self._data.login_token = None
                return

            decrypted = None
            try:
                decrypted = unpad(AES.new(self.key, AES.MODE_CBC, self.iv).decrypt(raw), 16)
                log_all("MajorLogin", f"Decrypt OK len={len(decrypted)}")
            except Exception as e:
                log_all("MajorLogin", f"Raw response ({e}), len={len(raw)}")
                decrypted = raw

            pb = ProtoBuf(decrypted)
            key_extracted = _as_bytes(pb.EXTRACT_FIELDS([22], mode="bytes"))
            iv_extracted = _as_bytes(pb.EXTRACT_FIELDS([23], mode="bytes"))
            ts_extracted = _scalar(pb.EXTRACT_FIELDS([21], mode="repeated"))

            if (not key_extracted or not iv_extracted) and len(decrypted) > 64:
                pb2 = ProtoBuf(decrypted[64:])
                if not key_extracted:
                    key_extracted = _as_bytes(pb2.EXTRACT_FIELDS([22], mode="bytes"))
                if not iv_extracted:
                    iv_extracted = _as_bytes(pb2.EXTRACT_FIELDS([23], mode="bytes"))
                if not ts_extracted:
                    ts_extracted = _scalar(pb2.EXTRACT_FIELDS([21], mode="repeated"))

            if key_extracted and iv_extracted and len(key_extracted) >= 16 and len(iv_extracted) >= 16:
                self._data.key = key_extracted[:16]
                self._data.iv = iv_extracted[:16]
                log_all("MajorLogin", f"Session key={self._data.key.hex()} iv={self._data.iv.hex()}")
            else:
                self._data.key = self.key
                self._data.iv = self.iv
                log_all("MajorLogin", f"Fallback key/iv (extracted key={key_extracted!r} iv={iv_extracted!r})")

            jwt_bytes = None
            o = 0
            while o < len(decrypted) - 1:
                idx = decrypted.find(b"\x42", o)
                if idx < 0:
                    idx = decrypted.find(b"eyJ", o)
                    if idx >= 0:
                        jwt_bytes = decrypted[idx:idx + 500]
                        break
                    break
                length, after = 0, idx + 1
                shift = 0
                while after < len(decrypted):
                    b = decrypted[after]
                    after += 1
                    length |= (b & 0x7F) << shift
                    if not (b & 0x80):
                        break
                    shift += 7
                end = after + length
                if end <= len(decrypted) and decrypted[after:after + 3] == b"eyJ":
                    jwt_bytes = decrypted[after:end]
                    break
                o = idx + 1

            if not jwt_bytes:
                log_all("MajorLogin", f"FAIL: No JWT found in decrypted={decrypted[:200]!r}")
                return

            login_token = jwt_bytes.decode("utf-8", "replace")
            account_id = ""
            jd = {}
            try:
                parts = login_token.split(".")
                if len(parts) >= 2:
                    p = parts[1] + "=" * ((4 - len(parts[1]) % 4) % 4)
                    jd = json.loads(base64.urlsafe_b64decode(p))
                    account_id = str(jd.get("account_id", ""))
            except Exception as e:
                log_all("MajorLogin", f"JWT decode warn: {e}")

            self._data.login_token = login_token
            self._data.account_id = account_id
            self._data.server = jd.get("lock_region") or "BD"
            self._data.base_url = "https://clientbp.ppmainecoonghj.com"
            self._data.login_time = int(ts_extracted) if ts_extracted else int(time.time())

            log_all("MajorLogin", f"OK account_id={account_id} server={self._data.server} exp={jd.get('exp')}")
        except Exception as e:
            log_all("MajorLogin", f"EXC: {e}\n{traceback.format_exc()}")

    def GetLoginData(self):
        try:
            if not self._data.login_token:
                log_all("GetLoginData", "FAIL: login_token empty")
                return

            client_ip = "27.59.99.160"
            open_id = str(self._data.open_id)
            access_token = str(self._data.access_token)
            Fields = {
                3:  datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                4:  "free fire",
                5:  1,
                7:  "1.132.4",
                8:  "Android OS 15 / API-35 (AP3A.240617.008/T.R4T2.24e2a71-650ec)",
                9:  "Handheld",
                10: "airtel now cirkle",
                11: "WIFI",
                12: 1666,
                13: 750,
                14: "360",
                15: "ARM64 FP ASIMD AES | 2000 | 8",
                16: 7723,
                17: "Mali-G52 MC2",
                18: "OpenGL ES 3.2 v1.r49p1-03bet0.19498e0ae1d5dac223383c39a2e58f04",
                19: self._data.device_id or "Google|3744f365-78fe-424a-871e-f77a0a095356",
                20: str(client_ip),
                21: "bn",
                22: str(open_id),
                23: "8",
                24: "Handheld",
                25: "realme RMX3710",
                26: "BD",
                29: str(access_token),
                30: 1,
                41: "airtel now cirkle",
                42: "WIFI",
                57: "7428b253defc164018c604a1ebbfebdf",
                60: 225554,
                61: 155321,
                62: 733,
                64: 155845,
                65: 225554,
                66: 155845,
                67: 225554,
                73: 2,
                74: "/data/app/~~ln8dFa29BUuPBtG4A-WwXQ==/com.dts.freefireth-tXx7bnxvKbykwJzwnEHs2Q==/lib/arm64",
                76: 1,
                77: "b8e0cd5e295eee42f5860d3c86e483dd|/data/app/~~ln8dFa29BUuPBtG4A-WwXQ==/com.dts.freefireth-tXx7bnxvKbykwJzwnEHs2Q==/base.apk",
                78: 3,
                79: 2,
                81: "64",
                83: "2019121229",
                85: 3,
                86: "OpenGLES2",
                87: 8191,
                88: 8,
                92: 9754,
                93: "android",
                94: "KqsHT+PFj/2sTPjf+unI9C5rnnStUzOFVqOADw9TI8tgL2bTnmzrBM/dEzyqy4BtAVua+w9mgLRIMrjXa67/qXm0pz5uQWsxC6sd8Um7OmMNHRmy",
                95: 111207,
                96: '{"cur_rate":[60,45,90],"support_etc2":false}',
                97: 1,
                99: "4",
                100: "4",
                102: bytes.fromhex("4455414f055f5f0336"),
                104: 52972,
                105: 1,
                106: "https://dl-bs.ggpolarbear.com/live/ABHotUpdates/|https://core-bs.ggpolarbear.com/live/ABHotUpdates/|ac2c27398b1d5d95a4b6b6e04fa94066",
                107: "1.7808b26c4b1c200c",
            }

            base = (self._data.base_url or "https://clientbp.ppmainecoonghj.com").rstrip("/")
            host = urlparse(base).hostname or "clientbp.ppmainecoonghj.com"
            url = f"{base}/GetLoginData"

            payload = AES_CBC128(pb_encode(Fields), self.key, self.iv)
            headers = {
                "X-Unity-Version": "2018.4.12f1",
                "ReleaseVersion": "OB55",
                "Content-Type": "application/x-www-form-urlencoded",
                "X-GA": "v1 1",
                "X-GA-SV": str(int(time.time())),
                "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
                "Host": host,
                "Connection": "Keep-Alive",
                "Accept-Encoding": "gzip",
                "Authorization": f"Bearer {self._data.login_token}",
            }
            r = _request_direct("POST", url, headers=headers, data=payload, verify=False, timeout=36)
            log_all("GetLoginData", f"HTTP {r.status_code} (hardcode key) len={len(r.content)}")
            used_key = self.key
            used_iv = self.iv

            if r.status_code != 200:
                log_all("GetLoginData", f"Retry with session key/iv; prev body={r.content[:200]!r}")
                key2 = self._valid_aes_16(self._data.key, self.key)
                iv2 = self._valid_aes_16(self._data.iv, self.iv)
                payload2 = AES_CBC128(pb_encode(Fields), key2, iv2)
                headers["X-GA-SV"] = str(int(time.time()))
                r2 = _request_direct("POST", url, headers=headers, data=payload2, verify=False, timeout=36)
                log_all("GetLoginData", f"Retry HTTP {r2.status_code} len={len(r2.content)}")
                if r2.status_code != 200:
                    log_all("GetLoginData", f"FAIL Retry body={r2.content[:200]!r}")
                    return
                r = r2
                used_key = key2
                used_iv = iv2

            raw = r.content
            if b"Exploiting loopholes" in raw:
                log_all("GetLoginData", "❌ IP bị flag — Exploiting loopholes")
                return

            data = None
            for k_try, iv_try, tag in [
                (used_key, used_iv, "used"),
                (self.key, self.iv, "hardcode"),
                (self._valid_aes_16(self._data.key, self.key), self._valid_aes_16(self._data.iv, self.iv), "majorlogin"),
            ]:
                try:
                    dec = unpad(AES.new(k_try, AES.MODE_CBC, iv_try).decrypt(raw), 16)
                    data = json.loads(protobuf_dec(dec.hex()))
                    log_all("GetLoginData", f"Decrypt OK ({tag})")
                    break
                except Exception:
                    continue

            if data is None:
                try:
                    data = json.loads(protobuf_dec(raw.hex()))
                    log_all("GetLoginData", "Parse raw OK")
                except Exception as e:
                    log_all("GetLoginData", f"FAIL parse: {e}")
                    return

            self.logindata = data

            _ts_new = _scalar(data.get("21"))
            if _ts_new:
                self._data.login_time = int(_ts_new)
            elif not self._data.login_time:
                self._data.login_time = int(time.time())

            self._data.guild_id = data.get("20")
            self._data.guild_code = data.get("55")

            o_ip, o_port = _parse_ip_port(data.get("14"))
            c_ip, c_port = _parse_ip_port(data.get("32"))
            if o_ip and o_port:
                self._data.online_ip, self._data.online_port = o_ip, o_port
            if c_ip and c_port:
                self._data.chat_ip, self._data.chat_port = c_ip, c_port

            log_all(
                "GetLoginData",
                f"OK online={self._data.online_ip}:{self._data.online_port} chat={self._data.chat_ip}:{self._data.chat_port} login_time={self._data.login_time}",
            )
        except Exception as e:
            log_all("GetLoginData", f"EXC: {e}\n{traceback.format_exc()}")

    def _auth_packet(self, fox=True):
        if not self._data.login_token:
            log_all("_auth_packet", "FAIL: login_token empty")
            return None
        if not self._data.account_id:
            log_all("_auth_packet", "FAIL: account_id empty")
            return None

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

        k_use = self._valid_aes_16(self._data.key, self.key)
        iv_use = self._valid_aes_16(self._data.iv, self.iv)
        self._data.key = k_use
        self._data.iv = iv_use

        encrypts = AES_CBC128(str(tok).encode(), k_use, iv_use)
        region = int(_scalar(esid(self._data.server)) or 1)
        aid_raw = _scalar(self._data.account_id)
        aid = int(aid_raw) if str(aid_raw or "").isdigit() else 0

        kts_raw = _scalar(self._data.login_time)
        kts = int(kts_raw) if str(kts_raw or "").isdigit() and int(kts_raw) > 0 else int(time.time())

        cmd = 1 if fox else (101 + (aid % 50))
        hdr = (
            bytes([cmd & 0xFF, region & 0xFF])
            + struct.pack(">Q", aid)
            + struct.pack(">I", kts & 0xFFFFFFFF)
        )
        if fox:
            pkt = hdr + struct.pack(">I", len(encrypts)) + encrypts
        else:
            pkt = hdr + struct.pack(">Q", len(encrypts)) + encrypts
        log_all(
            "_auth_packet",
            f"fox={fox} cmd={cmd} server={self._data.server} region={region} aid={aid} kts={kts} enc_len={len(encrypts)} pkt_len={len(pkt)} hex16={pkt[:16].hex()}",
        )
        return pkt

    def TAO_PACKET_XT(self):
        try:
            return self._auth_packet(True)
        except Exception as e:
            log_all("TAO_PACKET_XT", f"EXC: {e}\n{traceback.format_exc()}")
            return None

    def TAO_PACKET_LOBBY(self):
        try:
            return self._auth_packet(False)
        except Exception as e:
            log_all("TAO_PACKET_LOBBY", f"EXC: {e}\n{traceback.format_exc()}")
            return None

    def auth(self, access_token, is_emulator=False):
        try:
            self.is_emulator = is_emulator
            log_all("auth", f"Start mode={'guest' if ':' in access_token else 'access_token'} direct")
            if ":" in access_token:
                uid, password = access_token.split(":", 1)
                self.auth_guest_token(int(uid), password)
            else:
                self.auth_token_inspect(access_token)
            if not self._data.access_token:
                log_all("auth", "FAIL: no access_token")
                return "account not found"
            log_all("auth", f"OK open_id={self._data.open_id}")

            for attempt in range(3):
                self.MajorLogin()
                if self._data.login_token:
                    break
                log_all("auth", f"MajorLogin fail lần {attempt+1}/3, retry...")
                time.sleep(0.5)

            if not self._data.login_token:
                log_all("auth", "FAIL: MajorLogin empty login_token sau 3 lần")
                return "account not found"

            self.GetLoginData()
            if not self.logindata:
                log_all("auth", "FAIL: GetLoginData empty")
                return "account not found"
            pkt = self.TAO_PACKET_XT()
            if not pkt:
                log_all("auth", "FAIL: TAO_PACKET_XT empty")
                return "account not found"
            return self._build_api_response(pkt)
        except Exception as e:
            log_all("auth", f"EXC: {e}\n{traceback.format_exc()}")
            return "account not found"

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
            guild = {
                "id": self._data.guild_id,
                "secret_code": self._data.guild_code,
            }
        else:
            guild = False
        saddress = {
            "chatip": self._data.chat_ip,
            "chatport": self._data.chat_port,
            "onlineip": self._data.online_ip,
            "onlineport": self._data.online_port,
        }
        lobby_pkt = self.TAO_PACKET_LOBBY()
        response = {
            "CreateTime": gringay.format_timestamp(self._data.create_time),
            "ExpiryTime": gringay.format_timestamp(self._data.expiry_time),
            "UserAuthPacket": list(authpacket),
            "UserAuthPacketLobby": list(lobby_pkt) if lobby_pkt else list(authpacket),
            "UserAuthToken": tok,
            "UserNickName": data.get("nickname") if data else None,
            "UserAccountUID": data.get("account_id") if data else self._data.account_id,
            "LockRegion": data.get("lock_region") if data else self._data.server,
            "ClientVersion": data.get("client_version") if data else self.client_version,
            "IsEmulator": data.get("is_emulator") if data else self.is_emulator,
            "GuildData": guild,
            "BaseUrl": self._data.base_url or "",
            "key": list(self._data.key),
            "iv": list(self._data.iv),
            "logindata": self.logindata,
            "GameServerAddress": saddress,
            "device_id": self._data.device_id,
        }
        log_all(
            "_build_api_response",
            f"READY uid={response['UserAccountUID']} auth_len={len(response['UserAuthPacket'])} lobby_len={len(response['UserAuthPacketLobby'])} online={saddress['onlineip']}:{saddress['onlineport']}",
        )
        return response


class FreeFireAPI:
    def __init__(self):
        self.client = APIClient()

    def get(self, target: str, is_emulator: bool = False):
        return self.client.auth(target, is_emulator)
