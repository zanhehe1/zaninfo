#!/usr/bin/env python3
import asyncio
from collections import deque
import json
import os
import random
import re
import sys
import time

try:
    from aiohttp import web, ClientSession, ClientTimeout
except ImportError:
    os.system("pip install aiohttp -q")
    from aiohttp import web, ClientSession, ClientTimeout

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

import ttoan
from ReQAPI import FreeFireAPI

MAX_ACCOUNTS = 10000
MAX_CONCURRENT_LOGIN = 80
LOGIN_RETRY = 3

MEMBER_WAIT_AFTER_OUT = 0.01
LEAVE_WAIT = 0.1
HEARTBEAT_INTERVAL = 7.0
KA_BYTES = bytes.fromhex("0215")

ROTATOR_INTERVAL = 10.0
LEADER_SUPERVISOR_INTERVAL = 3.0
MAX_TRIES_PER_GEN = 300
MAX_FAILED_CACHE = 25000
MAX_WEB_LOGS = 5000
MAX_RECENT_JOINS = 20
STATS_INTERVAL = 30.0
WATCH_INTERVAL = 0.25

PROBE_LOG_EVERY = 2
CONSOLE_THROTTLE_SEC = 0.005

API_PING_URL = "https://hjzan.onrender.com/stats"
API_PING_INTERVAL = 300.0

T_LEAVE_OLD = 0.02
T_AUTH_CHAT = 0.03
T_CHAT_SEND = 0.04
T_EXIT = 0.02
T_QUIT = 0.02
T_GHOST_SEND = 0.03
READ_0500_PROBE_TIMEOUT = 0.72
READ_0500_HIT_TIMEOUT = 1.60
READ_0500_ROTATE_TIMEOUT = 6.0
MAX_ACTION_CYCLE_SEC = 2.85

HTTP_HOST = "0.0.0.0"
HTTP_PORT = 2026

INSTANCE_ID = os.environ.get("INSTANCE_ID", "")
AC_FILENAME = os.environ.get("AC_FILE", "ac.json")
AC_FILE = os.path.join(BASE_DIR, AC_FILENAME)
CFG_FILE = os.path.join(BASE_DIR, "ttoan.txt")
INDEX_FILE = os.path.join(BASE_DIR, "index.html")


class C:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    GREEN = "\033[38;5;46m"
    RED = "\033[38;5;196m"
    CYAN = "\033[38;5;51m"
    MAGENTA = "\033[38;5;201m"
    YELLOW = "\033[38;5;226m"
    GRAY = "\033[38;5;245m"
    WHITE = "\033[38;5;255m"


class STATE:
    codes = {}
    codes_lock = asyncio.Lock()
    code_generation = 0
    failed_codes = set()
    failed_lock = asyncio.Lock()

    total_join_attempts = 0
    total_join_success = 0
    total_join_fail = 0
    total_spam_sent = 0
    total_chat_failed = 0
    total_ghost_sent = 0
    total_ghost_failed = 0
    last_joined_code = ""
    last_joined_at = ""
    last_joined_bot = ""
    recent_joins = deque(maxlen=MAX_RECENT_JOINS)
    start_time = time.time()

    logs = deque(maxlen=MAX_WEB_LOGS)
    log_seq = 0
    last_console_ts = 0.0


stop_flag = None
file_lock = asyncio.Lock()
accounts_ref_global = []
leader_uids_global = set()
CHAT_LOCK = asyncio.Lock()
GHOST_LOCK = asyncio.Lock()

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def push_log(tag: str, message: str, level: str = "info"):
    STATE.log_seq += 1
    STATE.logs.append({
        "id": STATE.log_seq,
        "time": time.strftime("%H:%M:%S"),
        "tag": tag,
        "level": level,
        "message": strip_ansi(message).strip(),
    })


def record_join_hit(code: str, bot_nick: str, worker_id: int = 0, detail: str = "join", elapsed_ms: int = 0):
    now_str = time.strftime("%H:%M:%S")
    STATE.total_join_success += 1
    STATE.last_joined_code = str(code)
    STATE.last_joined_at = now_str
    STATE.last_joined_bot = str(bot_nick or "")
    STATE.recent_joins.appendleft({
        "hit_no": STATE.total_join_success,
        "code": str(code),
        "time": now_str,
        "bot": str(bot_nick or "Bot"),
        "worker_id": int(worker_id or 0),
        "detail": str(detail or "join"),
        "elapsed_ms": int(elapsed_ms or 0),
    })


def termux_print(ansi_line: str, tag: str = "SYS", level: str = "info", force_console: bool = False):
    push_log(tag, ansi_line, level)
    now = time.monotonic()
    if force_console or (now - STATE.last_console_ts) >= CONSOLE_THROTTLE_SEC:
        STATE.last_console_ts = now
        print(ansi_line, flush=True)


def format_uptime(seconds: float) -> str:
    sec = max(0, int(seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def compute_leader_count(n_acc):
    if n_acc <= 0:
        return 0
    if n_acc < 25:
        return 1
    return min(10, (n_acc // 500) + 1)


def ts():
    return time.strftime("%H:%M:%S")


def log_rotator(leader_idx, code):
    suffix = code[-2:] if len(code) >= 2 else code
    termux_print(
        f"{C.GRAY}{ts()}{C.RESET} {C.MAGENTA}[L{leader_idx+1}]{C.RESET} → {C.BOLD}{code}{C.RESET} (giữ 2 số cuối: {C.GREEN}{suffix}{C.RESET})",
        tag=f"L{leader_idx+1}",
        level="rotator",
        force_console=True,
    )


def log_login(uid, ok, nick=""):
    if ok:
        total = len(accounts_ref_global)
        termux_print(
            f"{C.GRAY}{ts()}{C.RESET} {C.GREEN}[LOGIN]{C.RESET} {uid} {C.GREEN}✓{C.RESET} {nick} {C.CYAN}| BOT [{total}]{C.RESET}",
            tag="LOGIN",
            level="ok",
            force_console=True,
        )
    else:
        termux_print(
            f"{C.GRAY}{ts()}{C.RESET} {C.RED}[LOGIN]{C.RESET} {uid} {C.RED}✗ {nick}{C.RESET}",
            tag="LOGIN",
            level="err",
            force_console=True,
        )


def log_join(worker_id, nick, code, ok, detail=""):
    wtag = f"[W{worker_id:03d}]"
    nk = nick[:10].ljust(10)
    if ok:
        termux_print(
            f"{C.GRAY}{ts()}{C.RESET} {C.GREEN}{wtag} {nk} {code}  ✓  {detail}{C.RESET}",
            tag=f"W{worker_id:03d}",
            level="ok",
            force_console=True,
        )
    else:
        termux_print(
            f"{C.GRAY}{ts()}{C.RESET} {C.RED}{wtag} {nk} {code}  ✗  {detail}{C.RESET}",
            tag=f"W{worker_id:03d}",
            level="err",
        )


def print_stats():
    elapsed = max(time.time() - STATE.start_time, 1e-6)
    uptime_str = format_uptime(elapsed)
    rate = (STATE.total_join_success / STATE.total_join_attempts * 100) if STATE.total_join_attempts > 0 else 0
    codes_str = ", ".join(STATE.codes[k] for k in sorted(STATE.codes)) or "-"
    suffixes_str = ", ".join(STATE.codes[k][-2:] for k in sorted(STATE.codes) if len(STATE.codes[k]) >= 2) or "-"
    code_per_min = STATE.total_join_attempts / elapsed * 60.0
    hit_per_hour = STATE.total_join_success / elapsed * 3600.0
    print()
    print(f"{C.CYAN}{'='*64}{C.RESET}")
    print(f"{C.CYAN}|{C.RESET} BOT online: {C.GREEN}{len(accounts_ref_global)}{C.RESET}   Leaders: {len(STATE.codes)}   Gen: {STATE.code_generation}")
    print(f"{C.CYAN}|{C.RESET} Codes: {codes_str} (2 số cuối: {suffixes_str})")
    print(f"{C.CYAN}|{C.RESET} Join: {C.GREEN}{STATE.total_join_success}{C.RESET}/{STATE.total_join_attempts} ({rate:.1f}%)   Fail: {C.RED}{STATE.total_join_fail}{C.RESET}")
    print(f"{C.CYAN}|{C.RESET} Dò/phút: {C.CYAN}{code_per_min:.0f}{C.RESET}   Hit/giờ: {C.YELLOW}{hit_per_hour:.0f}{C.RESET}")
    print(f"{C.CYAN}|{C.RESET} Chat OK/Fail: {STATE.total_spam_sent}/{STATE.total_chat_failed}   Ghost OK/Fail: {STATE.total_ghost_sent}/{STATE.total_ghost_failed}")
    print(f"{C.CYAN}|{C.RESET} Uptime: {uptime_str}")
    print(f"{C.CYAN}{'='*64}{C.RESET}")
    print()
    push_log(
        "STATS",
        f"BOT={len(accounts_ref_global)} | Dò/phút={code_per_min:.0f} | Join={STATE.total_join_success}/{STATE.total_join_attempts} ({rate:.1f}%) | Chat={STATE.total_spam_sent} | Ghost={STATE.total_ghost_sent} | Uptime={uptime_str}",
        level="info",
    )


def load_config():
    if not os.path.exists(CFG_FILE):
        return {"chat": "Contact @zanxgay", "ghost": "[C][FF0000]@zanxgay"}
    chat_lines, ghost_lines = [], []
    current = None
    with open(CFG_FILE, "r", encoding="utf-8") as f:
        for line in f:
            s = line.rstrip("\n")
            st = s.strip()
            if st.upper() == "[CHAT]":
                current = "chat"
                continue
            if st.upper() == "[GHOST]":
                current = "ghost"
                continue
            if st.startswith("#"):
                continue
            if current == "chat":
                chat_lines.append(s)
            elif current == "ghost":
                ghost_lines.append(s)
    chat_text = "\n".join(chat_lines).strip()
    ghost_text = "\n".join(ghost_lines).strip()
    return {
        "chat": chat_text or "Contact @zanxgay",
        "ghost": ghost_text or "[C][FF0000]@zanxgay",
    }


def load_accounts():
    if not os.path.exists(AC_FILE):
        return {}
    try:
        with open(AC_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


async def remove_from_json(uid):
    async with file_lock:
        try:
            with open(AC_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if uid in data:
                del data[uid]
                tmp = AC_FILE + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=4, ensure_ascii=False)
                os.replace(tmp, AC_FILE)
                return True
        except Exception:
            pass
    return False


async def login_one(uid, password):
    loop = asyncio.get_running_loop()
    try:
        data = await loop.run_in_executor(None, lambda: FreeFireAPI().get(f"{uid}:{password}"))
    except Exception:
        return None
    if not data or "account not found" in str(data):
        return None
    return data


async def connect_sockets_from_login(data):
    acc_id = int(data["UserAccountUID"])
    token = data["UserAuthToken"]
    key = bytes(data["key"])
    iv = bytes(data["iv"])
    login_time = int(data.get("LoginTime", 0) or 0) or int(time.time())
    nickname = data.get("logindata", {}).get("4", str(acc_id))
    gs = data.get("GameServerAddress", {})
    logindata = data.get("logindata", {})
    region = data.get("LockRegion", "VN")
    rc = ttoan.get_region_code(logindata, region)

    on_r, on_w = await asyncio.wait_for(
        asyncio.open_connection(gs["onlineip"], int(gs["onlineport"])),
        timeout=5.0,
    )
    on_w.write(ttoan.build_online_auth(acc_id, token, login_time, key, iv))
    await asyncio.wait_for(on_w.drain(), timeout=3.0)
    await asyncio.sleep(0.08)

    ch_r = ch_w = None
    try:
        ch_r, ch_w = await asyncio.wait_for(
            asyncio.open_connection(gs["chatip"], int(gs["chatport"])),
            timeout=5.0,
        )
        ch_w.write(ttoan.build_chat_auth(acc_id, token, login_time, key, iv))
        await asyncio.wait_for(ch_w.drain(), timeout=3.0)
        await asyncio.sleep(0.08)
        ch_w.write(KA_BYTES)
        await asyncio.wait_for(ch_w.drain(), timeout=3.0)
    except Exception:
        ch_r = ch_w = None

    return {
        "acc_id": acc_id,
        "nickname": nickname,
        "key": key,
        "iv": iv,
        "rc": rc,
        "region": region,
        "on_r": on_r,
        "on_w": on_w,
        "ch_r": ch_r,
        "ch_w": ch_w,
    }


async def setup_acc(uid, password):
    data = await login_one(uid, password)
    if not data:
        return None
    try:
        sock_info = await connect_sockets_from_login(data)
    except Exception:
        return None

    return {
        "uid": uid,
        "password": password,
        "acc_id": sock_info["acc_id"],
        "nickname": sock_info["nickname"],
        "key": sock_info["key"],
        "iv": sock_info["iv"],
        "rc": sock_info["rc"],
        "region": sock_info["region"],
        "on_r": sock_info["on_r"],
        "on_w": sock_info["on_w"],
        "ch_r": sock_info["ch_r"],
        "ch_w": sock_info["ch_w"],
        "lock": asyncio.Lock(),
        "busy": False,
        "worker_id": 0,
    }


async def ensure_sockets(acc):
    on_w = acc.get("on_w")
    ch_w = acc.get("ch_w")
    on_ok = bool(on_w and not on_w.is_closing())
    ch_ok = bool(ch_w and not ch_w.is_closing())
    if on_ok and ch_ok:
        return True

    await close_acc(acc)
    uid = acc.get("uid")
    pwd = acc.get("password")
    if not uid or not pwd:
        return False

    data = await login_one(uid, pwd)
    if not data:
        return False
    try:
        sock_info = await connect_sockets_from_login(data)
    except Exception:
        return False

    acc.update(sock_info)
    return bool(acc.get("on_w") and not acc["on_w"].is_closing())


async def login_with_retry(uid, password):
    for _ in range(1, LOGIN_RETRY + 1):
        try:
            acc = await setup_acc(uid, password)
            if acc:
                return acc
        except Exception:
            pass
        await asyncio.sleep(0.35)

    removed = await remove_from_json(uid)
    log_login(uid, False, f"fail {LOGIN_RETRY}x → {'removed' if removed else 'keep'}")
    return None


async def close_acc(acc):
    for w_key in ("on_w", "ch_w"):
        w = acc.get(w_key)
        if w:
            try:
                w.close()
            except Exception:
                pass


async def read_0500(reader, timeout=1.2):
    if not reader:
        return {}
    buf = b""
    start = time.monotonic()
    best = {}
    while (time.monotonic() - start) < timeout:
        rem = max(0.03, timeout - (time.monotonic() - start))
        try:
            chunk = await asyncio.wait_for(reader.read(8192), timeout=min(0.22, rem))
        except asyncio.TimeoutError:
            if best.get("squad_code"):
                return best
            continue
        except Exception:
            break
        if not chunk:
            break
        buf += chunk
        while len(buf) >= 5:
            plen = int.from_bytes(buf[2:5], "big")
            if plen <= 0 or plen > 1000000:
                buf = b""
                break
            total = 5 + plen
            if len(buf) < total:
                break
            pkt = buf[:total]
            buf = buf[total:]
            if pkt[:2].hex() == "0500" and len(pkt) > 100:
                info = ttoan.parse_0500(pkt)
                if info.get("squad_code") and info.get("owner_uid"):
                    return info
                if info.get("squad_code") and not best.get("squad_code"):
                    best = info
                if info.get("owner_uid") and not best.get("owner_uid"):
                    best = info
    return best


async def heartbeat_loop(accounts_ref, stop_evt):
    while not stop_evt.is_set():
        for acc in list(accounts_ref):
            for w_key in ("on_w", "ch_w"):
                w = acc.get(w_key)
                if w and not w.is_closing():
                    try:
                        w.write(KA_BYTES)
                        await asyncio.wait_for(w.drain(), timeout=1.5)
                    except Exception:
                        pass
        try:
            await asyncio.wait_for(stop_evt.wait(), timeout=HEARTBEAT_INTERVAL)
            return
        except asyncio.TimeoutError:
            pass


async def rotate_team(acc):
    if not await ensure_sockets(acc):
        return None
    on_r, on_w = acc["on_r"], acc["on_w"]
    acc_id, rc, key, iv = acc["acc_id"], acc["rc"], acc["key"], acc["iv"]
    if not on_w or on_w.is_closing():
        return None

    try:
        on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
        await asyncio.wait_for(on_w.drain(), timeout=1.5)
        await asyncio.sleep(T_LEAVE_OLD)
    except Exception:
        return None

    try:
        idc = ttoan.get_idc(acc["region"])
        create_pkt = ttoan.create_team(4, rc, idc, acc["region"], key, iv)
        on_w.write(create_pkt)
        await asyncio.wait_for(on_w.drain(), timeout=1.5)
    except Exception:
        return None

    info = await read_0500(on_r, timeout=READ_0500_ROTATE_TIMEOUT)
    if not info or not info.get("squad_code"):
        return None

    code = info["squad_code"]
    try:
        on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
        await asyncio.wait_for(on_w.drain(), timeout=1.0)
        await asyncio.sleep(0.02)
    except Exception:
        pass
    return code


async def leader_rotator(leader_idx, accounts_ref, stop_evt):
    while not stop_evt.is_set():
        candidates = [a for a in accounts_ref if not a.get("busy") and not a["lock"].locked()]
        if not candidates:
            await asyncio.sleep(0.2)
            continue

        acc = random.choice(candidates)
        try:
            acc["busy"] = True
            leader_uids_global.add(acc["acc_id"])
            async with acc["lock"]:
                code = await rotate_team(acc)
            if code:
                async with STATE.codes_lock:
                    STATE.codes[leader_idx] = code
                STATE.code_generation += 1
                log_rotator(leader_idx, code)
        except Exception:
            pass
        finally:
            leader_uids_global.discard(acc["acc_id"])
            acc["busy"] = False

        try:
            await asyncio.wait_for(stop_evt.wait(), timeout=ROTATOR_INTERVAL)
            return
        except asyncio.TimeoutError:
            pass


async def leader_supervisor(accounts_ref, stop_evt):
    tasks = {}
    while not stop_evt.is_set():
        n_acc = len(accounts_ref)
        n_leader = compute_leader_count(n_acc)

        for idx in list(tasks.keys()):
            if idx >= n_leader:
                tasks[idx].cancel()
                try:
                    await tasks[idx]
                except Exception:
                    pass
                del tasks[idx]
                async with STATE.codes_lock:
                    STATE.codes.pop(idx, None)

        for idx in range(n_leader):
            if idx not in tasks or tasks[idx].done():
                tasks[idx] = asyncio.create_task(leader_rotator(idx, accounts_ref, stop_evt))

        await asyncio.sleep(LEADER_SUPERVISOR_INTERVAL)
    for t in tasks.values():
        if not t.done():
            t.cancel()


async def try_join_once(acc, candidate, read_timeout=READ_0500_PROBE_TIMEOUT):
    on_r, on_w = acc["on_r"], acc["on_w"]
    acc_id, rc, key, iv = acc["acc_id"], acc["rc"], acc["key"], acc["iv"]
    if not on_w or on_w.is_closing():
        if not await ensure_sockets(acc):
            return False, None
        on_r, on_w = acc["on_r"], acc["on_w"]

    try:
        on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
        await asyncio.wait_for(on_w.drain(), timeout=0.9)
        await asyncio.sleep(T_LEAVE_OLD)
    except Exception:
        await close_acc(acc)
        return False, None

    try:
        on_w.write(ttoan.join_code(candidate, rc, key, iv))
        await asyncio.wait_for(on_w.drain(), timeout=0.9)
    except Exception:
        await close_acc(acc)
        return False, None

    info = await read_0500(on_r, timeout=read_timeout)
    if not info or not info.get("owner_uid"):
        return False, None
    if info.get("squad_code") and info.get("squad_code") != candidate:
        return False, None
    return True, info


async def do_chat_and_ghost(acc, info, cfg, custom_chat=None):
    on_w = acc["on_w"]
    ch_w = acc["ch_w"]
    acc_id, rc, key, iv = acc["acc_id"], acc["rc"], acc["key"], acc["iv"]
    owner = int(info.get("owner_uid"))
    chat_int = info.get("chat_code_int", 0)
    chat_channel = info.get("chat_channel", "")
    secret_code = info.get("secret_code", "")
    msg_text = custom_chat if custom_chat is not None else cfg["chat"]

    chat_ok = False
    ghost_ok = False

    auth_val = str(chat_int) if chat_int else chat_channel
    if ch_w and not ch_w.is_closing() and auth_val and owner:
        try:
            ch_w.write(ttoan.auth_chat(3, owner, auth_val, key, iv))
            await asyncio.wait_for(ch_w.drain(), timeout=0.8)
            await asyncio.sleep(T_AUTH_CHAT)
            chat_pkt = ttoan.send_chat_squad(msg_text, owner, 0, key, iv)
            if chat_pkt:
                ch_w.write(chat_pkt)
                await asyncio.wait_for(ch_w.drain(), timeout=0.8)
                chat_ok = True
                await asyncio.sleep(T_CHAT_SEND)
        except Exception:
            chat_ok = False

    try:
        on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
        await asyncio.wait_for(on_w.drain(), timeout=0.8)
        await asyncio.sleep(T_EXIT)
    except Exception:
        pass

    if ch_w and not ch_w.is_closing() and owner:
        try:
            ch_w.write(ttoan.quit_chat(owner, key, iv))
            await asyncio.wait_for(ch_w.drain(), timeout=0.6)
            await asyncio.sleep(T_QUIT)
        except Exception:
            pass

    if on_w and not on_w.is_closing() and owner and secret_code:
        try:
            ghost_pkt = ttoan.ghost_name(owner, cfg["ghost"], secret_code, key, iv)
            on_w.write(ghost_pkt)
            await asyncio.wait_for(on_w.drain(), timeout=0.8)
            ghost_ok = True
            await asyncio.sleep(T_GHOST_SEND)
        except Exception:
            ghost_ok = False

    return chat_ok, ghost_ok


async def pick_candidate(codes, codes_set):
    code_base = random.choice(codes)
    suffix = code_base[-2:]
    async with STATE.failed_lock:
        for _ in range(15):
            first5 = f"{random.randint(0, 99999):05d}"
            candidate = f"{first5}{suffix}"
            if candidate != code_base and candidate not in codes_set and candidate not in STATE.failed_codes:
                return candidate
    return f"{random.randint(0, 99999):05d}{suffix}"


async def spam_cycle(acc, cfg, worker_id):
    async with STATE.codes_lock:
        codes = list(STATE.codes.values())
    if not codes:
        return "no_code"

    codes_set = set(codes)
    my_gen = STATE.code_generation
    nick = acc.get("nickname", acc["uid"][:10])
    local_attempts = 0

    for _ in range(MAX_TRIES_PER_GEN):
        if STATE.code_generation != my_gen:
            return "gen_changed"

        candidate = await pick_candidate(codes, codes_set)
        STATE.total_join_attempts += 1
        local_attempts += 1

        t0 = time.monotonic()
        ok, info = await try_join_once(acc, candidate, read_timeout=READ_0500_PROBE_TIMEOUT)

        if not ok:
            STATE.total_join_fail += 1
            async with STATE.failed_lock:
                if len(STATE.failed_codes) >= MAX_FAILED_CACHE:
                    STATE.failed_codes.clear()
                STATE.failed_codes.add(candidate)

            if local_attempts % PROBE_LOG_EVERY == 0:
                log_join(worker_id, nick, candidate, False, f"miss #{STATE.total_join_fail}")
            continue

        if not info.get("secret_code") or not info.get("owner_uid"):
            extra = await read_0500(acc.get("on_r"), timeout=max(0.2, READ_0500_HIT_TIMEOUT - (time.monotonic() - t0)))
            if extra:
                merged = dict(info)
                for k, v in extra.items():
                    if v and not merged.get(k):
                        merged[k] = v
                info = merged

        chat_ok, ghost_ok = False, False
        if (time.monotonic() - t0) < MAX_ACTION_CYCLE_SEC:
            chat_ok, ghost_ok = await asyncio.wait_for(
                do_chat_and_ghost(acc, info, cfg),
                timeout=max(0.3, MAX_ACTION_CYCLE_SEC - (time.monotonic() - t0)),
            )

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        if chat_ok:
            STATE.total_spam_sent += 1
        else:
            STATE.total_chat_failed += 1

        if ghost_ok:
            STATE.total_ghost_sent += 1
        else:
            STATE.total_ghost_failed += 1

        detail = "+".join([x for x, k in [("chat", chat_ok), ("ghost", ghost_ok)] if k]) or "join"
        record_join_hit(candidate, nick, worker_id=worker_id, detail=detail, elapsed_ms=elapsed_ms)
        log_join(worker_id, nick, candidate, True, f"{detail} ({elapsed_ms}ms) | HIT#{STATE.total_join_success}")
        return "success"

    return "exhausted"


async def worker_loop(acc, worker_id, cfg, stop_evt):
    acc["worker_id"] = worker_id
    while not stop_evt.is_set():
        async with STATE.codes_lock:
            has_codes = bool(STATE.codes)
        if not has_codes:
            await asyncio.sleep(0.15)
            continue
        if acc.get("busy"):
            await asyncio.sleep(0.01)
            continue

        acc["busy"] = True
        try:
            async with acc["lock"]:
                await spam_cycle(acc, cfg, worker_id)
        except asyncio.TimeoutError:
            termux_print(
                f"{C.GRAY}{ts()}{C.RESET} {C.YELLOW}[W{worker_id:03d}] cycle timeout (<3s guard){C.RESET}",
                tag=f"W{worker_id:03d}",
                level="warn",
            )
        except Exception as e:
            termux_print(
                f"{C.GRAY}{ts()}{C.RESET} {C.RED}[W{worker_id:03d}] err: {type(e).__name__}{C.RESET}",
                tag=f"W{worker_id:03d}",
                level="err",
            )
        finally:
            acc["busy"] = False
        await asyncio.sleep(MEMBER_WAIT_AFTER_OUT)


async def stats_loop(stop_evt):
    while not stop_evt.is_set():
        try:
            await asyncio.wait_for(stop_evt.wait(), timeout=STATS_INTERVAL)
            return
        except asyncio.TimeoutError:
            print_stats()


async def api_ping_loop(stop_evt):
    timeout = ClientTimeout(
        total=30.0,
        connect=10.0,
        sock_connect=10.0,
        sock_read=20.0,
    )

    async with ClientSession(timeout=timeout) as session:
        while not stop_evt.is_set():
            started = time.monotonic()

            try:
                async with session.get(API_PING_URL, allow_redirects=True) as resp:
                    elapsed = (time.monotonic() - started) * 1000
                    await resp.read()
                    if 200 <= resp.status < 300:
                        termux_print(
                            f"{C.GRAY}{ts()}{C.RESET} {C.CYAN}[API]{C.RESET} GET {API_PING_URL} → {C.GREEN}{resp.status}{C.RESET} ({elapsed:.0f}ms)",
                            tag="API",
                            level="ok",
                        )
                    else:
                        termux_print(
                            f"{C.YELLOW}[API] HTTP {resp.status} ({elapsed:.0f}ms){C.RESET}",
                            tag="API",
                            level="warn",
                        )
            except asyncio.CancelledError:
                return
            except asyncio.TimeoutError:
                termux_print(f"{C.RED}[API] Timeout 30s: {API_PING_URL}{C.RESET}", tag="API", level="err")
            except Exception as e:
                termux_print(f"{C.RED}[API] {type(e).__name__}: {e}{C.RESET}", tag="API", level="err")

            try:
                await asyncio.wait_for(stop_evt.wait(), timeout=API_PING_INTERVAL)
                return
            except asyncio.TimeoutError:
                pass


async def file_watcher(accounts_ref, spawn_worker, login_sem, stop_evt):
    known_uids = set()
    last_mtime = 0
    first_load = True
    worker_counter = [0]
    pending_logins = set()

    async def login_and_spawn(uid, pwd):
        try:
            async with login_sem:
                acc = await login_with_retry(uid, pwd)
            if acc and not stop_evt.is_set():
                accounts_ref.append(acc)
                worker_counter[0] += 1
                wid = worker_counter[0]
                acc["worker_id"] = wid
                log_login(uid, True, acc["nickname"][:20])
                spawn_worker(acc, wid)
        finally:
            pending_logins.discard(uid)

    while not stop_evt.is_set():
        try:
            mtime = os.path.getmtime(AC_FILE)
        except Exception:
            await asyncio.sleep(WATCH_INTERVAL)
            continue

        if mtime == last_mtime:
            await asyncio.sleep(WATCH_INTERVAL)
            continue
        last_mtime = mtime

        try:
            with open(AC_FILE, "r", encoding="utf-8") as f:
                accs = json.load(f)
        except Exception:
            await asyncio.sleep(WATCH_INTERVAL)
            continue

        slots = MAX_ACCOUNTS - len(accounts_ref) - len(pending_logins)
        if slots <= 0:
            await asyncio.sleep(WATCH_INTERVAL)
            continue

        new_accs = [(u, p) for u, p in accs.items() if u not in known_uids and u not in pending_logins][:slots]
        if not new_accs:
            await asyncio.sleep(WATCH_INTERVAL)
            continue

        if first_load:
            termux_print(
                f"{C.GRAY}{ts()}{C.RESET} {C.CYAN}[WATCH]{C.RESET} load {len(new_accs)} acc từ {AC_FILENAME} → login song song",
                tag="WATCH",
                level="info",
                force_console=True,
            )
            first_load = False
        else:
            termux_print(
                f"{C.GRAY}{ts()}{C.RESET} {C.YELLOW}[WATCH]{C.RESET} +{len(new_accs)} acc mới từ {AC_FILENAME} → login",
                tag="WATCH",
                level="warn",
                force_console=True,
            )

        for uid, pwd in new_accs:
            known_uids.add(uid)
            pending_logins.add(uid)
            asyncio.create_task(login_and_spawn(uid, pwd))

        await asyncio.sleep(WATCH_INTERVAL)


def build_bots_snapshot():
    bots = []
    idle_count = 0
    busy_count = 0
    chat_ready = 0

    for idx, acc in enumerate(accounts_ref_global, start=1):
        on_w = acc.get("on_w")
        ch_w = acc.get("ch_w")
        has_online = bool(on_w and not on_w.is_closing())
        has_chat = bool(ch_w and not ch_w.is_closing())
        is_busy = bool(acc.get("busy") or (acc.get("lock") and acc["lock"].locked()))
        is_leader = acc.get("acc_id") in leader_uids_global

        if not has_online:
            status = "offline"
        elif is_busy:
            status = "busy"
            busy_count += 1
        else:
            status = "online"
            idle_count += 1

        if has_chat:
            chat_ready += 1

        bots.append({
            "index": acc.get("worker_id") or idx,
            "uid": str(acc.get("uid", "")),
            "acc_id": acc.get("acc_id"),
            "nickname": acc.get("nickname", ""),
            "region": acc.get("region", "VN"),
            "has_online": has_online,
            "has_chat": has_chat,
            "busy": is_busy,
            "status": status,
            "is_leader": is_leader,
        })

    return bots, idle_count, busy_count, chat_ready


# ==========================================
# API NỘI BỘ
# ==========================================
async def handle_index_or_panel(request):
    if os.path.exists(INDEX_FILE):
        with open(INDEX_FILE, "r", encoding="utf-8") as f:
            return web.Response(text=f.read(), content_type="text/html", charset="utf-8")
    return web.Response(text="<h1>Thiếu file index.html</h1>", status=404, content_type="text/html")


async def handle_stats(request):
    elapsed = time.time() - STATE.start_time
    bots, idle_count, busy_count, chat_ready = build_bots_snapshot()
    return web.json_response({
        "ok": True,
        "bot_online": len(accounts_ref_global),
        "idle_bots": idle_count,
        "busy_bots": busy_count,
        "chat_ready_bots": chat_ready,
        "leaders": len(STATE.codes),
        "codes": STATE.codes,
        "gen": STATE.code_generation,
        "join_success": STATE.total_join_success,
        "join_fail": STATE.total_join_fail,
        "join_attempts": STATE.total_join_attempts,
        "spam_sent": STATE.total_spam_sent,
        "chat_failed": STATE.total_chat_failed,
        "ghost_sent": STATE.total_ghost_sent,
        "ghost_failed": STATE.total_ghost_failed,
        "last_joined_code": STATE.last_joined_code,
        "last_joined_at": STATE.last_joined_at,
        "last_joined_bot": STATE.last_joined_bot,
        "recent_joins": list(STATE.recent_joins),
        "uptime": format_uptime(elapsed),
        "uptime_sec": int(elapsed),
        "bots": bots,
        "logs": list(STATE.logs),
    })


async def send_to_teamcode(tc: str, custom_msg: str | None = None, log_tag: str = "CHAT"):
    candidates = [a for a in accounts_ref_global if not a.get("busy") and not a["lock"].locked()]
    if not candidates:
        return 200, {"ok": False, "msg": "no free bot"}

    acc = random.choice(candidates)
    cfg = load_config()
    msg_sent = custom_msg if custom_msg is not None else cfg["chat"]
    acc["busy"] = True
    try:
        async with acc["lock"]:
            t0 = time.monotonic()
            await ensure_sockets(acc)
            on_r, on_w = acc["on_r"], acc["on_w"]
            acc_id, rc, key, iv = acc["acc_id"], acc["rc"], acc["key"], acc["iv"]
            try:
                on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
                await asyncio.wait_for(on_w.drain(), timeout=0.9)
                await asyncio.sleep(T_LEAVE_OLD)
            except Exception:
                pass
            try:
                on_w.write(ttoan.join_code(tc, rc, key, iv))
                await asyncio.wait_for(on_w.drain(), timeout=0.9)
            except Exception as e:
                return 200, {"ok": False, "msg": f"join err: {e}"}

            info = await read_0500(on_r, timeout=min(1.6, MAX_ACTION_CYCLE_SEC))
            if not info or not info.get("owner_uid"):
                try:
                    on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
                    await asyncio.wait_for(on_w.drain(), timeout=0.6)
                except Exception:
                    pass
                return 200, {"ok": False, "msg": "không bắt được owner"}

            owner = int(info.get("owner_uid"))
            squad_code = info.get("squad_code", "")
            rem_budget = max(0.3, MAX_ACTION_CYCLE_SEC - (time.monotonic() - t0))
            chat_ok, ghost_ok = await asyncio.wait_for(
                do_chat_and_ghost(acc, info, cfg, custom_chat=msg_sent),
                timeout=rem_budget,
            )
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            if chat_ok:
                STATE.total_spam_sent += 1
            else:
                STATE.total_chat_failed += 1
            if ghost_ok:
                STATE.total_ghost_sent += 1
            else:
                STATE.total_ghost_failed += 1

            detail = "+".join([x for x, k in [("chat", chat_ok), ("ghost", ghost_ok)] if k]) or "join"
            record_join_hit(
                tc,
                acc.get("nickname", ""),
                worker_id=acc.get("worker_id", 0),
                detail=f"{log_tag.lower()}:{detail}",
                elapsed_ms=elapsed_ms,
            )

            termux_print(
                f"{C.GRAY}{ts()}{C.RESET} {C.CYAN}[{log_tag}]{C.RESET} TC={tc} → chat={'OK' if chat_ok else 'FAIL'}, ghost={'OK' if ghost_ok else 'FAIL'} (owner={owner}, {elapsed_ms}ms)",
                tag=log_tag,
                level="ok" if (chat_ok or ghost_ok) else "warn",
                force_console=True,
            )
            return 200, {
                "ok": True,
                "uid": str(acc["uid"]),
                "acc_id": acc_id,
                "nickname": acc.get("nickname", ""),
                "teamcode": tc,
                "owner_uid": owner,
                "squad_code": squad_code,
                "chat_sent": chat_ok,
                "ghost_sent": ghost_ok,
                "message_sent": msg_sent,
                "elapsed_ms": elapsed_ms,
            }
    finally:
        acc["busy"] = False


async def handle_chat(request):
    tc = request.query.get("tc", "").strip()
    if not tc or not tc.isdigit():
        return web.json_response({"ok": False, "msg": "Format: /chat?tc=1234567"})
    async with CHAT_LOCK:
        status, payload = await send_to_teamcode(tc, None, "CHAT")
        return web.json_response(payload, status=status)


async def handle_ghost(request):
    tc = request.query.get("tc", "").strip()
    if not tc or not tc.isdigit():
        return web.json_response({"ok": False, "msg": "Format: /ghost?tc=1234567"})
    async with GHOST_LOCK:
        status, payload = await send_to_teamcode(tc, None, "GHOST")
        return web.json_response(payload, status=status)


async def handle_test_chat(request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    tc = str(body.get("tc", request.query.get("tc", ""))).strip()
    raw_msg = body.get("message", request.query.get("message"))
    custom_msg = str(raw_msg).strip() if raw_msg is not None and str(raw_msg).strip() != "" else None
    if not tc or not tc.isdigit():
        return web.json_response({"ok": False, "msg": "TeamCode phải là dãy chữ số"}, status=400)
    async with CHAT_LOCK:
        status, payload = await send_to_teamcode(tc, custom_msg, "TEST_CHAT")
        return web.json_response(payload, status=status)


async def start_http_server():
    app = web.Application()
    app.router.add_get("/", handle_index_or_panel)
    app.router.add_get("/panel", handle_index_or_panel)
    app.router.add_get("/index.html", handle_index_or_panel)
    app.router.add_get("/stats", handle_stats)
    app.router.add_get("/chat", handle_chat)
    app.router.add_get("/ghost", handle_ghost)
    app.router.add_post("/test_chat", handle_test_chat)
    app.router.add_get("/test_chat", handle_test_chat)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, HTTP_HOST, HTTP_PORT)
    await site.start()
    termux_print(f"{C.GREEN}[HTTP]{C.RESET} Panel: http://127.0.0.1:{HTTP_PORT}/", tag="HTTP", level="ok", force_console=True)
    termux_print(f"{C.GREEN}[HTTP]{C.RESET} Chat:  http://127.0.0.1:{HTTP_PORT}/chat?tc=TEAMCODE", tag="HTTP", level="ok", force_console=True)
    termux_print(f"{C.GREEN}[HTTP]{C.RESET} Ghost: http://127.0.0.1:{HTTP_PORT}/ghost?tc=TEAMCODE", tag="HTTP", level="ok", force_console=True)


async def main():
    global stop_flag, accounts_ref_global
    cfg = load_config()

    accs = load_accounts()
    termux_print(f"{C.CYAN}[ACC]{C.RESET} {len(accs)} acc trong {AC_FILENAME}", tag="ACC", level="info", force_console=True)
    termux_print(
        f"{C.CYAN}[CFG]{C.RESET} Chat: {cfg['chat'][:60].replace(chr(10), ' | ')} | Ghost: {cfg['ghost'][:60].replace(chr(10), ' | ')}",
        tag="CFG",
        level="info",
        force_console=True,
    )
    termux_print(f"{C.MAGENTA}[SYS]{C.RESET} Full bot chạy liên tục · Mục tiêu 1 chu trình <= 3s", tag="SYS", level="rotator", force_console=True)
    termux_print(f"{C.MAGENTA}[SYS]{C.RESET} Đổi code mỗi {ROTATOR_INTERVAL}s", tag="SYS", level="rotator", force_console=True)
    termux_print(f"{C.MAGENTA}[SYS]{C.RESET} API ping: {API_PING_URL} mỗi {int(API_PING_INTERVAL)}s", tag="SYS", level="info", force_console=True)

    stop_evt = asyncio.Event()
    stop_flag = stop_evt
    accounts_ref = []
    accounts_ref_global = accounts_ref
    login_sem = asyncio.Semaphore(MAX_CONCURRENT_LOGIN)
    worker_tasks = []

    def spawn_worker(acc, wid):
        t = asyncio.create_task(worker_loop(acc, wid, cfg, stop_evt))
        worker_tasks.append(t)

    watcher_task = asyncio.create_task(file_watcher(accounts_ref, spawn_worker, login_sem, stop_evt))
    supervisor_task = asyncio.create_task(leader_supervisor(accounts_ref, stop_evt))
    hb_task = asyncio.create_task(heartbeat_loop(accounts_ref, stop_evt))
    stats_task = asyncio.create_task(stats_loop(stop_evt))
    api_task = asyncio.create_task(api_ping_loop(stop_evt))

    try:
        await start_http_server()
    except Exception as e:
        termux_print(f"{C.RED}[HTTP] Không start được: {e}{C.RESET}", tag="HTTP", level="err", force_console=True)

    try:
        await asyncio.gather(watcher_task, supervisor_task, hb_task, stats_task, api_task, return_exceptions=True)
    except asyncio.CancelledError:
        pass
    finally:
        stop_evt.set()
        for t in [watcher_task, supervisor_task, hb_task, stats_task, api_task] + worker_tasks:
            if not t.done():
                t.cancel()
        for acc in accounts_ref:
            close_acc_sync(acc)
        print_stats()


def close_acc_sync(acc):
    for w_key in ("on_w", "ch_w"):
        w = acc.get(w_key)
        if w:
            try:
                w.close()
            except Exception:
                pass


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print(f"\n{C.YELLOW}[CTRL+C]{C.RESET}")
