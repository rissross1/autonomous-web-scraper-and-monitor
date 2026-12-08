import html
import math
import os
import random
import shutil
import subprocess
import sys
import time
import traceback
from typing import Any, Dict, List, Optional, Tuple
from camoufox.sync_api import Camoufox
from rules import (
    BASE_DIR, ensure_inbound_due_times, get_logger, load_accounts,
    load_config, load_queue, load_state, parse_proxy, remove_from_queue,
    save_state, send_telegram, uk_mins_since_4am, uk_now
)

logger = get_logger("actor")

MAX_PARALLEL_ACCOUNTS = 3
SELECT_ALL_KEY = "Meta+a" if sys.platform == "darwin" else "Control+a"
OS_TARGET = "macos" if sys.platform == "darwin" else "linux"

SPORTS_PROFILES = [
    "SkySportsPL", "SkyFootball", "FabrizioRomano", "BBCMOTD",
    "PremierLeague", "talkSPORT", "ESPN", "DAZNFootball",
]

SESSION_DURATION_MINS = {
    1: (25, 35), 2: (28, 38), 3: (30, 40), 4: (32, 44),
    5: (35, 48), 6: (35, 48), 7: (35, 50),
}

LAST_DISK_ALERT_TS = 0.0


def pause(page: Any, sec: float) -> None:
    """Sleep via Playwright wait_for_timeout."""
    page.wait_for_timeout(max(20, int(sec * 1000)))


def safe_goto(page: Any, url: str) -> None:
    """Navigate with automatic retry and commit fallback for slow proxies."""
    last_err: Optional[Exception] = None
    for attempt in range(3):
        try:
            mode = "domcontentloaded" if attempt < 2 else "commit"
            page.goto(url, timeout=45000, wait_until=mode)
            if mode == "commit":
                pause(page, 6)
            return
        except Exception as exc:
            last_err = exc
            pause(page, 3)
    if last_err:
        raise last_err


def human_click(el: Any, timeout: int = 6000) -> None:
    """Click near the center of an element with randomized offset."""
    try:
        box = el.bounding_box()
        if box and box["width"] > 6 and box["height"] > 6:
            ox = box["width"] * random.uniform(0.25, 0.75)
            oy = box["height"] * random.uniform(0.25, 0.75)
            el.click(position={"x": ox, "y": oy}, timeout=timeout)
            return
    except Exception:
        pass
    el.click(timeout=timeout)


def dismiss_popups(page: Any) -> None:
    """Close any modal overlays blocking page interaction."""
    try:
        if page.query_selector('div[data-testid="mask"]'):
            btn = (
                page.query_selector('div[role="dialog"] button[aria-label="Close"]') or
                page.query_selector('div[role="dialog"] button[aria-label="Fermer"]') or
                page.query_selector('[data-testid="app-bar-close"]') or
                page.query_selector('div[role="dialog"] button:has-text("Maybe later")')
            )
            if btn:
                human_click(btn)
            else:
                page.keyboard.press("Escape")
            pause(page, random.uniform(1.0, 1.8))
    except Exception:
        pass


def check_x_health(page: Any) -> str:
    """Check whether the browser session is authenticated and healthy."""
    u = page.url.lower()
    if any(x in u for x in ["/login", "i/flow/login", "mode=login", "onboarding"]):
        return "LOGGED_OUT"
    if "account/access" in u:
        return "LOCKED"
    try:
        for _ in range(6):
            if page.query_selector('[data-testid="AppTabBar_Home_Link"]') or page.query_selector('[data-testid="SideNav_AccountSwitcher_Button"]'):
                break
            if page.query_selector('[data-testid="loginButton"]') or page.query_selector('a[href="/login"]'):
                return "LOGGED_OUT"
            page.wait_for_timeout(1000)
        txt = page.inner_text("body").lower()
        if "account is suspended" in txt:
            return "SUSPENDED"
        if "unusual login" in txt or "verify your identity" in txt:
            return "LOCKED"
        if "rate limit exceeded" in txt:
            return "RATE_LIMIT"
    except Exception:
        pass
    return "OK"


def time_of_day_label() -> str:
    """Return a human-readable time of day label in UK time."""
    h = uk_now().hour
    if 7 <= h < 11:
        return "morning"
    if 18 <= h < 23:
        return "evening"
    if h >= 23 or h < 4:
        return "late"
    return "afternoon"


def go_home(page: Any) -> None:
    """Navigate back to the home feed."""
    dismiss_popups(page)
    home = page.query_selector('a[data-testid="AppTabBar_Home_Link"]')
    if home:
        human_click(home)
        pause(page, random.uniform(2.0, 3.5))
    elif "/home" not in page.url:
        safe_goto(page, "https://x.com/home")
        pause(page, random.uniform(2.5, 4.0))


def human_type(page: Any, text: str, thinking: bool = True) -> None:
    """Type text with realistic delays, brief pauses, and occasional corrected typos."""
    clean = text.replace("\n", " ").strip()
    alphabet = "abcdefghijklmnopqrstuvwxyz"

    pause_spots = set()
    if thinking:
        space_indices = [i for i, c in enumerate(clean) if c == " " and 3 < i < len(clean) - 3]
        num_pauses = min(random.randint(1, 3), len(space_indices))
        if num_pauses > 0:
            pause_spots = set(random.sample(space_indices, num_pauses))

    typo_spots = set()
    if thinking:
        words_starts = [0] + [i + 1 for i, c in enumerate(clean) if c == " " and i + 2 < len(clean)]
        for ws in words_starts:
            if random.random() < 0.18:
                cand = [j for j in range(ws, min(ws + 4, len(clean))) if clean[j].isalpha()]
                if cand:
                    typo_spots.add(random.choice(cand))

    for i, ch in enumerate(clean):
        if ch.isalpha() and i in typo_spots:
            slip_len = 2 if random.random() < 0.25 else 1
            for _ in range(slip_len):
                page.keyboard.type(random.choice(alphabet))
                pause(page, random.uniform(0.06, 0.15))
            pause(page, random.uniform(0.18, 0.42))
            for _ in range(slip_len):
                page.keyboard.press("Backspace")
                pause(page, random.uniform(0.08, 0.18))

        page.keyboard.type(ch)
        if i in pause_spots:
            pause(page, random.uniform(3.0, 8.0))
        elif ch in " .,!?":
            pause(page, random.uniform(0.08, 0.24))
        else:
            pause(page, random.uniform(0.04, 0.13))


def browse_for_duration(page: Any, duration_secs: int, likes_goal: int = 0, rts_goal: int = 0) -> Tuple[int, int]:
    """Scroll the feed for duration_secs while performing organic likes and reposts."""
    likes_done = 0
    rts_done = 0
    seen_here = set()
    end_ts = time.time() + max(15, duration_secs)
    stale_loops = 0

    while time.time() < end_ts:
        try:
            dismiss_popups(page)
            page.mouse.wheel(0, random.randint(280, 620))
            pause(page, random.uniform(2.0, 4.8))
            articles = page.query_selector_all('article[data-testid="tweet"]')
        except Exception:
            pause(page, 2.5)
            if check_x_health(page) != "OK":
                return likes_done, rts_done
            try:
                go_home(page)
            except Exception:
                pass
            continue

        new_found = 0
        for art in articles:
            if time.time() >= end_ts:
                break
            try:
                link_el = art.query_selector('a[href*="/status/"]')
                tid = link_el.get_attribute("href") if link_el else str(random.random())
                if tid in seen_here:
                    continue
                seen_here.add(tid)
                new_found += 1

                roll = random.random()
                if roll < 0.35:
                    art.scroll_into_view_if_needed()
                    pause(page, random.uniform(3.5, 7.5))
                    continue

                if (likes_done < likes_goal or rts_done < rts_goal) and roll < 0.68:
                    art.scroll_into_view_if_needed()
                    pause(page, random.uniform(2.0, 4.5))
                    if likes_done < likes_goal:
                        lbtn = art.query_selector('button[data-testid="like"]')
                        if lbtn:
                            human_click(lbtn)
                            likes_done += 1
                            pause(page, random.uniform(1.0, 2.2))

                    if rts_done < rts_goal and random.random() < 0.24:
                        rbtn = art.query_selector('button[data-testid="retweet"]')
                        if rbtn:
                            human_click(rbtn)
                            pause(page, random.uniform(0.7, 1.4))
                            conf = page.query_selector('[data-testid="retweetConfirm"]')
                            if conf:
                                human_click(conf)
                                rts_done += 1
                                pause(page, random.uniform(1.2, 2.2))
            except Exception:
                continue

        if new_found == 0:
            stale_loops += 1
            if stale_loops >= 2:
                if check_x_health(page) != "OK":
                    return likes_done, rts_done
                go_home(page)
                stale_loops = 0
        else:
            stale_loops = 0
    return likes_done, rts_done


def side_trip_notifications(page: Any) -> None:
    """Briefly open the notifications tab like a normal user."""
    try:
        dismiss_popups(page)
        nav = page.query_selector('a[data-testid="AppTabBar_Notifications_Link"]')
        if nav:
            human_click(nav)
            pause(page, random.uniform(3.0, 5.0))
            page.mouse.wheel(0, random.randint(250, 450))
            pause(page, random.uniform(5.0, 10.0))
            go_home(page)
    except Exception:
        pass


def side_trip_explore(page: Any, duration_secs: int = 35) -> None:
    """Briefly scroll the Explore tab."""
    try:
        dismiss_popups(page)
        nav = page.query_selector('a[data-testid="AppTabBar_Explore_Link"]')
        if nav:
            human_click(nav)
            pause(page, random.uniform(3.0, 5.0))
            end_t = time.time() + duration_secs
            while time.time() < end_t:
                page.mouse.wheel(0, random.randint(280, 550))
                pause(page, random.uniform(3.5, 6.5))
            go_home(page)
    except Exception:
        pass


def side_trip_sports_profile(page: Any, duration_secs: int = 45, max_likes: int = 1) -> int:
    """Visit a sports news profile via search and browse briefly."""
    try:
        dismiss_popups(page)
        handle = random.choice(SPORTS_PROFILES)
        sbox = page.query_selector('input[data-testid="SearchBox_Search_Input"]')
        if not sbox:
            exp = page.query_selector('a[data-testid="AppTabBar_Explore_Link"]')
            if exp:
                human_click(exp)
                pause(page, 2.5)
                sbox = page.query_selector('input[data-testid="SearchBox_Search_Input"]')
        if not sbox:
            return 0
        human_click(sbox)
        page.keyboard.press(SELECT_ALL_KEY)
        page.keyboard.press("Backspace")
        human_type(page, f"@{handle}", thinking=False)
        pause(page, 1.5)
        page.keyboard.press("Enter")
        pause(page, random.uniform(3.0, 4.5))
        prof = page.query_selector(f'a[href="/{handle}" i]')
        if prof:
            human_click(prof)
            pause(page, random.uniform(3.0, 4.5))
            likes, _ = browse_for_duration(page, duration_secs, likes_goal=random.randint(0, max_likes), rts_goal=0)
            go_home(page)
            return likes
    except Exception:
        pass
    return 0


def open_tweet_via_in_app_search(page: Any, item: Dict[str, Any]) -> str:
    """Locate a target tweet through in-app search, falling back to direct URL."""
    author = item.get("author", "")
    tid = item.get("tweet_id", "")
    url = item.get("url", "")

    if author and tid:
        try:
            dismiss_popups(page)
            sbox = page.query_selector('input[data-testid="SearchBox_Search_Input"]')
            if not sbox:
                exp = page.query_selector('a[data-testid="AppTabBar_Explore_Link"]')
                if exp:
                    human_click(exp)
                    pause(page, 2.5)
                    sbox = page.query_selector('input[data-testid="SearchBox_Search_Input"]')
            if sbox:
                human_click(sbox)
                pause(page, 0.5)
                page.keyboard.press(SELECT_ALL_KEY)
                page.keyboard.press("Backspace")
                human_type(page, f"from:{author}", thinking=False)
                pause(page, 0.6)
                page.keyboard.press("Enter")
                pause(page, random.uniform(3.0, 4.5))

                tabs = page.query_selector_all('[role="tab"]')
                if len(tabs) >= 2:
                    human_click(tabs[1])
                    pause(page, random.uniform(2.5, 3.8))

                for _ in range(3):
                    target_link = page.query_selector(f'article[data-testid="tweet"] a[href$="/status/{tid}"]')
                    if target_link:
                        target_link.scroll_into_view_if_needed()
                        pause(page, random.uniform(1.0, 2.0))
                        human_click(target_link)
                        pause(page, random.uniform(2.5, 4.0))
                        return "IN_APP"
                    page.mouse.wheel(0, 650)
                    pause(page, 1.8)
        except Exception:
            pass

    safe_goto(page, url)
    pause(page, random.uniform(3.0, 4.5))
    return "FALLBACK"


def publish_standalone_post(page: Any, text: str) -> str:
    """Publish a standalone post from the home composer."""
    try:
        go_home(page)
        dismiss_popups(page)
        health = check_x_health(page)
        if health != "OK":
            return health
        box = page.wait_for_selector('div[data-testid="tweetTextarea_0"]', timeout=10000)
        human_click(box)
        pause(page, random.uniform(0.8, 1.8))
        human_type(page, text, thinking=True)
        pause(page, random.uniform(1.2, 2.5))
        btn = page.query_selector('button[data-testid="tweetButtonInline"]') or page.query_selector('button[data-testid="tweetButton"]')
        if btn and btn.is_enabled():
            human_click(btn)
            pause(page, random.uniform(4.5, 7.0))
            dismiss_popups(page)
            return "OK"
    except Exception as exc:
        logger.warning("Post error: %s", exc)
        h = check_x_health(page)
        if h != "OK":
            return h
    return "FAIL"


def publish_reply(page: Any, item: Dict[str, Any], action: str = "reply", extra_like: bool = False) -> str:
    """Navigate to a target tweet and submit a reply or like."""
    try:
        open_tweet_via_in_app_search(page, item)
        dismiss_popups(page)
        health = check_x_health(page)
        if health != "OK":
            return health
        try:
            art = page.wait_for_selector('article[data-testid="tweet"]', timeout=10000)
        except Exception:
            h = check_x_health(page)
            return h if h != "OK" else "DELETED"

        pause(page, random.uniform(2.5, 4.5))
        if action == "like_only" or extra_like:
            try:
                lbtn = art.query_selector('button[data-testid="like"]')
                if lbtn:
                    human_click(lbtn)
                    pause(page, random.uniform(1.0, 2.0))
            except Exception:
                pass
            if action == "like_only":
                return "OK"

        box = page.query_selector('div[data-testid="tweetTextarea_0"]')
        if not box:
            rbtn = art.query_selector('button[data-testid="reply"]')
            if rbtn:
                human_click(rbtn)
                pause(page, random.uniform(1.0, 2.0))
                box = page.wait_for_selector('div[data-testid="tweetTextarea_0"]', timeout=8000)
        if not box:
            return "FAIL"

        box.scroll_into_view_if_needed()
        human_click(box)
        pause(page, random.uniform(0.8, 1.6))
        human_type(page, item.get("text", ""), thinking=True)
        pause(page, random.uniform(1.2, 2.5))
        btn = page.query_selector('button[data-testid="tweetButtonInline"]') or page.query_selector('button[data-testid="tweetButton"]')
        if btn and btn.is_enabled():
            human_click(btn)
            pause(page, random.uniform(4.5, 7.0))
            dismiss_popups(page)
            return "OK"
    except Exception as exc:
        logger.warning("Reply error: %s", exc)
        h = check_x_health(page)
        if h != "OK":
            return h
    return "FAIL"


def block_heavy_videos(route: Any) -> Any:
    """Abort video streams to conserve residential proxy bandwidth."""
    req = route.request
    u = req.url.lower()
    if req.resource_type == "media" or any(k in u for k in [".mp4", ".m3u8", ".ts", "video.twimg.com"]):
        return route.abort()
    return route.continue_()


def launch_camoufox_for(acc: Dict[str, Any]) -> Any:
    """Create a persistent Camoufox browser context configured for the account."""
    profile_dir = os.path.join(BASE_DIR, "profiles", acc["id"])
    os.makedirs(profile_dir, exist_ok=True)
    kwargs: Dict[str, Any] = {
        "persistent_context": True,
        "user_data_dir": profile_dir,
        "headless": False,
        "humanize": True,
        "os": OS_TARGET,
        "firefox_user_prefs": {
            "network.auth.subresource-http-auth-allow": 2,
            "network.http.http3.enable": False,
        },
    }
    proxy_cfg = parse_proxy(acc.get("proxy", ""))
    if proxy_cfg:
        kwargs["proxy"] = proxy_cfg
        kwargs["geoip"] = True
    return Camoufox(**kwargs)


def notify_x_issue(config: Dict[str, Any], aid: str, health: str, st: Dict[str, Any]) -> None:
    """Pause the account appropriately and notify via Telegram on health failure."""
    tok = config.get("dashboard_telegram_token", "")
    cid = config.get("telegram_chat_id", "")
    if health == "LOGGED_OUT":
        send_telegram(tok, cid, f"[{aid}] Paused 6h: Session logged out. Run: python open_browser.py {aid}")
        st["next_session_ts"] = time.time() + 21600
    elif health == "LOCKED":
        send_telegram(tok, cid, f"[{aid}] Paused 6h: Verification requested. Open manually: python open_browser.py {aid}")
        st["next_session_ts"] = time.time() + 21600
    elif health == "SUSPENDED":
        send_telegram(tok, cid, f"[{aid}] CRITICAL: Account appears suspended. Paused 6h.")
        st["next_session_ts"] = time.time() + 21600
    elif health == "RATE_LIMIT":
        send_telegram(tok, cid, f"[{aid}] Rate limit encountered; cooling down 45m.")
        st["next_session_ts"] = time.time() + 2700
    save_state(aid, st)


def report_outreach_event(config: Dict[str, Any], aid: str, item: Dict[str, Any], is_inbound: bool = False) -> None:
    """Send formatted HTML summary of a sent outreach reply to the leads Telegram bot."""
    tok = config.get("leads_telegram_token") or config.get("dashboard_telegram_token", "")
    cid = config.get("telegram_chat_id", "")
    orig = html.escape(item.get("orig", "(unavailable)"))
    reply = html.escape(item.get("text", ""))
    url = item.get("url", "")
    tag = "INBOUND REPLY SENT" if is_inbound else f"OUTREACH SENT ({html.escape(item.get('stream', 'Outreach'))})"
    msg = (
        f"<b>{tag}</b>\n"
        f"<b>Account:</b> <code>{html.escape(aid)}</code>\n\n"
        f"<b>Target Post:</b>\n<i>\"{orig}\"</i>\n\n"
        f"<b>Reply Sent:</b>\n<code>{reply}</code>\n\n"
        f"<a href='{url}'>Open Post</a>"
    )
    send_telegram(tok, cid, msg, parse_mode="HTML")


def run_inbound_checkin(acc: Dict[str, Any], st: Dict[str, Any], config: Dict[str, Any]) -> None:
    """Run a brief session solely to handle due inbound mentions."""
    now = time.time()
    q = ensure_inbound_due_times(acc["id"], now)
    due_items = [it for it in q["inbound"] if now >= it["due_ts"]]
    if not due_items:
        return

    aid = acc["id"]
    logger.info("[%s] Running inbound check-in (%d items)", aid, len(due_items))
    try:
        with launch_camoufox_for(acc) as context:
            if acc.get("proxy"):
                context.route("**/*", block_heavy_videos)
            page = context.pages[0] if context.pages else context.new_page()
            safe_goto(page, "https://x.com/home")
            pause(page, random.uniform(2.5, 4.0))
            dismiss_popups(page)
            health = check_x_health(page)
            if health != "OK":
                notify_x_issue(config, aid, health, st)
                return

            l_done, _ = browse_for_duration(page, random.randint(45, 75), likes_goal=random.randint(1, 2))
            st["likes_done"] += l_done

            for it in due_items[:3]:
                res = publish_reply(page, it, action=it.get("action", "reply"))
                if res in ("LOGGED_OUT", "LOCKED", "SUSPENDED", "RATE_LIMIT"):
                    notify_x_issue(config, aid, res, st)
                    break
                if res in ("OK", "DELETED"):
                    remove_from_queue(aid, "inbound", it["tweet_id"])
                if res == "OK":
                    st["inbound_done"] += 1
                    if it.get("action") == "reply" and it.get("rtype", "ASKING") in ("ASKING", "THANKS_DONE"):
                        report_outreach_event(config, aid, it, is_inbound=True)
                pause(page, random.uniform(8, 16))
            save_state(aid, st)
    except Exception as exc:
        send_telegram(config.get("dashboard_telegram_token", ""), config.get("telegram_chat_id", ""), f"[{aid}] Check-in error: {exc}")


def run_regular_session(acc: Dict[str, Any], st: Dict[str, Any], q: Dict[str, Any], config: Dict[str, Any], test_mode: bool = False) -> None:
    """Execute one full browsing, engagement, and outreach session."""
    aid = acc["id"]
    rem_sess = max(1, st["target_sessions"] - st["sessions_done"])
    s_num = st["sessions_done"] + 1
    tod_name = time_of_day_label()
    d_key = min(max(int(st["day_num"]), 1), 7)
    min_m, max_m = SESSION_DURATION_MINS[d_key]
    target_secs = random.randint(8 * 60, 11 * 60) if test_mode else random.randint(min_m * 60, max_m * 60)
    session_end = time.time() + target_secs

    def slice_target(done: int, target: int) -> int:
        rem = max(0, target - done)
        if rem == 0:
            return 0
        if rem_sess == 1:
            return rem
        return max(1 if rem >= rem_sess else 0, math.ceil(rem / rem_sess))

    s_camo = min(len(q["camo"]), slice_target(st["camo_done"], st["target_camo"]))
    s_posts = min(len(q["posts"]), slice_target(st["posts_done"], st["target_posts"]))
    s_promo = min(len(q["promo"]), slice_target(st["promo_done"], st["target_promo"]))
    s_likes = slice_target(st["likes_done"], st["target_likes"])
    s_rts = slice_target(st["rts_done"], st["target_rts"])

    logger.info("[%s | Day %s] Session %s/%s started (~%sm)", aid, st["day_num"], s_num, st["target_sessions"], target_secs // 60)
    send_telegram(config.get("dashboard_telegram_token", ""), config.get("telegram_chat_id", ""), f"[{aid} | Day {st['day_num']}] Session {s_num}/{st['target_sessions']} started ({tod_name}, ~{target_secs // 60}m)")

    try:
        with launch_camoufox_for(acc) as context:
            if acc.get("proxy"):
                context.route("**/*", block_heavy_videos)
            page = context.pages[0] if context.pages else context.new_page()
            safe_goto(page, "https://x.com/home")
            pause(page, random.uniform(3.0, 5.0))
            dismiss_popups(page)
            health = check_x_health(page)
            if health != "OK":
                notify_x_issue(config, aid, health, st)
                return

            half_likes = max(2, s_likes // 2)
            warmup_secs = int(target_secs * random.uniform(0.24, 0.32))
            l1, r1 = browse_for_duration(page, warmup_secs, likes_goal=half_likes, rts_goal=s_rts)
            st["likes_done"] += l1
            st["rts_done"] += r1
            save_state(aid, st)

            if random.random() < 0.7:
                side_trip_notifications(page)

            tasks: List[Tuple[str, Dict[str, Any]]] = [("camo", ci) for ci in q["camo"][:s_camo]] + [("post", pi) for pi in q["posts"][:s_posts]]
            random.shuffle(tasks)

            promo_items = list(q["promo"][:s_promo])
            if promo_items:
                step = max(1, len(tasks) // (len(promo_items) + 1))
                for idx, pri in enumerate(promo_items):
                    pos = min(len(tasks), (idx + 1) * step + idx)
                    tasks.insert(pos, ("promo", pri))

            for ini in list(q["inbound"]):
                tasks.insert(0, ("inbound", ini))

            for idx, (kind, item) in enumerate(tasks):
                if kind == "post":
                    res = publish_standalone_post(page, item["text"])
                    if res in ("LOGGED_OUT", "LOCKED", "SUSPENDED", "RATE_LIMIT"):
                        notify_x_issue(config, aid, res, st)
                        return
                    if res == "OK":
                        st["posts_done"] += 1
                        remove_from_queue(aid, "posts", item["tweet_id"])
                else:
                    extra_like = (kind == "camo" and random.random() < 0.4)
                    res = publish_reply(page, item, action=item.get("action", "reply"), extra_like=extra_like)
                    if res in ("LOGGED_OUT", "LOCKED", "SUSPENDED", "RATE_LIMIT"):
                        notify_x_issue(config, aid, res, st)
                        return
                    if res in ("OK", "DELETED"):
                        remove_from_queue(aid, "inbound" if kind == "inbound" else kind, item["tweet_id"])
                    if res == "OK":
                        if extra_like:
                            st["likes_done"] += 1
                        if kind == "camo":
                            st["camo_done"] += 1
                        elif kind == "promo":
                            st["promo_done"] += 1
                            report_outreach_event(config, aid, item, is_inbound=False)
                        elif kind == "inbound":
                            st["inbound_done"] += 1
                            if item.get("action") == "reply" and item.get("rtype", "ASKING") in ("ASKING", "THANKS_DONE"):
                                report_outreach_event(config, aid, item, is_inbound=True)

                save_state(aid, st)

                if idx < len(tasks) - 1:
                    rem_actions = max(1, len(tasks) - 1 - idx)
                    secs_left = max(60, session_end - time.time() - int(target_secs * 0.20))
                    per_gap = min(240, max(55, (secs_left / rem_actions) * random.uniform(0.65, 1.15)))
                    if random.random() < 0.30:
                        st["likes_done"] += side_trip_sports_profile(page, duration_secs=int(per_gap), max_likes=1)
                    else:
                        go_home(page)
                        l_mid, _ = browse_for_duration(page, int(per_gap), likes_goal=random.randint(0, 2))
                        st["likes_done"] += l_mid
                    save_state(aid, st)

            if random.random() < 0.25:
                side_trip_explore(page, duration_secs=random.randint(30, 55))
            else:
                go_home(page)

            rem_l = max(0, s_likes - l1)
            cooldown_secs = max(90, int(session_end - time.time()))
            l2, _ = browse_for_duration(page, cooldown_secs, likes_goal=rem_l)
            st["likes_done"] += l2

    except Exception as exc:
        err = f"[{aid}] Session stopped: {type(exc).__name__}: {str(exc)[:220]}"
        logger.error(err)
        send_telegram(config.get("dashboard_telegram_token", ""), config.get("telegram_chat_id", ""), err)
        st["next_session_ts"] = time.time() + 1800
        save_state(aid, st)
        return

    st["sessions_done"] += 1
    st["last_session_ts"] = time.time()

    rem_after = st["target_sessions"] - st["sessions_done"]
    if rem_after > 0:
        mins_left = max(40, st["sleep_m"] - uk_mins_since_4am())
        avg_gap = (mins_left * 60) / rem_after
        st["next_session_ts"] = time.time() + max(1800, avg_gap * random.uniform(0.65, 1.15))
    else:
        st["next_session_ts"] = 0
    save_state(aid, st)

    summary = (
        f"[{aid} | Day {st['day_num']}] Session {s_num}/{st['target_sessions']} finished\n"
        f"Camo: {st['camo_done']}/{st['target_camo']} | Posts: {st['posts_done']}/{st['target_posts']} | "
        f"Outreach: {st['promo_done']}/{st['target_promo']}\n"
        f"Likes: {st['likes_done']}/{st['target_likes']} | RTs: {st['rts_done']}/{st['target_rts']}"
    )
    logger.info(summary.replace("\n", " | "))
    send_telegram(config.get("dashboard_telegram_token", ""), config.get("telegram_chat_id", ""), summary)


def check_machine_health(config: Dict[str, Any]) -> None:
    """Alert via Telegram if local disk free space drops below 1.5 GB."""
    global LAST_DISK_ALERT_TS
    try:
        free_gb = shutil.disk_usage(BASE_DIR).free / (1024 ** 3)
        if free_gb < 1.5 and (time.time() - LAST_DISK_ALERT_TS > 21600):
            LAST_DISK_ALERT_TS = time.time()
            send_telegram(
                config.get("dashboard_telegram_token", ""),
                config.get("telegram_chat_id", ""),
                f"[Machine Warning] Low disk space ({free_gb:.1f} GB free).",
            )
    except Exception:
        pass


def run_one_account(acc_id: str, mode: str = "session") -> None:
    """Run a single account session or check-in."""
    config = load_config()
    accounts = load_accounts()
    acc = next((a for a in accounts if a["id"] == acc_id), None)
    if not acc:
        logger.error("Account %s not found.", acc_id)
        return
    st = load_state(acc_id)
    q = load_queue(acc_id)
    if mode == "test":
        run_regular_session(acc, st, q, config, test_mode=True)
    elif mode == "checkin":
        run_inbound_checkin(acc, st, config)
    else:
        run_regular_session(acc, st, q, config, test_mode=False)


def run_daemon() -> None:
    """Schedule and spawn account worker subprocesses up to MAX_PARALLEL_ACCOUNTS."""
    config = load_config()
    logger.info("Actor Manager online (parallel slots: %d)", MAX_PARALLEL_ACCOUNTS)
    send_telegram(config.get("dashboard_telegram_token", ""), config.get("telegram_chat_id", ""), f"Actor Manager ONLINE (Parallel slots: {MAX_PARALLEL_ACCOUNTS})")
    active_procs: Dict[str, subprocess.Popen] = {}

    while True:
        try:
            check_machine_health(config)
            for aid in list(active_procs.keys()):
                if active_procs[aid].poll() is not None:
                    del active_procs[aid]

            accounts = load_accounts()
            random.shuffle(accounts)
            now_m = uk_mins_since_4am()
            now_ts = time.time()

            for acc in accounts:
                if not acc.get("enabled", True) or len(active_procs) >= MAX_PARALLEL_ACCOUNTS:
                    continue
                aid = acc["id"]
                if aid in active_procs:
                    continue

                st = load_state(aid)
                if now_m < st["wake_m"] or now_m >= st["sleep_m"]:
                    continue

                if st["sessions_done"] < st["target_sessions"] and st["next_session_ts"] == 0:
                    st["next_session_ts"] = now_ts + random.randint(180, 900)
                    save_state(aid, st)

                q = load_queue(aid)
                if st["sessions_done"] < st["target_sessions"] and now_ts >= st["next_session_ts"]:
                    if (len(q["camo"]) + len(q["posts"]) + len(q["promo"])) > 0:
                        active_procs[aid] = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--run-session", aid])
                        time.sleep(random.randint(8, 18))
                        continue

                if q["inbound"] and (st["next_session_ts"] == 0 or st["next_session_ts"] - now_ts > 900):
                    q = ensure_inbound_due_times(aid, now_ts)
                    if any(now_ts >= it["due_ts"] for it in q["inbound"]):
                        active_procs[aid] = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--run-checkin", aid])
                        time.sleep(random.randint(8, 18))
        except Exception as exc:
            logger.error("Actor Manager error: %s", exc)
            traceback.print_exc()
            send_telegram(config.get("dashboard_telegram_token", ""), config.get("telegram_chat_id", ""), f"[Actor Manager] Error: {str(exc)[:250]}")

        time.sleep(random.randint(40, 65))


if __name__ == "__main__":
    if "--test-session" in sys.argv:
        idx = sys.argv.index("--test-session")
        target = sys.argv[idx + 1] if idx + 1 < len(sys.argv) and not sys.argv[idx + 1].startswith("-") else "x1"
        run_one_account(target, mode="test")
    elif "--run-session" in sys.argv:
        idx = sys.argv.index("--run-session")
        run_one_account(sys.argv[idx + 1], mode="session")
    elif "--run-checkin" in sys.argv:
        idx = sys.argv.index("--run-checkin")
        run_one_account(sys.argv[idx + 1], mode="checkin")
    else:
        run_daemon()
