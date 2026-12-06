import requests, json, base64, time, struct, datetime, re, hmac, hashlib, random, uuid
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from protobuf_decoder.protobuf_decoder import Parser
from typing import Dict, Any, Optional, Tuple, Union, TypedDict, List
from dataclasses import dataclass
from enum import IntEnum

GEN_X_GA_SV = "1789636317"
GEN_DEVICE_ID = "Google|3744f365-78fe-424a-871e-f77a0a095356"
GEN_FIELD_94 = "KqsHT+PFj/2sTPjf+unI9C5rnnStUzOFVqOADw9TI8tgL2bTnmzrBM/dEzyqy4BtAVua+w9mgLRIMrjXa67/qXm0pz5uQWsxC6sd8Um7OmMNHRmy"
GEN_FIELD_106 = "https://dl-bs.ggpolarbear.com/live/ABHotUpdates/|https://core-bs.ggpolarbear.com/live/ABHotUpdates/|a4332cb1c1a84e51dd77441e4856ed5a"
GEN_FIELD_107 = "1.7808b26c4b1c200c"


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
    device_id = None


class gringay:
    @staticmethod
    def tokendecode(token):
        try:
            parts = token.split(".")
            if len(parts) != 3:
                raise gayerr("Invalid token format")
            payload = parts[1]
            payload += "=" * (0x4 - len(payload) % 0x4)
            return json.loads(base64.urlsafe_b64decode(payload).decode('utf-8'))
        except (ValueError, json.JSONDecodeError):
            pass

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
                ver = "1.132.4"
        r = requests.get(
            f'https://version.ggwhitehawk.com/live/ver.php?version={ver}&lang=en&device=android&channel=android&appsttore=googleplay&region=ME&whitelist_version=1.3.0&whitelist_sp_version=1.0.0&device_name=google%20G011A&device_CPU=ARMv7%20VFPv3%20NEON%20VMH&device_GPU=Adreno%20(TM)%20640&device_mem=1993',
            verify=False,
            timeout=10,
        ).json()
        data = {
            "server_url": r['server_url'],
            "latest_release_version": r.get('latest_release_version') or "OB55",
            "remote_version": ver,
        }
        return data
    except Exception:
        return {
            "server_url": "https://loginbp.ppmainecoonghj.com/",
            "latest_release_version": "OB55",
            "remote_version": "1.132.4",
        }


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
        from urllib.parse import urlparse
        host_name = "loginbp.ppmainecoonghj.com"
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
            "X-GA": "v1 1",
            "X-GA-SV": str(int(time.time())),
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept-Encoding": "deflate, gzip",
            "Accept": "*/*",
            "X-Unity-Version": "2018.4.12f1",
            "Host": host_name,
            "ReleaseVersion": self.release_version,
        })

        def auth_guest_token(self, uid, password):
        payload = {
            "uid": str(uid),
            "password": str(password),
            "response_type": "token",
            "client_type": "2",
            "client_id": "100067",
            "client_secret": bytes([
                50,101,101,52,52,56,49,57,101,57,98,52,53,57,56,56,52,53,49,52,49,48,54,55,98,50,56,49,54,50,49,56,55,52,100,48,100,53,100,55,97,102,57,100,56,102,55,101,48,48,99,49,101,53,52,55,49,53,98,55,100,49,101,51
            ]).decode(),
        }
        try:
            r = requests.post(
                "https://auth.garena.com/oauth/guest/token/grant",
                data=payload,
                headers={
                    "Accept-Encoding": "gzip, deflate",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": "Mozilla/5.0 (Android 9; Mobile; rv:91.0) Gecko/91.0 Firefox/91.0",
                },
                timeout=15,
            )
            print(f"[auth_guest_token] HTTP {r.status_code} | {r.text[:250]}")
            if r.status_code != 200:
                return
            data = r.json()
            if "access_token" not in data:
                print("[auth_guest_token] fail:", data)
                return
            self._data.access_token = data["access_token"]
            self._data.open_id = data["open_id"]
            self._data.platform = data.get("platform", 0x4)
            self._data.login_platform = data.get("login_platform", 0x4)
            self._data.main_active_platform = data.get("main_active_platform")
            self._data.create_time = data.get("create_time")
            self._data.expiry_time = data.get("expiry_time")
        except Exception as e:
            print("[auth_guest_token] EXC:", e)

    def auth_token_inspect(self, access_token):
        try:
            data = requests.get(
                "https://auth.garena.com/oauth/token/inspect",
                params={"token": access_token},
                timeout=36,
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
            self._data.device_id = fields[19]

            payload = AES_CBC128(pb_encode(fields), self.key, self.iv)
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
            r = requests.post(url, headers=headers, data=payload, verify=False, timeout=30)
            print(f"[MajorLogin] HTTP {r.status_code}")
            if r.status_code != 200:
                print(f"[MajorLogin] ❌ {r.text[:200]}")
                return

            raw = r.content
            print(f"[MajorLogin] RESPONSE LEN: {len(raw)}")

            decrypted = None
            try:
                decrypted = unpad(AES.new(self.key, AES.MODE_CBC, self.iv).decrypt(raw), 16)
                print(f"[MajorLogin] ✅ Response decrypted OK (len={len(decrypted)})")
            except Exception as e:
                print(f"[MajorLogin] ⚠️ Response NOT encrypted: {e}")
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
                print(f"[MajorLogin] ✅ key={self._data.key.hex()}")
                print(f"[MajorLogin] ✅ iv ={self._data.iv.hex()}")
            else:
                self._data.key = self.key
                self._data.iv = self.iv
                print(f"[MajorLogin] ⚠️ key/iv hardcode")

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
                print(f"[MajorLogin] ❌ Không tìm thấy JWT")
                return

            login_token = jwt_bytes.decode('utf-8', 'replace')
            account_id = ""
            lock_region = "BD"
            try:
                parts = login_token.split('.')
                if len(parts) >= 2:
                    p = parts[1] + '=' * ((4 - len(parts[1]) % 4) % 4)
                    jd = json.loads(base64.urlsafe_b64decode(p))
                    account_id = str(jd.get('account_id', ''))
                    lock_region = str(jd.get('lock_region') or jd.get('noti_region') or 'BD')
            except Exception:
                pass

            self._data.login_token = login_token
            self._data.account_id = account_id
            self._data.server = lock_region
            self._data.base_url = "https://clientbp.ppmainecoonghj.com"
            self._data.login_time = int(ts_extracted) if ts_extracted else int(time.time())

            print(f"[MajorLogin] ✅ OK account_id={account_id}")
        except Exception as e:
            print("[MajorLogin]", e)

    def GetLoginData(self):
        try:
            if not self._data.login_token:
                print("[GetLoginData] ❌ login_token rỗng")
                return

            client_ip = "151.158.158.220"
            open_id = str(self._data.open_id)
            access_token = str(self._data.access_token)
            fields = {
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

            key = self._data.key or self.key
            iv = self._data.iv or self.iv
            print(f"[GetLoginData] key/iv={'session' if self._data.key else 'hardcode'}")

            payload = AES_CBC128(pb_encode(fields), self.key, self.iv)
            url = f"{self._data.base_url}/GetLoginData"
            headers = {
                "X-Unity-Version": "2018.4.12f1",
                "ReleaseVersion": "OB55",
                "Content-Type": "application/x-www-form-urlencoded",
                "X-GA": "v1 1",
                "X-GA-SV": str(int(time.time())),
                "User-Agent": "UnityPlayer/2018.4.12f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)",
                "Host": "clientbp.ppmainecoonghj.com",
                "Connection": "Keep-Alive",
                "Accept-Encoding": "gzip",
                "Authorization": f"Bearer {self._data.login_token}",
            }
            r = requests.post(url, headers=headers, data=payload, verify=False, timeout=30)
            print(f"[GetLoginData] HTTP {r.status_code}")
            if r.status_code != 200:
                print(f"[GetLoginData] ❌ body={r.content[:300]!r}")
                return
            raw = r.content
            try:
                dec = unpad(AES.new(key, AES.MODE_CBC, iv).decrypt(raw), 16)
                data = json.loads(protobuf_dec(dec.hex()))
            except Exception:
                try:
                    dec = unpad(AES.new(self.key, AES.MODE_CBC, self.iv).decrypt(raw), 16)
                    data = json.loads(protobuf_dec(dec.hex()))
                except Exception:
                    data = json.loads(protobuf_dec(raw.hex()))
            self.logindata = data
            _ts_new = _scalar(data.get("21"))
            if _ts_new:
                self._data.login_time = int(_ts_new)
                print(f"[GetLoginData] ✅ login_time update = {_ts_new}")
            else:
                print(f"[GetLoginData] ⚠️ login_time giữ nguyên = {self._data.login_time}")
            self._data.guild_id = data.get("20")
            self._data.guild_code = data.get("55")
            sv = _scalar(data.get("14"))
            chat = _scalar(data.get("32"))
            sv = str(sv) if sv else ""
            chat = str(chat) if chat else ""
            if ":" in chat:
                host, port = chat.rsplit(":", 1)
                self._data.chat_ip, self._data.chat_port = host.strip(), port.strip()
            elif len(chat) > 6:
                self._data.chat_port, self._data.chat_ip = chat[-5:], chat[:-6]
            if ":" in sv:
                host, port = sv.rsplit(":", 1)
                self._data.online_ip, self._data.online_port = host.strip(), port.strip()
            elif len(sv) > 6:
                self._data.online_port, self._data.online_ip = sv[-5:], sv[:-6]
            print(f"[GetLoginData] ✅ OK online={self._data.online_ip}:{self._data.online_port} chat={self._data.chat_ip}:{self._data.chat_port}")
        except Exception as e:
            print("[GetLoginData]", e)

    def _auth_packet(self, fox=True):
        if not self._data.login_token:
            print("[_auth_packet] ❌ login_token rỗng")
            return None
        if not self._data.key or not self._data.iv:
            print("[_auth_packet] ❌ key/iv rỗng")
            return None
        if not self._data.account_id:
            print("[_auth_packet] ❌ account_id rỗng")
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
        encrypts = AES_CBC128(str(tok).encode(), self._data.key, self._data.iv)
        region = int(_scalar(esid(self._data.server)) or 1)
        aid = int(_scalar(self._data.account_id) or 0)
        kts = int(_scalar(self._data.login_time) or 0)
        print(f"[_auth_packet] fox={fox} server={self._data.server} region={region} aid={aid} kts={kts}")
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
            print(f"[auth] Bắt đầu — token={'guest' if ':' in access_token else 'access_token'}")
            if ":" in access_token:
                uid, password = access_token.split(":")
                self.auth_guest_token(int(uid), password)
            else:
                self.auth_token_inspect(access_token)
            if not self._data.access_token:
                print("[auth] ❌ Không có access_token")
                return "account not found"
            print(f"[auth] ✅ open_id={self._data.open_id}")
            self.MajorLogin()
            if not self._data.login_token:
                print("[auth] ❌ MajorLogin thất bại")
                return "account not found"
            self.GetLoginData()
            if not self.logindata:
                print("[auth] ❌ GetLoginData thất bại")
                return "account not found"
            pkt = self.TAO_PACKET_XT()
            if not pkt:
                print("[auth] ❌ TAO_PACKET_XT rỗng")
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
        response["device_id"] = self._data.device_id
        return response


class FreeFireAPI:
    def __init__(self):
        self.client = APIClient()

    def get(self, target: str, is_emulator: bool = False):
        return self.client.auth(target, is_emulator)
