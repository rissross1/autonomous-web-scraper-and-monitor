import fcntl
import json
import logging
import os
import random
import re
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterator, List, Optional
from zoneinfo import ZoneInfo
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCK_DIR = os.path.join(BASE_DIR, "state", ".locks")
UK_TZ = ZoneInfo("Europe/London")

WARMUP_TABLE: Dict[int, Dict[str, tuple]] = {
    1: {"camo": (4, 7),   "posts": (1, 2), "promo": (0, 0),  "likes": (12, 22),  "rts": (0, 1), "sessions": (2, 3)},
    2: {"camo": (8, 12),  "posts": (1, 3), "promo": (1, 2),  "likes": (20, 32),  "rts": (1, 2), "sessions": (2, 3)},
    3: {"camo": (12, 17), "posts": (2, 4), "promo": (2, 3),  "likes": (30, 45),  "rts": (1, 3), "sessions": (3, 4)},
    4: {"camo": (16, 22), "posts": (2, 4), "promo": (3, 5),  "likes": (40, 55),  "rts": (1, 3), "sessions": (3, 4)},
    5: {"camo": (20, 27), "posts": (3, 5), "promo": (5, 7),  "likes": (55, 75),  "rts": (2, 4), "sessions": (3, 4)},
    6: {"camo": (25, 33), "posts": (3, 5), "promo": (7, 9),  "likes": (65, 85),  "rts": (2, 4), "sessions": (4, 5)},
    7: {"camo": (25, 40), "posts": (3, 7), "promo": (8, 12), "likes": (65, 110), "rts": (2, 6), "sessions": (4, 7)},
}


def get_logger(name: str) -> logging.Logger:
    """Return a consistently formatted logger."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger


@contextmanager
def file_lock(name: str) -> Iterator[None]:
    """Acquire an exclusive POSIX advisory lock for safe multi-process file access."""
    os.makedirs(LOCK_DIR, exist_ok=True)
    lpath = os.path.join(LOCK_DIR, f"{name}.lock")
    with open(lpath, "w", encoding="utf-8") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def atomic_write_json(path: str, data: Any) -> None:
    """Write JSON via a temporary file and atomic os.replace to prevent corruption."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def uk_now() -> datetime:
    """Return current datetime in Europe/London timezone."""
    return datetime.now(UK_TZ)


def bot_day_str() -> str:
    """Return the logical bot day string, rolling over at 04:00 UK time."""
    return (uk_now() - timedelta(hours=4)).strftime("%Y-%m-%d")


def uk_mins_since_4am() -> int:
    """Return minutes elapsed since 04:00 UK time."""
    now = uk_now()
    return ((now.hour - 4) % 24) * 60 + now.minute


def mins_to_uk_clock(mins_since_4am: int) -> str:
    """Convert minutes-since-4am into HH:MM clock notation."""
    total_m = (mins_since_4am + 240) % 1440
    return f"{total_m // 60:02d}:{total_m % 60:02d}"


def get_day_rules(day_num: int) -> Dict[str, tuple]:
    """Return target ranges clamped to days 1..7."""
    d = min(max(int(day_num), 1), 7)
    return WARMUP_TABLE[d]


def parse_proxy(proxy_str: str) -> Optional[Dict[str, str]]:
    """Parse proxy strings safely, including passwords containing '@'."""
    if not proxy_str:
        return None
    raw = proxy_str.strip()
    if "@" in raw:
        if "://" in raw:
            proto, rest = raw.split("://", 1)
        else:
            proto, rest = "http", raw
        creds, host = rest.rsplit("@", 1)
        if ":" in creds:
            user, pwd = creds.split(":", 1)
            return {"server": f"{proto}://{host}", "username": user, "password": pwd}
        return {"server": f"{proto}://{host}"}
    parts = raw.split(":")
    if len(parts) == 4:
        return {"server": f"http://{parts[0]}:{parts[1]}", "username": parts[2], "password": parts[3]}
    if len(parts) == 2:
        return {"server": f"http://{parts[0]}:{parts[1]}"}
    return {"server": raw if "://" in raw else f"http://{raw}"}


def send_telegram(token: str, chat_id: str, text: str, parse_mode: Optional[str] = None) -> None:
    """Send a Telegram notification message without raising on network errors."""
    if not token or not chat_id:
        return
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True,
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode
    try:
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload, timeout=10)
    except Exception as exc:
        get_logger("telegram").warning("Failed to send Telegram message: %s", exc)


def is_skip_response(text: Optional[str]) -> bool:
    """Return True only when an LLM output is a standalone SKIP directive."""
    if not text:
        return True
    cleaned = text.strip().upper()
    return cleaned == "SKIP" or bool(re.match(r"^SKIP[\s:.\-!]", cleaned))


def load_config() -> Dict[str, Any]:
    """Load runtime configuration from config.json."""
    with open(os.path.join(BASE_DIR, "config.json"), encoding="utf-8") as f:
        return json.load(f)


def load_accounts() -> List[Dict[str, Any]]:
    """Load account definitions safely under an exclusive file lock."""
    with file_lock("accounts"):
        with open(os.path.join(BASE_DIR, "accounts.json"), encoding="utf-8") as f:
            return json.load(f)


def save_accounts(accounts: List[Dict[str, Any]]) -> None:
    """Persist account definitions safely under an exclusive file lock."""
    with file_lock("accounts"):
        atomic_write_json(os.path.join(BASE_DIR, "accounts.json"), accounts)


def load_state(acc_id: str) -> Dict[str, Any]:
    """Load or roll over daily state for an account."""
    path = os.path.join(BASE_DIR, "state", f"{acc_id}.json")
    today = bot_day_str()
    accounts = load_accounts()
    acc_obj = next((a for a in accounts if a["id"] == acc_id), None)

    with file_lock(f"state_{acc_id}"):
        cur_day = acc_obj["day"] if acc_obj else 1
        rules = get_day_rules(cur_day)

        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                st = json.load(f)
            if st.get("date") == today:
                if "next_session_ts" not in st:
                    st["next_session_ts"] = 0
                    atomic_write_json(path, st)
                return st

            req_work = st.get("target_camo", 0) + st.get("target_promo", 0)
            done_work = st.get("camo_done", 0) + st.get("promo_done", 0)
            met_half = (done_work / req_work >= 0.5) if req_work > 0 else True
            if met_half and acc_obj and acc_obj["day"] < 7:
                acc_obj["day"] += 1
                cur_day = acc_obj["day"]
                rules = get_day_rules(cur_day)
                save_accounts(accounts)

        wake_m = random.randint(225, 270)
        sleep_m = random.randint(1170, 1215)

        new_st = {
            "date": today,
            "day_num": cur_day,
            "target_camo": random.randint(*rules["camo"]),
            "target_posts": random.randint(*rules["posts"]),
            "target_promo": random.randint(*rules["promo"]),
            "target_likes": random.randint(*rules["likes"]),
            "target_rts": random.randint(*rules["rts"]),
            "target_sessions": random.randint(*rules["sessions"]),
            "wake_m": wake_m,
            "sleep_m": sleep_m,
            "wake_uk": mins_to_uk_clock(wake_m),
            "sleep_uk": mins_to_uk_clock(sleep_m),
            "camo_done": 0,
            "posts_done": 0,
            "promo_done": 0,
            "inbound_done": 0,
            "likes_done": 0,
            "rts_done": 0,
            "sessions_done": 0,
            "last_session_ts": 0,
            "next_session_ts": 0,
        }
        atomic_write_json(path, new_st)
        return new_st


def save_state(acc_id: str, st: Dict[str, Any]) -> None:
    """Persist account daily state safely under a lock."""
    path = os.path.join(BASE_DIR, "state", f"{acc_id}.json")
    with file_lock(f"state_{acc_id}"):
        atomic_write_json(path, st)


def update_state(acc_id: str, updater: Callable[[Dict[str, Any]], None]) -> Dict[str, Any]:
    """Perform an atomic read-modify-write on account state."""
    path = os.path.join(BASE_DIR, "state", f"{acc_id}.json")
    with file_lock(f"state_{acc_id}"):
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        updater(st)
        atomic_write_json(path, st)
        return st


def _read_queue_raw(path: str) -> Dict[str, Any]:
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            q = json.load(f)
    else:
        q = {}
    q.setdefault("camo", [])
    q.setdefault("posts", [])
    q.setdefault("promo", [])
    q.setdefault("inbound", [])
    return q


def load_queue(acc_id: str) -> Dict[str, Any]:
    """Load an account's task queue under lock."""
    path = os.path.join(BASE_DIR, "queues", f"{acc_id}.json")
    with file_lock(f"queue_{acc_id}"):
        return _read_queue_raw(path)


def save_queue(acc_id: str, q: Dict[str, Any]) -> None:
    """Save an account's task queue under lock."""
    path = os.path.join(BASE_DIR, "queues", f"{acc_id}.json")
    with file_lock(f"queue_{acc_id}"):
        atomic_write_json(path, q)


def append_to_queue(acc_id: str, bucket: str, item: Dict[str, Any]) -> None:
    """Append an item to a queue bucket if its tweet_id is not already present."""
    path = os.path.join(BASE_DIR, "queues", f"{acc_id}.json")
    with file_lock(f"queue_{acc_id}"):
        q = _read_queue_raw(path)
        tid = item.get("tweet_id")
        if tid and any(x.get("tweet_id") == tid for x in q[bucket]):
            return
        q[bucket].append(item)
        atomic_write_json(path, q)


def remove_from_queue(acc_id: str, bucket: str, tweet_id: str) -> None:
    """Remove an item by tweet_id from a queue bucket."""
    path = os.path.join(BASE_DIR, "queues", f"{acc_id}.json")
    with file_lock(f"queue_{acc_id}"):
        q = _read_queue_raw(path)
        q[bucket] = [x for x in q[bucket] if x.get("tweet_id") != tweet_id]
        atomic_write_json(path, q)


def ensure_inbound_due_times(acc_id: str, now_ts: float, min_delay: int = 600, max_delay: int = 1400) -> Dict[str, Any]:
    """Assign randomized due timestamps to any newly queued inbound items."""
    path = os.path.join(BASE_DIR, "queues", f"{acc_id}.json")
    with file_lock(f"queue_{acc_id}"):
        q = _read_queue_raw(path)
        changed = False
        for item in q["inbound"]:
            if "due_ts" not in item:
                item["due_ts"] = item.get("found_ts", now_ts) + random.randint(min_delay, max_delay)
                changed = True
        if changed:
            atomic_write_json(path, q)
        return q


def load_recent_posts(limit: int = 20) -> List[Dict[str, str]]:
    """Load recently drafted posts across accounts to avoid duplicate topics."""
    path = os.path.join(BASE_DIR, "state", "recent_posts.json")
    with file_lock("recent_posts"):
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            items = json.load(f)
        return items[-limit:]


def record_recent_post(acc_id: str, text: str) -> None:
    """Record a newly drafted post in the rolling recent history."""
    path = os.path.join(BASE_DIR, "state", "recent_posts.json")
    with file_lock("recent_posts"):
        items: List[Dict[str, str]] = []
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                items = json.load(f)
        items.append({"acc": acc_id, "text": text})
        atomic_write_json(path, items[-30:])
