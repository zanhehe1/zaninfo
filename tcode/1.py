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
MAX_CONCURRENT_LOGIN = 50
LOGIN_RETRY = 3

MEMBER_WAIT_AFTER_OUT = 0.05
LEAVE_WAIT = 1.0
HEARTBEAT_INTERVAL = 8.0
KA_BYTES = bytes.fromhex("0215")

ROTATOR_INTERVAL = 15.0
LEADER_SUPERVISOR_INTERVAL = 5.0
MAX_TRIES_PER_GEN = 50
MAX_FAILED_CACHE = 5000
MAX_WEB_LOGS = 2000
STATS_INTERVAL = 60.0
WATCH_INTERVAL = 0.5

API_PING_URL = "https://zanhahadcm.onrender.com/stats"
API_PING_INTERVAL = 300.0

T_LEAVE_OLD = 0.2
T_AUTH_CHAT = 0.1
T_CHAT_SEND = 0.15
T_EXIT = 0.05
T_QUIT = 0.03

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
    start_time = time.time()

    logs = deque(maxlen=MAX_WEB_LOGS)
    log_seq = 0


stop_flag = None
file_lock = asyncio.Lock()
accounts_ref_global = []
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


def termux_print(ansi_line: str, tag: str = "SYS", level: str = "info"):
    print(ansi_line, flush=True)
    push_log(tag, ansi_line, level)


def format_uptime(seconds: float) -> str:
    sec = max(0, int(seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def compute_leader_count(n_acc):
    if n_acc <= 0:
        return 0
    if n_acc < 50:
        return 1
    return min(8, (n_acc // 1000) + 1)


def ts():
    return time.strftime("%H:%M:%S")


def get_leader_indices():
    n_acc = len(accounts_ref_global)
    n_leader = compute_leader_count(n_acc)
    with_codes = set(STATE.codes.keys())
    return {idx for idx in range(n_leader) if idx in with_codes}


def build_bot_list():
    leader_set = get_leader_indices()
    bots = []
    for idx, acc in enumerate(accounts_ref_global):
        ch_w = acc.get("ch_w")
        on_w = acc.get("on_w")
        has_chat = bool(ch_w and not ch_w.is_closing())
        has_online = bool(on_w and not on_w.is_closing())
        is_busy = bool(acc.get("busy")) or bool(acc["lock"].locked())
        is_leader = idx in leader_set
        status = "busy" if is_busy else ("online" if has_online else "offline")
        bots.append({
            "index": idx + 1,
            "uid": str(acc.get("uid", "")),
            "acc_id": str(acc.get("acc_id", "")),
            "nickname": str(acc.get("nickname", "")),
            "region": str(acc.get("region", "VN")),
            "status": status,
            "busy": is_busy,
            "has_online": has_online,
            "has_chat": has_chat,
            "is_leader": is_leader,
        })
    return bots


def log_rotator(leader_idx, code):
    suffix = code[-2:] if len(code) >= 2 else code
    termux_print(
        f"{C.GRAY}{ts()}{C.RESET} {C.MAGENTA}[L{leader_idx+1}]{C.RESET} → {C.BOLD}{code}{C.RESET} (giữ 2 số cuối: {C.GREEN}{suffix}{C.RESET})",
        tag=f"L{leader_idx+1}",
        level="rotator",
    )


def log_login(uid, ok, nick=""):
    if ok:
        total = len(accounts_ref_global)
        termux_print(
            f"{C.GRAY}{ts()}{C.RESET} {C.GREEN}[LOGIN]{C.RESET} {uid} {C.GREEN}✓{C.RESET} {nick} {C.CYAN}| BOT [{total}]{C.RESET}",
            tag="LOGIN",
            level="ok",
        )
    else:
        termux_print(
            f"{C.GRAY}{ts()}{C.RESET} {C.RED}[LOGIN]{C.RESET} {uid} {C.RED}✗ {nick}{C.RESET}",
            tag="LOGIN",
            level="err",
        )


def log_join(worker_id, nick, code, ok, detail=""):
    if not ok:
        return
    wtag = f"[W{worker_id:03d}]"
    nk = nick[:10].ljust(10)
    termux_print(
        f"{C.GRAY}{ts()}{C.RESET} {C.GREEN}{wtag} {nk} {code}  ✓  {detail}{C.RESET}",
        tag=f"W{worker_id:03d}",
        level="ok",
    )


def print_stats():
    elapsed = time.time() - STATE.start_time
    uptime_str = format_uptime(elapsed)
    rate = (STATE.total_join_success / STATE.total_join_attempts * 100) if STATE.total_join_attempts > 0 else 0
    codes_str = ", ".join(STATE.codes[k] for k in sorted(STATE.codes)) or "-"
    suffixes_str = ", ".join(STATE.codes[k][-2:] for k in sorted(STATE.codes) if len(STATE.codes[k]) >= 2) or "-"
    code_per_hour = STATE.total_join_success / max(elapsed, 1) * 3600
    print()
    print(f"{C.CYAN}{'='*64}{C.RESET}")
    print(f"{C.CYAN}|{C.RESET} BOT online: {C.GREEN}{len(accounts_ref_global)}{C.RESET}")
    print(f"{C.CYAN}|{C.RESET} Leaders: {len(STATE.codes)}   Gen: {STATE.code_generation}")
    print(f"{C.CYAN}|{C.RESET} Codes: {codes_str} (2 số cuối: {suffixes_str})")
    print(f"{C.CYAN}|{C.RESET} Join: {C.GREEN}{STATE.total_join_success}{C.RESET}/{STATE.total_join_attempts} ({rate:.0f}%)   Fail: {C.RED}{STATE.total_join_fail}{C.RESET}")
    print(f"{C.CYAN}|{C.RESET} Chat OK: {C.GREEN}{STATE.total_spam_sent}{C.RESET}   Chat Fail: {C.RED}{STATE.total_chat_failed}{C.RESET}")
    print(f"{C.CYAN}|{C.RESET} Ghost OK: {C.GREEN}{STATE.total_ghost_sent}{C.RESET}   Ghost Fail: {C.RED}{STATE.total_ghost_failed}{C.RESET}   Code/giờ: {C.YELLOW}{code_per_hour:.0f}{C.RESET}")
    print(f"{C.CYAN}|{C.RESET} Uptime: {uptime_str}")
    print(f"{C.CYAN}{'='*64}{C.RESET}")
    print()
    push_log(
        "STATS",
        f"BOT={len(accounts_ref_global)} | Join={STATE.total_join_success}/{STATE.total_join_attempts} ({rate:.0f}%) | Fail={STATE.total_join_fail} | ChatOK={STATE.total_spam_sent} | ChatFail={STATE.total_chat_failed} | GhostOK={STATE.total_ghost_sent} | GhostFail={STATE.total_ghost_failed} | Uptime={uptime_str}",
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
    loop = asyncio.get_event_loop()
    try:
        data = await loop.run_in_executor(None, lambda: FreeFireAPI().get(f"{uid}:{password}"))
    except Exception:
        return None
    if not data or "account not found" in str(data):
        return None
    return data


async def setup_acc(uid, password):
    data = await login_one(uid, password)
    if not data:
        return None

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

    try:
        on_r, on_w = await asyncio.open_connection(gs["onlineip"], int(gs["onlineport"]))
        on_w.write(ttoan.build_online_auth(acc_id, token, login_time, key, iv))
        await on_w.drain()
        await asyncio.sleep(0.3)
    except Exception:
        return None

    ch_r = ch_w = None
    try:
        ch_r, ch_w = await asyncio.open_connection(gs["chatip"], int(gs["chatport"]))
        ch_w.write(ttoan.build_chat_auth(acc_id, token, login_time, key, iv))
        await ch_w.drain()
        await asyncio.sleep(0.3)
        ch_w.write(KA_BYTES)
        await ch_w.drain()
    except Exception:
        ch_r = ch_w = None

    return {
        "uid": uid,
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
        "lock": asyncio.Lock(),
        "busy": False,
    }


async def login_with_retry(uid, password):
    for _ in range(1, LOGIN_RETRY + 1):
        try:
            acc = await setup_acc(uid, password)
            if acc:
                return acc
        except Exception:
            pass
        await asyncio.sleep(1.0)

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


async def read_0500(reader, timeout=8.0):
    buf = b""
    start = time.time()
    best = {}
    while time.time() - start < timeout:
        try:
            chunk = await asyncio.wait_for(reader.read(8192), timeout=1.0)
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
                if info.get("squad_code"):
                    return info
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
                        await w.drain()
                    except Exception:
                        pass
        try:
            await asyncio.wait_for(stop_evt.wait(), timeout=HEARTBEAT_INTERVAL)
        except asyncio.TimeoutError:
            pass


async def rotate_team(acc):
    on_r, on_w = acc["on_r"], acc["on_w"]
    acc_id, rc, key, iv = acc["acc_id"], acc["rc"], acc["key"], acc["iv"]
    if not on_w or on_w.is_closing():
        return None

    try:
        on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
        await on_w.drain()
        await asyncio.sleep(T_LEAVE_OLD)
    except Exception:
        return None

    try:
        idc = ttoan.get_idc(acc["region"])
        create_pkt = ttoan.create_team(4, rc, idc, acc["region"], key, iv)
        on_w.write(create_pkt)
        await on_w.drain()
    except Exception:
        return None

    info = await read_0500(on_r, timeout=15.0)
    if not info or not info.get("squad_code"):
        return None

    code = info["squad_code"]
    try:
        on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
        await on_w.drain()
        await asyncio.sleep(0.2)
    except Exception:
        pass
    return code


async def leader_rotator(leader_idx, accounts_ref, stop_evt):
    while not stop_evt.is_set():
        candidates = [a for a in accounts_ref if not a.get("busy") and not a["lock"].locked()]
        if not candidates:
            await asyncio.sleep(1.0)
            continue

        acc = random.choice(candidates)
        try:
            acc["busy"] = True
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


async def try_join_once(acc, candidate):
    on_r, on_w = acc["on_r"], acc["on_w"]
    acc_id, rc, key, iv = acc["acc_id"], acc["rc"], acc["key"], acc["iv"]
    if not on_w or on_w.is_closing():
        return False, None

    try:
        on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
        await on_w.drain()
        await asyncio.sleep(T_LEAVE_OLD)
    except Exception:
        return False, None

    try:
        on_w.write(ttoan.join_code(candidate, rc, key, iv))
        await on_w.drain()
    except Exception:
        return False, None

    info = await read_0500(on_r, timeout=3.0)
    if not info or not info.get("owner_uid"):
        return False, None
    if info.get("squad_code", "") != candidate:
        return False, None
    return True, info


async def do_chat(acc, info, cfg):
    on_w = acc["on_w"]
    ch_w = acc["ch_w"]
    acc_id, rc, key, iv = acc["acc_id"], acc["rc"], acc["key"], acc["iv"]
    owner = int(info.get("owner_uid"))
    chat_int = info.get("chat_code_int", 0)
    chat_channel = info.get("chat_channel", "")
    secret_code = info.get("secret_code", "")

    chat_ok = False
    ghost_ok = False

    auth_val = str(chat_int) if chat_int else chat_channel
    if ch_w and not ch_w.is_closing() and auth_val and owner:
        try:
            ch_w.write(ttoan.auth_chat(3, owner, auth_val, key, iv))
            await ch_w.drain()
            await asyncio.sleep(T_AUTH_CHAT)
            chat_pkt = ttoan.send_chat_squad(cfg["chat"], owner, 0, key, iv)
            if chat_pkt:
                ch_w.write(chat_pkt)
                await ch_w.drain()
                chat_ok = True
                await asyncio.sleep(T_CHAT_SEND)
        except Exception:
            chat_ok = False

    try:
        on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
        await on_w.drain()
        await asyncio.sleep(T_EXIT)
    except Exception:
        pass

    if ch_w and not ch_w.is_closing() and owner:
        try:
            ch_w.write(ttoan.quit_chat(owner, key, iv))
            await ch_w.drain()
            await asyncio.sleep(T_QUIT)
        except Exception:
            pass

    if on_w and not on_w.is_closing() and owner and secret_code:
        try:
            ghost_pkt = ttoan.ghost_name(owner, cfg["ghost"], secret_code, key, iv)
            if ghost_pkt:
                on_w.write(ghost_pkt)
                await on_w.drain()
                ghost_ok = True
                await asyncio.sleep(0.15)
        except Exception:
            ghost_ok = False

    return chat_ok, ghost_ok


async def spam_cycle(acc, cfg, worker_id):
    async with STATE.codes_lock:
        codes = list(STATE.codes.values())
    if not codes:
        return "no_code"

    code_base = random.choice(codes)
    my_gen = STATE.code_generation
    suffix = code_base[-2:]
    nick = acc.get("nickname", acc["uid"][:10])

    for _ in range(MAX_TRIES_PER_GEN):
        if STATE.code_generation != my_gen:
            return "gen_changed"

        first5 = f"{random.randint(0, 99999):05d}"
        candidate = f"{first5}{suffix}"
        if candidate == code_base or candidate in codes:
            continue
        async with STATE.failed_lock:
            if candidate in STATE.failed_codes:
                continue

        STATE.total_join_attempts += 1
        ok, info = await try_join_once(acc, candidate)

        if not ok:
            STATE.total_join_fail += 1
            async with STATE.failed_lock:
                if len(STATE.failed_codes) >= MAX_FAILED_CACHE:
                    STATE.failed_codes.clear()
                STATE.failed_codes.add(candidate)
            continue

        STATE.total_join_success += 1
        chat_ok, ghost_ok = await do_chat(acc, info, cfg)
        if chat_ok:
            STATE.total_spam_sent += 1
        else:
            STATE.total_chat_failed += 1

        if ghost_ok:
            STATE.total_ghost_sent += 1
        else:
            STATE.total_ghost_failed += 1

        parts_detail = []
        parts_detail.append("chat_ok" if chat_ok else "chat_fail")
        parts_detail.append("ghost_ok" if ghost_ok else "ghost_fail")
        detail = ", ".join(parts_detail)
        log_join(worker_id, nick, candidate, True, detail)
        return "success"
    return "exhausted"


async def worker_loop(acc, worker_id, cfg, stop_evt):
    while not stop_evt.is_set():
        async with STATE.codes_lock:
            has_codes = bool(STATE.codes)
        if not has_codes:
            await asyncio.sleep(0.5)
            continue
        if acc.get("busy"):
            await asyncio.sleep(0.05)
            continue

        acc["busy"] = True
        try:
            async with acc["lock"]:
                await spam_cycle(acc, cfg, worker_id)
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
    timeout = ClientTimeout(total=30.0, connect=10.0, sock_connect=10.0, sock_read=20.0)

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
            )
            first_load = False
        else:
            termux_print(
                f"{C.GRAY}{ts()}{C.RESET} {C.YELLOW}[WATCH]{C.RESET} +{len(new_accs)} acc mới từ {AC_FILENAME} → login",
                tag="WATCH",
                level="warn",
            )

        for uid, pwd in new_accs:
            known_uids.add(uid)
            pending_logins.add(uid)
            asyncio.create_task(login_and_spawn(uid, pwd))

        await asyncio.sleep(WATCH_INTERVAL)


async def handle_index_or_panel(request):
    if os.path.exists(INDEX_FILE):
        with open(INDEX_FILE, "r", encoding="utf-8") as f:
            return web.Response(text=f.read(), content_type="text/html", charset="utf-8")
    return web.Response(text="<h1>Thiếu file index.html</h1>", status=404, content_type="text/html")


async def handle_stats(request):
    elapsed = time.time() - STATE.start_time
    bots = build_bot_list()
    busy_bots = sum(1 for b in bots if b["busy"])
    chat_ready_bots = sum(1 for b in bots if b["has_chat"])
    return web.json_response({
        "ok": True,
        "bot_online": len(accounts_ref_global),
        "busy_bots": busy_bots,
        "idle_bots": max(0, len(accounts_ref_global) - busy_bots),
        "chat_ready_bots": chat_ready_bots,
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
        "bots": bots,
        "uptime": format_uptime(elapsed),
        "uptime_sec": int(elapsed),
        "logs": list(STATE.logs),
    })


async def _run_single_target_action(tc: str, action_tag: str, lock: asyncio.Lock):
    async with lock:
        candidates = [a for a in accounts_ref_global if not a.get("busy") and not a["lock"].locked()]
        if not candidates:
            STATE.total_chat_failed += 1
            STATE.total_ghost_failed += 1
            termux_print(
                f"{C.GRAY}{ts()}{C.RESET} {C.RED}[{action_tag}]{C.RESET} TC={tc} → no free bot",
                tag=action_tag,
                level="err",
            )
            return False, {"ok": False, "msg": "no free bot"}

        acc = random.choice(candidates)
        cfg = load_config()
        acc["busy"] = True
        try:
            async with acc["lock"]:
                on_r, on_w = acc["on_r"], acc["on_w"]
                acc_id, rc, key, iv = acc["acc_id"], acc["rc"], acc["key"], acc["iv"]
                try:
                    on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
                    await on_w.drain()
                    await asyncio.sleep(T_LEAVE_OLD)
                except Exception:
                    pass
                try:
                    on_w.write(ttoan.join_code(tc, rc, key, iv))
                    await on_w.drain()
                except Exception as e:
                    STATE.total_chat_failed += 1
                    STATE.total_ghost_failed += 1
                    termux_print(
                        f"{C.GRAY}{ts()}{C.RESET} {C.RED}[{action_tag}]{C.RESET} TC={tc} → join err: {e}",
                        tag=action_tag,
                        level="err",
                    )
                    return False, {"ok": False, "msg": f"join err: {e}"}

                info = await read_0500(on_r, timeout=8.0)
                if not info or not info.get("owner_uid"):
                    STATE.total_chat_failed += 1
                    STATE.total_ghost_failed += 1
                    try:
                        on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
                        await on_w.drain()
                    except Exception:
                        pass
                    termux_print(
                        f"{C.GRAY}{ts()}{C.RESET} {C.RED}[{action_tag}]{C.RESET} TC={tc} → không bắt được owner",
                        tag=action_tag,
                        level="err",
                    )
                    return False, {"ok": False, "msg": "không bắt được owner"}

                owner = int(info.get("owner_uid"))
                squad_code = info.get("squad_code", "")
                chat_ok, ghost_ok = await do_chat(acc, info, cfg)

                if chat_ok:
                    STATE.total_spam_sent += 1
                else:
                    STATE.total_chat_failed += 1

                if ghost_ok:
                    STATE.total_ghost_sent += 1
                else:
                    STATE.total_ghost_failed += 1

                lvl = "ok" if (chat_ok or ghost_ok) else "err"
                termux_print(
                    f"{C.GRAY}{ts()}{C.RESET} {C.CYAN}[{action_tag}]{C.RESET} TC={tc} → chat={'OK' if chat_ok else 'FAIL'}, ghost={'OK' if ghost_ok else 'FAIL'} (owner={owner})",
                    tag=action_tag,
                    level=lvl,
                )
                return True, {
                    "ok": True,
                    "uid": str(acc_id),
                    "nickname": acc.get("nickname", ""),
                    "teamcode": tc,
                    "owner_uid": owner,
                    "squad_code": squad_code,
                    "chat_sent": chat_ok,
                    "chat_failed": not chat_ok,
                    "ghost_sent": ghost_ok,
                    "ghost_failed": not ghost_ok,
                }
        finally:
            acc["busy"] = False


async def handle_test_chat(request):
    try:
        body = await request.json() if request.body_exists else {}
    except Exception:
        body = {}

    tc = str(body.get("tc") or request.query.get("tc") or "").strip()
    custom_msg = body.get("message")
    if custom_msg is not None:
        custom_msg = str(custom_msg).strip()

    if not tc or not tc.isdigit():
        return web.json_response({"ok": False, "msg": "Teamcode phải là số hợp lệ."}, status=400)

    async with CHAT_LOCK:
        candidates = [a for a in accounts_ref_global if not a.get("busy") and not a["lock"].locked()]
        if not candidates:
            STATE.total_chat_failed += 1
            termux_print(
                f"{C.GRAY}{ts()}{C.RESET} {C.RED}[TEST_CHAT]{C.RESET} TC={tc} → không có bot rảnh",
                tag="TEST_CHAT",
                level="err",
            )
            return web.json_response({"ok": False, "msg": "Không có bot rảnh nào khả dụng."})

        acc = random.choice(candidates)
        cfg = load_config()
        chat_text = custom_msg if custom_msg else cfg["chat"]
        acc["busy"] = True
        try:
            async with acc["lock"]:
                on_r, on_w = acc["on_r"], acc["on_w"]
                ch_w = acc["ch_w"]
                acc_id, rc, key, iv = acc["acc_id"], acc["rc"], acc["key"], acc["iv"]

                if not on_w or on_w.is_closing():
                    STATE.total_chat_failed += 1
                    return web.json_response({"ok": False, "msg": "Bot mất kết nối online socket."})

                try:
                    on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
                    await on_w.drain()
                    await asyncio.sleep(T_LEAVE_OLD)
                except Exception:
                    pass

                try:
                    on_w.write(ttoan.join_code(tc, rc, key, iv))
                    await on_w.drain()
                except Exception as e:
                    STATE.total_chat_failed += 1
                    termux_print(
                        f"{C.GRAY}{ts()}{C.RESET} {C.RED}[TEST_CHAT]{C.RESET} TC={tc} → join err: {e}",
                        tag="TEST_CHAT",
                        level="err",
                    )
                    return web.json_response({"ok": False, "msg": f"Lỗi join team: {e}"})

                info = await read_0500(on_r, timeout=8.0)
                if not info or not info.get("owner_uid"):
                    STATE.total_chat_failed += 1
                    try:
                        on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
                        await on_w.drain()
                    except Exception:
                        pass
                    termux_print(
                        f"{C.GRAY}{ts()}{C.RESET} {C.RED}[TEST_CHAT]{C.RESET} TC={tc} → không bắt được owner",
                        tag="TEST_CHAT",
                        level="err",
                    )
                    return web.json_response({"ok": False, "msg": "Không bắt được thông tin squad / owner."})

                owner = int(info.get("owner_uid"))
                squad_code = info.get("squad_code", "")
                chat_int = info.get("chat_code_int", 0)
                chat_channel = info.get("chat_channel", "")
                auth_val = str(chat_int) if chat_int else chat_channel

                chat_ok = False
                chat_err = ""
                if ch_w and not ch_w.is_closing() and auth_val and owner:
                    try:
                        ch_w.write(ttoan.auth_chat(3, owner, auth_val, key, iv))
                        await ch_w.drain()
                        await asyncio.sleep(T_AUTH_CHAT)
                        chat_pkt = ttoan.send_chat_squad(chat_text, owner, 0, key, iv)
                        if chat_pkt:
                            ch_w.write(chat_pkt)
                            await ch_w.drain()
                            chat_ok = True
                            await asyncio.sleep(T_CHAT_SEND)
                        else:
                            chat_err = "Không tạo được packet chat."
                    except Exception as e:
                        chat_err = str(e)
                else:
                    chat_err = "Bot thiếu chat socket hoặc kênh chat."

                try:
                    on_w.write(ttoan.leave_team(acc_id, rc, key, iv))
                    await on_w.drain()
                    await asyncio.sleep(T_EXIT)
                except Exception:
                    pass

                if ch_w and not ch_w.is_closing() and owner:
                    try:
                        ch_w.write(ttoan.quit_chat(owner, key, iv))
                        await ch_w.drain()
                        await asyncio.sleep(T_QUIT)
                    except Exception:
                        pass

                if chat_ok:
                    STATE.total_spam_sent += 1
                else:
                    STATE.total_chat_failed += 1

                nick = acc.get("nickname", "")
                termux_print(
                    f"{C.GRAY}{ts()}{C.RESET} {C.CYAN}[TEST_CHAT]{C.RESET} Bot={nick} ({acc_id}) TC={tc} → chat={'OK' if chat_ok else 'FAIL'}",
                    tag="TEST_CHAT",
                    level="ok" if chat_ok else "err",
                )
                return web.json_response({
                    "ok": chat_ok,
                    "msg": "Đã gửi chat thử nghiệm thành công!" if chat_ok else (chat_err or "Gửi chat thất bại."),
                    "uid": str(acc.get("uid", acc_id)),
                    "acc_id": str(acc_id),
                    "nickname": nick,
                    "teamcode": tc,
                    "squad_code": squad_code,
                    "owner_uid": owner,
                    "message_sent": chat_text,
                    "chat_sent": chat_ok,
                    "chat_failed": not chat_ok,
                })
        finally:
            acc["busy"] = False


async def handle_chat(request):
    tc = request.query.get("tc", "").strip()
    if not tc or not tc.isdigit():
        return web.json_response({"ok": False, "msg": "Format: /chat?tc=1234567"})
    _, payload = await _run_single_target_action(tc, "CHAT", CHAT_LOCK)
    return web.json_response(payload)


async def handle_ghost(request):
    tc = request.query.get("tc", "").strip()
    if not tc or not tc.isdigit():
        return web.json_response({"ok": False, "msg": "Format: /ghost?tc=1234567"})
    _, payload = await _run_single_target_action(tc, "GHOST", GHOST_LOCK)
    return web.json_response(payload)


async def start_http_server():
    global HTTP_PORT
    app = web.Application()
    app.router.add_get("/", handle_index_or_panel)
    app.router.add_get("/panel", handle_index_or_panel)
    app.router.add_get("/index.html", handle_index_or_panel)
    app.router.add_get("/stats", handle_stats)
    app.router.add_get("/chat", handle_chat)
    app.router.add_post("/test_chat", handle_test_chat)
    app.router.add_get("/ghost", handle_ghost)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, HTTP_HOST, HTTP_PORT)
    await site.start()
    termux_print(f"{C.GREEN}[HTTP]{C.RESET} Panel: http://127.0.0.1:{HTTP_PORT}/", tag="HTTP", level="ok")
    termux_print(f"{C.GREEN}[HTTP]{C.RESET} Chat:  http://127.0.0.1:{HTTP_PORT}/chat?tc=TEAMCODE", tag="HTTP", level="ok")
    termux_print(f"{C.GREEN}[HTTP]{C.RESET} Ghost: http://127.0.0.1:{HTTP_PORT}/ghost?tc=TEAMCODE", tag="HTTP", level="ok")


async def main():
    global stop_flag, accounts_ref_global
    cfg = load_config()

    accs = load_accounts()
    if len(accs) > 0:
        termux_print(f"{C.CYAN}[ACC]{C.RESET} {len(accs)} acc trong {AC_FILENAME}", tag="ACC", level="info")
    else:
        termux_print(f"{C.CYAN}[ACC]{C.RESET} 0 acc trong {AC_FILENAME}", tag="ACC", level="info")

    termux_print(
        f"{C.CYAN}[CFG]{C.RESET} Chat: {cfg['chat'][:60].replace(chr(10), ' | ')} | Ghost: {cfg['ghost'][:60].replace(chr(10), ' | ')}",
        tag="CFG",
        level="info",
    )
    termux_print(f"{C.MAGENTA}[SYS]{C.RESET} Logic dò code: xxxxx[suffix] (1/100000)", tag="SYS", level="rotator")
    termux_print(f"{C.MAGENTA}[SYS]{C.RESET} Đổi code mỗi {ROTATOR_INTERVAL}s", tag="SYS", level="rotator")
    termux_print(f"{C.MAGENTA}[SYS]{C.RESET} API ping: {API_PING_URL} mỗi {int(API_PING_INTERVAL)}s", tag="SYS", level="info")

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
        termux_print(f"{C.RED}[HTTP] Không start được: {e}{C.RESET}", tag="HTTP", level="err")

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
