import os
import random
import sys
import time
import traceback
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple, Union
import requests
from camoufox.sync_api import Camoufox
from rules import (
    BASE_DIR, append_to_queue, get_logger, is_skip_response,
    load_accounts, load_config, load_queue, load_recent_posts,
    load_state, parse_proxy, record_recent_post, save_queue, send_telegram
)

logger = get_logger("scout")
SEEN_FILE = os.path.join(BASE_DIR, "seen_tweets.txt")

TRAY_CAP_CAMO = 8
TRAY_CAP_POSTS = 2
TRAY_CAP_PROMO = 3

LLM_FAIL_COUNT = 0
LAST_LLM_ALERT_TS = 0.0

LAUGH_EXPRESSIONS = ["lol", "lmao", "ahaha", "hahaha", "hehe", "loool"]

POST_TOPICS = [
    "weekend premier league fixtures or predictions",
    "frustration with VAR or refereeing decisions lately",
    "fantasy premier league headaches or captain picks",
    "how stacked the football schedule is right now",
    "your club's current form, tactics, or manager decisions",
    "classic matchday debate or unpopular football opinion",
    "european football nights",
    "player injuries or transfer rumours around the league",
]

DEFAULT_STREAMS: List[Tuple[str, str]] = [
    ("Alternatives", '("Sky Sports" OR "TNT Sports" OR DAZN OR ESPN) (alternative OR recommendation OR "what do you use") -filter:retweets lang:en'),
    ("Price Pain", '("sports subscription" OR "TV package" OR "YouTube TV") (expensive OR overpriced OR "price increase" OR cancel) -filter:retweets lang:en'),
    ("Match Access", '("where can I watch" OR "how to watch") (football OR boxing OR UFC OR F1 OR "Premier League") -filter:retweets lang:en'),
]

DEFAULT_HUB_QUERY = (
    "(from:SkySportsPL OR from:SkyFootball OR from:FabrizioRomano OR from:BBCMOTD "
    "OR from:PremierLeague OR from:ESPN OR from:DAZNFootball) -filter:retweets"
)


def load_seen() -> Set[str]:
    """Load previously processed tweet IDs from disk."""
    if os.path.exists(SEEN_FILE):
        with open(SEEN_FILE, encoding="utf-8") as f:
            return {line.strip() for line in f if line.strip()}
    return set()


def save_seen(tweet_id: str) -> None:
    """Append a processed tweet ID to disk."""
    with open(SEEN_FILE, "a", encoding="utf-8") as f:
        f.write(f"{tweet_id}\n")


def call_llm(config: Dict[str, Any], prompt: str) -> Optional[str]:
    """Query any OpenAI-compatible LLM endpoint with failure tracking and Telegram alerting."""
    global LLM_FAIL_COUNT, LAST_LLM_ALERT_TS
    api_key = config.get("llm_api_key") or config.get("openrouter_api_key", "")
    model = config.get("llm_model") or config.get("openrouter_model", "gpt-4o-mini")
    default_url = (
        "https://openrouter.ai/api/v1/chat/completions"
        if config.get("openrouter_api_key") and not config.get("llm_api_url")
        else "https://api.openai.com/v1/chat/completions"
    )
    api_url = config.get("llm_api_url", default_url)

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.90,
    }
    try:
        r = requests.post(api_url, headers=headers, json=payload, timeout=25)
        r.raise_for_status()
        LLM_FAIL_COUNT = 0
        return r.json()["choices"][0]["message"]["content"].strip()
    except Exception as exc:
        LLM_FAIL_COUNT += 1
        logger.error("LLM API request failed (%d): %s", LLM_FAIL_COUNT, exc)
        if LLM_FAIL_COUNT >= 3 and (time.time() - LAST_LLM_ALERT_TS > 1800):
            LAST_LLM_ALERT_TS = time.time()
            send_telegram(
                config.get("dashboard_telegram_token", ""),
                config.get("telegram_chat_id", ""),
                f"[Scout] LLM API failed 3 times consecutively: {str(exc)[:220]}",
            )
        return None


def clean_text(txt: str) -> str:
    """Strip surrounding whitespace and quotes from generated text."""
    return txt.strip().strip('"').strip("'").strip()


def strip_trailing_laugh(txt: str) -> str:
    """Remove trailing laugh filler words when serious tone is selected."""
    laughs = {"lol", "lmao", "ahaha", "hahaha", "hehe", "loool", "lmfao", "haha"}
    words = txt.rstrip(" .!").split()
    while words and words[-1].lower().strip(",.!?;:") in laughs:
        words.pop()
    return " ".join(words).rstrip(", ")


def pick_mood() -> Tuple[str, str]:
    """Randomly sample a natural reply mood."""
    r = random.random()
    if r < 0.75:
        return "NORMAL", "SERIOUS / MATTER-OF-FACT: direct football fan observation with zero slang laughter."
    if r < 0.95:
        if random.random() < 0.45:
            laugh = random.choice(LAUGH_EXPRESSIONS)
            return "FUNNY_LAUGH", f"PLAYFUL / SARCASTIC: witty reaction, optionally include '{laugh}'."
        return "FUNNY_CLEAN", "PLAYFUL / SARCASTIC: dry banter without laugh words at the end."
    return "ANNOYED", "ANNOYED / BLUNT: frustrated fan reacting briefly to bad news or poor calls."


def format_recent_block(recent_posts: List[Dict[str, str]]) -> str:
    """Format recent posts into a prompt context block."""
    if not recent_posts:
        return "None yet."
    return "\n".join(f"- {x['text']}" for x in recent_posts[-12:])


def draft_camo_reply(config: Dict[str, Any], persona: str, tweet_text: str) -> Optional[str]:
    """Generate a short contextual reply to a football news post."""
    m_reply, desc_reply = pick_mood()
    prompt = f"""
    Your background: {persona}
    Post on your feed: "{tweet_text}"

    Write a short, natural fan reply (max 1 line, casual lowercase, no hashtags, no quotes).
    Tone instruction: {desc_reply}
    Reply ONLY with the post text.
    """
    res = call_llm(config, prompt)
    if not res:
        return None
    reply = clean_text(res)
    if m_reply != "FUNNY_LAUGH":
        reply = strip_trailing_laugh(reply)
    return reply if len(reply) >= 4 else None


def draft_hub_standalone(
    config: Dict[str, Any], persona: str, tweet_text: str, recent_posts: List[Dict[str, str]]
) -> Optional[str]:
    """Generate an original commentary post inspired by breaking sports news."""
    m_post, desc_post = pick_mood()
    recent_block = format_recent_block(recent_posts)
    prompt = f"""
    Your background: {persona}
    News item: "{tweet_text}"

    Recent posts already written (do not repeat topics or openers):
    {recent_block}

    TASK:
    If this news covers the same topic already in the recent posts above, reply ONLY with: SKIP
    Otherwise, write ONE standalone post (max 1-2 lines, casual lowercase, no hashtags, no quotes).
    Tone instruction: {desc_post}
    """
    res = call_llm(config, prompt)
    if is_skip_response(res):
        return None
    post = clean_text(res or "")
    if m_post != "FUNNY_LAUGH":
        post = strip_trailing_laugh(post)
    return post if len(post) >= 6 else None


def draft_pure_standalone(
    config: Dict[str, Any], persona: str, recent_posts: List[Dict[str, str]]
) -> Optional[str]:
    """Generate a completely original standalone fan post."""
    m_post, desc_post = pick_mood()
    topic = random.choice(POST_TOPICS)
    recent_block = format_recent_block(recent_posts)
    prompt = f"""
    Your background: {persona}

    Recent posts already written (do not repeat any of these topics or openings):
    {recent_block}

    Write ONE original football fan post (max 1-2 lines, casual lowercase, no hashtags, no quotes).
    Theme focus: {topic}.
    Tone instruction: {desc_post}
    Output ONLY the post text.
    """
    res = call_llm(config, prompt)
    if not res:
        return None
    post = clean_text(res)
    if m_post != "FUNNY_LAUGH":
        post = strip_trailing_laugh(post)
    return post if len(post) >= 6 else None


def draft_outreach(
    config: Dict[str, Any], persona: str, tweet_text: str, stream_name: str
) -> Optional[str]:
    """Evaluate relevance of a monitored mention and draft a helpful response."""
    offer_context = config.get(
        "outreach_context",
        "You run a clean sports broadcasting guide comparing legal streaming bundles and cost-saving setups.",
    )
    prompt = f"""
    Your background: {persona}
    Context: {offer_context}

    Incoming Tweet ({stream_name}):
    "{tweet_text}"

    TASK 1: RELEVANCE CHECK
    Is this tweet genuinely asking about streaming options, sports broadcast access, or subscription costs?
    If NOT, reply ONLY with: SKIP

    TASK 2: WRITE REPLY
    Write a short, helpful, conversational response (max 1-2 lines, casual lowercase, no hashtags, no quotes).
    """
    res = call_llm(config, prompt)
    if is_skip_response(res) or not res or len(res) < 10:
        return None
    return clean_text(res)


def draft_inbound(config: Dict[str, Any], persona: str, tweet_text: str) -> Tuple[str, str, str]:
    """Classify and draft a response to an inbound mention."""
    m_banter, desc_banter = pick_mood()
    prompt = f"""
    Your background: {persona}
    Someone replied to your post: "{tweet_text}"

    Classify into ONE of: ASKING, BANTER, THANKS_DONE, IGNORE.
    - ASKING: Give a short, friendly reply directing them to your pinned post.
    - BANTER: Chat back naturally ({desc_banter}).
    - THANKS_DONE: Output TEXT: DONE
    - IGNORE: Output TEXT: IGNORE

    EXACT OUTPUT FORMAT:
    TYPE: [ASKING or BANTER or THANKS_DONE or IGNORE]
    TEXT: [reply or DONE or IGNORE]
    """
    res = call_llm(config, prompt)
    if not res or "TYPE:" not in res:
        return "skip", "", ""

    lines = res.strip().splitlines()
    t_line = next((ln for ln in lines if ln.upper().startswith("TYPE:")), "")
    txt_line = next((ln for ln in lines if ln.upper().startswith("TEXT:")), "")
    rtype = t_line.split(":", 1)[-1].strip().upper()
    rtext = clean_text(txt_line.split(":", 1)[-1]) if ":" in txt_line else ""

    if "ASKING" in rtype and len(rtext) >= 2:
        return "reply", strip_trailing_laugh(rtext), "ASKING"
    if "BANTER" in rtype and len(rtext) >= 2:
        if m_banter != "FUNNY_LAUGH":
            rtext = strip_trailing_laugh(rtext)
        return "reply", rtext, "BANTER"
    if "THANKS_DONE" in rtype:
        if random.random() < 0.5:
            return "like_only", "", "THANKS_DONE"
        return "reply", random.choice(["no worries!", "anytime", "np!", "glad to help!"]), "THANKS_DONE"
    return "skip", "", "IGNORE"


def calculate_needs() -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """Compute remaining tray needs across all enabled accounts."""
    accounts = load_accounts()
    needs: Dict[str, Dict[str, Any]] = {}
    inbound_accounts: List[Dict[str, Any]] = []

    for acc in accounts:
        if not acc.get("enabled", True):
            continue
        aid = acc["id"]
        st = load_state(aid)
        q = load_queue(aid)

        if acc.get("handle"):
            inbound_accounts.append({"acc": acc, "queue": q})

        rem_camo = max(0, st["target_camo"] - st["camo_done"] - len(q["camo"]))
        rem_posts = max(0, st["target_posts"] - st["posts_done"] - len(q["posts"]))
        rem_promo = max(0, st["target_promo"] - st["promo_done"] - len(q["promo"]))

        fetch_camo = min(rem_camo, max(0, TRAY_CAP_CAMO - len(q["camo"])))
        fetch_posts = min(rem_posts, max(0, TRAY_CAP_POSTS - len(q["posts"])))
        fetch_promo = min(rem_promo, max(0, TRAY_CAP_PROMO - len(q["promo"])))

        logger.info(
            "[%s | Day %s | UK %s-%s] Camo %s/%s | Posts %s/%s | Outreach %s/%s | Tray %sc/%sp/%spr",
            aid, st["day_num"], st["wake_uk"], st["sleep_uk"],
            st["camo_done"], st["target_camo"], st["posts_done"], st["target_posts"],
            st["promo_done"], st["target_promo"], len(q["camo"]), len(q["posts"]), len(q["promo"]),
        )

        if fetch_camo > 0 or fetch_posts > 0 or fetch_promo > 0:
            needs[aid] = {"acc": acc, "camo": fetch_camo, "posts": fetch_posts, "promo": fetch_promo}
    return needs, inbound_accounts


def pick_round_robin(needs: Dict[str, Dict[str, Any]], field: str, rr_state: Dict[str, Any]) -> Optional[str]:
    """Select the next account needing items in round-robin order."""
    keys = [k for k in rr_state["order"] if needs[k][field] > 0]
    if not keys:
        return None
    idx = rr_state.get(field, 0) % len(keys)
    chosen = keys[idx]
    rr_state[field] = idx + 1
    return chosen


def is_fresh(article: Any, max_hours: int = 24) -> bool:
    """Return True if the article timestamp is within max_hours."""
    try:
        t = article.query_selector("time")
        if not t:
            return True
        dt = t.get_attribute("datetime")
        if not dt:
            return True
        tweet_time = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - tweet_time) <= timedelta(hours=max_hours)
    except Exception:
        return True


def block_heavy_media(route: Any) -> Any:
    """Abort images, video, and font requests to conserve proxy bandwidth."""
    req = route.request
    u = req.url.lower()
    if req.resource_type in ("media", "image", "font") or any(
        k in u for k in [".mp4", ".m3u8", ".webm", "video.twimg.com", "pbs.twimg.com/media"]
    ):
        return route.abort()
    return route.continue_()


def extract_tweet_body(article: Any) -> str:
    """Extract clean tweet body using testid selector with fallback."""
    txt_el = article.query_selector('[data-testid="tweetText"]')
    if txt_el:
        return (txt_el.inner_text() or "").strip()
    raw = article.inner_text() or ""
    lines = [ln.strip() for ln in raw.split("\n") if ln.strip()]
    return " ".join(lines[3:]) if len(lines) > 3 else " ".join(lines)


def scrape_tweets_from_url(
    page: Any, url: str, seen: Set[str], max_collect: int = 20, max_scrolls: int = 4
) -> Union[List[Dict[str, str]], str]:
    """Navigate to a search URL and extract fresh unseen tweet items."""
    results: List[Dict[str, str]] = []
    try:
        page.goto(url, timeout=45000, wait_until="domcontentloaded")
        if any(x in page.url.lower() for x in ["/login", "i/flow/login", "mode=login", "onboarding"]):
            return "AUTH_ERROR"
        if "account/access" in page.url.lower():
            return "LOCKED_ERROR"
        try:
            page.wait_for_selector('article[data-testid="tweet"]', timeout=15000)
        except Exception:
            try:
                body_txt = page.inner_text("body").lower()
                if any(k in body_txt for k in ["locked", "suspended", "unusual activity"]):
                    return "LOCKED_ERROR"
            except Exception:
                pass
            return results
    except Exception as exc:
        err = str(exc)
        logger.warning("Load error for %s: %s", url[:60], err)
        if any(k in err.lower() for k in ["proxy", "ns_error_proxy", "tunnel", "407"]):
            return f"PROXY_ERROR:{err[:160]}"
        return results

    checked_in_tab: Set[str] = set()
    for _ in range(max_scrolls):
        articles = page.query_selector_all('article[data-testid="tweet"]')
        for art in articles:
            if len(results) >= max_collect:
                return results
            try:
                link_el = art.query_selector('a[href*="/status/"]')
                if not link_el:
                    continue
                href = link_el.get_attribute("href") or ""
                tweet_url = f"https://x.com{href}"
                parts = href.strip("/").split("/")
                author = parts[0].lower() if parts else ""
                tid = tweet_url.split("/status/")[-1].split("?")[0]
                if not tid or tid in checked_in_tab or tid in seen:
                    continue
                checked_in_tab.add(tid)
                if not is_fresh(art, 24):
                    continue
                body = extract_tweet_body(art)
                if len(body) < 6:
                    continue
                results.append({"id": tid, "url": tweet_url, "author": author, "body": body})
            except Exception:
                continue
        page.evaluate("window.scrollBy(0, 1400)")
        page.wait_for_timeout(1500)
    return results


def run_scout_cycle(inbound_only: bool = False) -> None:
    """Run one full discovery and queue-filling cycle."""
    config = load_config()
    needs, inbound_accounts = calculate_needs()

    total_camo = 0 if inbound_only else sum(v["camo"] for v in needs.values())
    total_posts = 0 if inbound_only else sum(v["posts"] for v in needs.values())
    total_promo = 0 if inbound_only else sum(v["promo"] for v in needs.values())

    if not inbound_accounts and total_camo == 0 and total_posts == 0 and total_promo == 0:
        logger.info("All account trays are full.")
        return

    seen = load_seen()
    raw_inbound: List[Tuple[Dict[str, Any], Dict[str, str]]] = []
    raw_hubs: List[Dict[str, str]] = []
    raw_promos: List[Tuple[str, Dict[str, str]]] = []
    issue: Optional[str] = None

    scraper_dir = os.path.join(BASE_DIR, "profiles", "scraper")
    os.makedirs(scraper_dir, exist_ok=True)
    kwargs: Dict[str, Any] = {
        "persistent_context": True,
        "user_data_dir": scraper_dir,
        "headless": True,
        "os": "macos" if sys.platform == "darwin" else "linux",
        "firefox_user_prefs": {
            "network.auth.subresource-http-auth-allow": 2,
            "network.http.http3.enable": False,
        },
    }
    proxy_cfg = parse_proxy(config.get("scraper_proxy", ""))
    if proxy_cfg:
        kwargs["proxy"] = proxy_cfg
        kwargs["geoip"] = True

    t_start = time.time()
    with Camoufox(**kwargs) as context:
        context.route("**/*", block_heavy_media)
        page = context.pages[0] if context.pages else context.new_page()

        for item in inbound_accounts:
            acc = item["acc"]
            handle = acc["handle"].lower().lstrip("@")
            q_url = f"https://x.com/search?q={urllib.parse.quote(f'to:{handle} -filter:retweets')}&f=live"
            res = scrape_tweets_from_url(page, q_url, seen, max_collect=10, max_scrolls=2)
            if isinstance(res, str):
                issue = res
                break
            for tw in res:
                if tw["author"] != handle:
                    raw_inbound.append((acc, tw))

        if not issue and (total_camo > 0 or total_posts > 0):
            hub_query = config.get("hub_query", DEFAULT_HUB_QUERY)
            q_url = f"https://x.com/search?q={urllib.parse.quote(hub_query)}&f=live"
            res = scrape_tweets_from_url(page, q_url, seen, max_collect=total_camo + total_posts + 10, max_scrolls=4)
            if isinstance(res, str):
                issue = res
            else:
                raw_hubs = res

        if not issue and total_promo > 0:
            streams = list(config.get("search_streams", DEFAULT_STREAMS))
            random.shuffle(streams)
            target_raw = total_promo * 4
            for s_name, s_query in streams:
                if len(raw_promos) >= target_raw or issue:
                    break
                for tab in ["live", "top"]:
                    if len(raw_promos) >= target_raw:
                        break
                    q_url = f"https://x.com/search?q={urllib.parse.quote(s_query)}" + ("&f=live" if tab == "live" else "")
                    res = scrape_tweets_from_url(page, q_url, seen, max_collect=12, max_scrolls=2)
                    if isinstance(res, str):
                        issue = res
                        break
                    for tw in res:
                        raw_promos.append((s_name, tw))

    logger.info("Scraper session completed in %.1fs", time.time() - t_start)

    if issue:
        send_telegram(config.get("dashboard_telegram_token", ""), config.get("telegram_chat_id", ""), f"[Scout] Stopped: {issue}")
        logger.error("Scout cycle aborted: %s", issue)
        return

    now_ts = time.time()
    own_handles = {a["handle"].lower().lstrip("@") for a in load_accounts() if a.get("handle")}

    for acc, tw in raw_inbound:
        if tw["id"] in seen or tw["author"] in own_handles:
            continue
        seen.add(tw["id"])
        save_seen(tw["id"])

        q = load_queue(acc["id"])
        banter_hist = {u: ts for u, ts in q.get("banter_authors", {}).items() if now_ts - ts < 72 * 3600}
        q["banter_authors"] = banter_hist

        action, rtext, rtype = draft_inbound(config, acc["persona"], tw["body"])
        if rtype == "BANTER":
            author = tw["author"]
            if author in banter_hist or random.random() >= 0.20:
                save_queue(acc["id"], q)
                continue
            banter_hist[author] = now_ts
            save_queue(acc["id"], q)

        if action in ("reply", "like_only"):
            append_to_queue(acc["id"], "inbound", {
                "tweet_id": tw["id"], "url": tw["url"], "author": tw["author"],
                "rtype": rtype, "action": action, "text": rtext,
                "orig": tw["body"][:200], "found_ts": now_ts,
            })

    order = list(needs.keys())
    random.shuffle(order)
    rr_state: Dict[str, Any] = {"order": order, "camo": 0, "posts": 0, "promo": 0}
    recent_posts = load_recent_posts()

    hub_idx = 0
    while hub_idx < len(raw_hubs):
        target_aid = pick_round_robin(needs, "camo", rr_state)
        if not target_aid:
            break
        tw = raw_hubs[hub_idx]
        hub_idx += 1
        if tw["id"] in seen or tw["author"] in own_handles:
            continue
        seen.add(tw["id"])
        save_seen(tw["id"])

        reply = draft_camo_reply(config, needs[target_aid]["acc"]["persona"], tw["body"])
        if reply:
            append_to_queue(target_aid, "camo", {
                "tweet_id": tw["id"], "url": tw["url"], "author": tw["author"],
                "text": reply, "orig": tw["body"][:120],
            })
            needs[target_aid]["camo"] -= 1

    while True:
        target_aid = pick_round_robin(needs, "posts", rr_state)
        if not target_aid:
            break
        persona = needs[target_aid]["acc"]["persona"]
        standalone = None
        post_tid = f"orig_{int(time.time() * 1000)}_{random.randint(100, 999)}"

        use_hub = (hub_idx < len(raw_hubs)) and (random.random() < 0.5)
        while use_hub and hub_idx < len(raw_hubs):
            tw = raw_hubs[hub_idx]
            hub_idx += 1
            if tw["id"] in seen or tw["author"] in own_handles:
                continue
            seen.add(tw["id"])
            save_seen(tw["id"])
            cand = draft_hub_standalone(config, persona, tw["body"], recent_posts)
            if cand:
                standalone = cand
                post_tid = tw["id"]
                break

        if not standalone:
            standalone = draft_pure_standalone(config, persona, recent_posts)
        if not standalone:
            break

        append_to_queue(target_aid, "posts", {"tweet_id": post_tid, "text": standalone})
        record_recent_post(target_aid, standalone)
        recent_posts.append({"acc": target_aid, "text": standalone})
        needs[target_aid]["posts"] -= 1

    for s_name, tw in raw_promos:
        target_aid = pick_round_robin(needs, "promo", rr_state)
        if not target_aid:
            break
        if tw["id"] in seen or tw["author"] in own_handles:
            continue
        seen.add(tw["id"])
        save_seen(tw["id"])

        reply = draft_outreach(config, needs[target_aid]["acc"]["persona"], tw["body"], s_name)
        if reply:
            append_to_queue(target_aid, "promo", {
                "tweet_id": tw["id"], "url": tw["url"], "author": tw["author"],
                "stream": s_name, "text": reply, "orig": tw["body"][:240],
            })
            needs[target_aid]["promo"] -= 1

    logger.info("Scout cycle finished.")


if __name__ == "__main__":
    cfg = load_config()
    if "--once" in sys.argv:
        run_scout_cycle()
    else:
        logger.info("Scout daemon started.")
        cycle = 0
        while True:
            try:
                run_scout_cycle(inbound_only=(cycle % 3 != 0))
            except Exception as exc:
                logger.error("Scout cycle crashed: %s", exc)
                traceback.print_exc()
                send_telegram(cfg.get("dashboard_telegram_token", ""), cfg.get("telegram_chat_id", ""), f"[Scout] Error: {str(exc)[:250]}")
            cycle += 1
            wait_min = random.randint(25, 35)
            logger.info("Sleeping %d minutes until next check.", wait_min)
            time.sleep(wait_min * 60)
