"""Check job platforms and post new jobs, with referral links, to a Telegram channel.

Usage:
  python bot.py              # normal run (what GitHub Actions does)
  python bot.py --dry-run    # print messages instead of posting
  python bot.py --test       # post one sample job per platform to check the bot works
  python bot.py --invite-now # post + pin the referral-links message right away

Env vars: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (e.g. @mychannel or -100123...)
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.parse
import zlib
from pathlib import Path

import requests
import yaml

from sources import SOURCES, Job

ROOT = Path(__file__).parent
STATE_FILE = ROOT / "state" / "seen.json"
PLACEHOLDER = "PASTE"  # any link still containing this is treated as not set up


# ---------------------------------------------------------------- state
def load_state() -> dict[str, list[str]]:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {}


def save_state(state: dict[str, list[str]]) -> None:
    STATE_FILE.parent.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")


# ---------------------------------------------------------------- links
def referral_link(job: Job, pcfg: dict) -> tuple[str, bool]:
    """Return (link, is_referral). Falls back to the plain job URL."""
    tpl = (pcfg.get("job_link") or "").strip()
    if tpl and PLACEHOLDER not in tpl:
        return tpl.format(id=job.id, url=job.url), True
    return job.url, False


def _kw_regex(words: list[str]):
    """Whole-word match, so 'ai' doesn't match 'paid' and 'ml' doesn't match 'html'."""
    words = [w.strip().lower() for w in words if w and w.strip()]
    if not words:
        return None
    alts = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
    return re.compile(r"(?<![a-z0-9])(" + alts + r")(?![a-z0-9])", re.I)


def wanted(job: Job, cfg: dict, pcfg: dict) -> bool:
    """Filter on the job TITLE only: descriptions on these platforms almost all
    mention 'AI', and category tags are too broad, so both would let everything through."""
    text = job.title
    include = _kw_regex(pcfg.get("include_keywords") or cfg.get("include_keywords") or [])
    exclude = _kw_regex((cfg.get("exclude_keywords") or []) + (pcfg.get("exclude_keywords") or []))
    if include and not include.search(text):
        return False
    return not (exclude and exclude.search(text))


# ---------------------------------------------------------------- message
def build_message(job: Job, cfg: dict, pcfg: dict) -> tuple[str, dict]:
    e = html.escape
    name = pcfg.get("display_name", job.platform.title())
    link, is_ref = referral_link(job, pcfg)
    lines = [f"🆕 <b>{e(job.title)}</b>", f"🏢 {e(name)}"]
    if job.pay:
        lines.append(f"💰 {e(job.pay)}")
    meta = " · ".join(x for x in [job.location, job.commitment] if x)
    if meta:
        lines.append(f"📍 {e(meta)}")
    if job.summary:
        lines += ["", e(job.summary)]
    nudges = [m for m in (cfg.get("encouragement_messages") or []) if m]
    if nudges or job.spots_left:
        lines.append("")
    if job.spots_left and job.spots_left <= int(cfg.get("show_spots_left_below", 10)):
        lines.append(f"⏳ <b>Only {job.spots_left} spot{'s' if job.spots_left != 1 else ''} left</b>")
    if nudges:  # same job always gets the same line; different jobs rotate
        lines.append(f"⚡ {e(nudges[zlib.crc32(job.id.encode()) % len(nudges)])}")
    lines += ["", f'👉 <a href="{e(link)}">Apply here</a>']
    invite = (pcfg.get("invite_link") or "").strip()
    if invite and PLACEHOLDER not in invite and not is_ref:
        lines.append(f'🔗 New to {e(name)}? <a href="{e(invite)}">Sign up with my referral link</a> first')
    footer = (cfg.get("message_footer") or "").strip()
    if footer and PLACEHOLDER not in footer:
        lines += ["", e(footer)]
    tag = "#" + job.platform
    lines.append(tag)

    markup = {"inline_keyboard": [[{"text": f"Apply on {name}", "url": link}]]}
    return "\n".join(lines), markup


# ---------------------------------------------------------------- telegram
def tg(token: str, method: str, payload: dict) -> dict:
    """Call a Telegram Bot API method, waiting out rate limits."""
    url = f"https://api.telegram.org/bot{token}/{method}"
    for _ in range(5):
        r = requests.post(url, json=payload, timeout=30)
        if r.status_code == 429:  # rate limited: wait as told
            time.sleep(r.json().get("parameters", {}).get("retry_after", 5) + 1)
            continue
        if not r.ok:
            raise RuntimeError(f"Telegram {method} error {r.status_code}: {r.text[:300]}")
        return r.json().get("result") or {}
    raise RuntimeError("Telegram kept rate-limiting; giving up for this run")


def send(token: str, chat_id: str, text: str, markup: dict | None = None) -> int:
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if markup:
        payload["reply_markup"] = markup
    return tg(token, "sendMessage", payload).get("message_id", 0)


def check_telegram(token: str, chat_id: str) -> bool:
    """Say clearly what's wrong if the token or channel setup is broken (never prints the token)."""
    try:
        me = requests.get(f"https://api.telegram.org/bot{token}/getMe", timeout=30)
    except Exception as ex:
        print(f"[telegram] could not reach Telegram: {ex}")
        return False
    if not me.ok:
        print(f"[telegram] BOT TOKEN REJECTED ({me.status_code}). Copy it again from @BotFather "
              f"(/mybots -> your bot -> API Token) into the TELEGRAM_BOT_TOKEN secret. "
              f"Token shape seen: {len(token)} chars, {'has' if ':' in token else 'MISSING'} ':'")
        return False
    bot_user = me.json()["result"]["username"]
    try:
        chat = tg(token, "getChat", {"chat_id": chat_id})
        member = tg(token, "getChatMember", {"chat_id": chat_id, "user_id": me.json()["result"]["id"]})
    except Exception as ex:
        print(f"[telegram] bot @{bot_user} OK, but channel {chat_id!r} problem: {ex}\n"
              f"  -> check TELEGRAM_CHAT_ID (e.g. @freelancers_op) and that the bot is an admin there")
        return False
    if member.get("status") != "administrator" or not member.get("can_post_messages", True):
        print(f"[telegram] @{bot_user} is not an admin with 'Post messages' in {chat_id}")
        return False
    # in channels pinning is covered by 'edit messages'; can_pin_messages only exists in groups
    if chat.get("type") != "channel" and not member.get("can_pin_messages", False):
        print(f"[telegram] note: @{bot_user} can't pin in {chat_id} (turn on 'Pin messages')")
    print(f"[telegram] OK: @{bot_user} -> {chat.get('title')} ({chat_id})")
    return True


# ---------------------------------------------------------------- pinned invite post
META_FILE = ROOT / "state" / "meta.json"


def load_meta() -> dict:
    return json.loads(META_FILE.read_text(encoding="utf-8")) if META_FILE.exists() else {}


def save_meta(meta: dict) -> None:
    META_FILE.parent.mkdir(exist_ok=True)
    META_FILE.write_text(json.dumps(meta, indent=1, sort_keys=True), encoding="utf-8")


def invite_links(cfg: dict) -> list[dict]:
    """Platforms from invite_post.links plus every platform's invite_link."""
    ip = cfg.get("invite_post") or {}
    items = [dict(x) for x in (ip.get("links") or []) if x and x.get("link")]
    if ip.get("include_job_platforms", True):
        for key, pcfg in (cfg.get("platforms") or {}).items():
            pcfg = pcfg or {}
            if pcfg.get("enabled", True) and pcfg.get("invite_link"):
                items.append({"name": pcfg.get("display_name", key.title()), "link": pcfg["invite_link"],
                              "note": pcfg.get("invite_note", "")})
    return [x for x in items if PLACEHOLDER not in x["link"]]


def build_invite_post(cfg: dict) -> tuple[str, dict] | None:
    ip = cfg.get("invite_post") or {}
    items = invite_links(cfg)
    if not items:
        return None
    e = html.escape
    lines = [f"<b>{e(ip.get('title') or '📌 Join these platforms with my referral links')}</b>", ""]
    for x in items:
        note = f" - {e(x['note'])}" if x.get("note") else ""
        lines.append(f'• <a href="{e(x["link"])}">{e(x["name"])}</a>{note}')
    if ip.get("text"):
        lines += ["", e(ip["text"])]
    buttons = [[{"text": f"Join {x['name']}", "url": x["link"]}] for x in items[:10]]
    return "\n".join(lines), {"inline_keyboard": buttons}


def maybe_post_invites(cfg: dict, token: str, chat_id: str, dry: bool, force: bool = False) -> None:
    """Post + pin the invite message every N days, unpinning the previous one."""
    ip = cfg.get("invite_post") or {}
    if not ip.get("enabled", True):
        return
    msg = build_invite_post(cfg)
    if not msg:
        print("[invite post] no invite links filled in yet - skipping")
        return
    meta = load_meta()
    last = meta.get("invite_post", {})
    days = float(ip.get("repost_every_days", 7))
    age_days = (time.time() - last.get("posted_at", 0)) / 86400
    if not force and age_days < days:
        return
    text, markup = msg
    if dry:
        print("-" * 60 + "\n[invite post]\n" + text)
        return
    mid = send(token, chat_id, text, markup)
    try:
        if last.get("message_id"):
            tg(token, "unpinChatMessage", {"chat_id": chat_id, "message_id": last["message_id"]})
    except Exception as ex:
        print(f"[invite post] could not unpin old post: {ex}")
    try:
        tg(token, "pinChatMessage", {"chat_id": chat_id, "message_id": mid, "disable_notification": True})
    except Exception as ex:
        print(f"[invite post] posted but could not pin (give the bot 'Pin messages' admin right): {ex}")
    meta["invite_post"] = {"posted_at": time.time(), "message_id": mid}
    save_meta(meta)
    print("[invite post] posted and pinned")


# ---------------------------------------------------------------- weekly growth posts
def pay_per_hour(pay: str) -> float | None:
    """Rough top-of-range hourly rate from strings like '$75-250/hr', '$130k – 165k/yr'."""
    s = pay.lower().replace(",", "")
    nums = [float(n) * (1000 if k else 1) for n, k in re.findall(r"(\d+(?:\.\d+)?)\s*(k)?", s.split("(")[0])]
    if not nums or "$" not in s:
        return None
    top = max(nums)
    if "/hr" in s or "hour" in s:
        return top
    if "/yr" in s or "year" in s:
        return top / 2000
    if "/month" in s or "month" in s:
        return top / 160
    return None  # per task / one-time: not comparable


def build_top_jobs_post(cfg: dict, platforms: dict, fetched: dict, n: int) -> tuple[str, dict] | None:
    cands = []
    for key, jobs in fetched.items():
        pcfg = platforms.get(key) or {}
        for j in jobs:
            rate = pay_per_hour(j.pay)
            if rate and wanted(j, cfg, pcfg) and open_to_india(j):
                cands.append((rate, j, pcfg))
    cands.sort(key=lambda c: c[0], reverse=True)
    picked, per_platform, titles = [], {}, set()
    for rate, j, pcfg in cands:  # max 2 per platform, no repeated titles
        if per_platform.get(j.platform, 0) >= 2 or j.title.lower() in titles:
            continue
        picked.append((j, pcfg))
        per_platform[j.platform] = per_platform.get(j.platform, 0) + 1
        titles.add(j.title.lower())
        if len(picked) == n:
            break
    if not picked:
        return None
    e = html.escape
    lines = [f"🔥 <b>Top {len(picked)} highest-paying roles open right now</b>",
             "<i>Remote, open to applicants from India</i>", ""]
    for i, (j, pcfg) in enumerate(picked, 1):
        link, _ = referral_link(j, pcfg)
        name = pcfg.get("display_name", j.platform.title())
        lines.append(f'{i}. <a href="{e(link)}">{e(j.title)}</a>\n    {e(name)} · 💰 {e(j.pay)}')
    lines += ["", "📤 Know someone who'd want these? Forward this post!"]
    return "\n".join(lines), share_markup(cfg)


def share_markup(cfg: dict) -> dict | None:
    handle = (cfg.get("_chat_id") or "").lstrip("@")
    if not handle or handle.lstrip("-").isdigit():
        return None
    gp = cfg.get("growth_posts") or {}
    text = gp.get("share_text") or "Remote AI & tech jobs paying in dollars, posted as soon as they open 👇"
    url = "https://t.me/share/url?" + urllib.parse.urlencode({"url": f"https://t.me/{handle}", "text": text})
    return {"inline_keyboard": [[{"text": "📤 Share with a friend", "url": url}]]}


def build_share_post(cfg: dict) -> tuple[str, dict | None]:
    gp = cfg.get("growth_posts") or {}
    sr = gp.get("share_reminder") or {}
    handle = cfg.get("_chat_id") or ""
    text = sr.get("text") or ("🙌 <b>Know someone looking for remote work?</b>\n\n"
                              "Forward {channel} to a friend, classmate or colleague. Every new job here "
                              "is posted the moment it opens, so the earlier they join, the better their chances.\n\n"
                              "Thanks for helping this channel grow! 💙")
    return text.replace("{channel}", html.escape(handle)), share_markup(cfg)


def maybe_post_growth(cfg, platforms, fetched, token, chat_id, dry, force=False) -> None:
    gp = cfg.get("growth_posts") or {}
    meta = load_meta()
    gmeta = meta.setdefault("growth", {})
    now = time.time()
    cfg["_chat_id"] = chat_id
    changed = False

    tj = gp.get("top_jobs") or {}
    due = now - gmeta.get("top_jobs_at", 0) >= float(tj.get("every_days", 7)) * 86400
    if tj.get("enabled", True) and (due or force):
        # platforms checked less often may be missing from this run: fetch them now
        for key, pcfg in platforms.items():
            if key not in fetched and (pcfg or {}).get("enabled", True) and key in SOURCES:
                try:
                    fetched[key] = SOURCES[key]()
                except Exception as ex:
                    print(f"[top jobs] {key} unavailable: {ex}")
        post = build_top_jobs_post(cfg, platforms, fetched, int(tj.get("count", 5)))
        if post and dry:
            print("-" * 60 + "\n[top jobs post]\n" + post[0])
        elif post:
            send(token, chat_id, *post)
            gmeta["top_jobs_at"] = now
            changed = True
            print("[top jobs post] posted")

    sr = gp.get("share_reminder") or {}
    every = float(sr.get("every_days", 7)) * 86400
    if "share_at" not in gmeta and not force:
        gmeta["share_at"] = now - every / 2  # first one mid-week, not on the same run as top jobs
        changed = True
    elif sr.get("enabled", True) and (force or now - gmeta["share_at"] >= every):
        text, markup = build_share_post(cfg)
        if dry:
            print("-" * 60 + "\n[share reminder]\n" + text)
        else:
            send(token, chat_id, text, markup)
            gmeta["share_at"] = now
            changed = True
            print("[share reminder] posted")

    mo = gp.get("motivation") or {}
    msgs = [m for m in (mo.get("messages") or []) if m and m.strip()]
    every = float(mo.get("every_days", 2)) * 86400
    if mo.get("enabled", True) and msgs:
        if "motivation_at" not in gmeta and not force:
            gmeta["motivation_at"] = now - every * 0.75  # first one soon, not on this run
            changed = True
        elif force or now - gmeta["motivation_at"] >= every:
            i = gmeta.get("motivation_next", 0) % len(msgs)  # rotate through the list in order
            text = html.escape(msgs[i].strip()).replace("{channel}", html.escape(chat_id))
            text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)  # **bold** -> bold
            if dry:
                print("-" * 60 + f"\n[motivation {i + 1}/{len(msgs)}]\n" + text)
            else:
                send(token, chat_id, text)
                gmeta["motivation_at"] = now
                gmeta["motivation_next"] = i + 1
                changed = True
                print(f"[motivation] posted message {i + 1}/{len(msgs)}")

    if changed and not dry:
        save_meta(meta)


# ---------------------------------------------------------------- one-off showcase
def open_to_india(job: Job) -> bool:
    """True if the job looks open to applicants in India (remote with no country limit, or India listed)."""
    title, loc = job.title.lower(), job.location.lower()
    if "india" in loc or "india" in title:
        return True
    if any(w in title for w in ("on-site", "onsite", "in-person", "hybrid")):
        return False
    if " only" in loc or "only " in loc:
        return False
    # descriptions like "Texas-based developers", "Boston-area", "US-based professionals"
    if re.search(r"\b[\w.]+[- ](based|area|residents?)\b", job.summary, re.I) and "india" not in job.summary.lower():
        return False
    head = loc.split("·")[0].strip()
    if head in ("", "remote", "anywhere", "worldwide", "global") or "anywhere" in loc or "worldwide" in loc:
        return True
    # a remote job listing specific countries ("Remote · Brazil, Canada") or a city/country only
    return False


def _showcase_rank(job: Job, pcfg: dict) -> tuple:
    _, has_ref = referral_link(job, pcfg)
    return (not has_ref,)


def showcase(cfg, platforms, n, token, chat_id, dry, delay) -> int:
    """Post a header, N open jobs (spread across platforms) and a closing message.
    Doesn't touch state: these jobs are already known, so they won't be re-posted later."""
    sc = cfg.get("showcase") or {}
    pools = []
    for key, pcfg in platforms.items():
        pcfg = pcfg or {}
        if not pcfg.get("enabled", True) or key not in SOURCES:
            continue
        try:
            jobs = [j for j in SOURCES[key]() if wanted(j, cfg, pcfg) and open_to_india(j)]
        except Exception as ex:
            print(f"[{key}] FETCH FAILED: {ex}")
            continue
        jobs.sort(key=lambda j: j.posted_at or "", reverse=True)  # newest first
        # drop duplicate titles (some platforms repeat a role per city)
        uniq, titles = [], set()
        for j in jobs:
            if j.title.lower() not in titles:
                titles.add(j.title.lower())
                uniq.append(j)
        if uniq:
            weight = int(pcfg.get("showcase_weight", 1 if _showcase_rank(uniq[0], pcfg)[0] else 2))
            pools.append((key, pcfg, uniq, weight))
        print(f"[{key}] {len(uniq)} open matching jobs open to India")

    # round-robin, platforms with your per-job referral link get 2 picks per round
    picked = []
    while len(picked) < n and any(p[2] for p in pools):
        for key, pcfg, jobs, weight in pools:
            for _ in range(weight):
                if jobs and len(picked) < n:
                    picked.append((jobs.pop(0), pcfg))

    header = sc.get("header") or "📢 <b>Currently open roles</b>\n\nHere are some roles you can apply to right now 👇"
    closing = sc.get("closing") or ("✅ <b>That's the current list.</b>\n\nLatest jobs will be posted here as soon as "
                                     "they arrive. Turn on notifications 🔔 so you don't miss them!")
    posts = [build_message(j, cfg, p) for j, p in picked]
    posts = [(t.replace("🆕", "💼", 1), m) for t, m in posts]  # not new, just open
    messages = [(header, None)] + posts + [(closing, None)]
    for text, markup in messages:
        if dry:
            print("-" * 60 + "\n" + text)
            continue
        try:
            send(token, chat_id, text, markup)
        except Exception as ex:
            print(f"showcase post failed: {ex}")
            return 1
        time.sleep(delay)
    print(f"showcase: {len(picked)} jobs {'printed (dry run)' if dry else 'posted'}: "
          + ", ".join(f"{j.platform}" for j, _ in picked))
    return 0


# ---------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print instead of posting")
    ap.add_argument("--test", action="store_true", help="post one sample job per platform")
    ap.add_argument("--invite-now", action="store_true", help="post + pin the invite message now")
    ap.add_argument("--growth-now", action="store_true",
                    help="post the weekly top-jobs post and share reminder right away")
    ap.add_argument("--showcase", type=int, metavar="N", default=0,
                    help="one-off: post N currently open jobs between a header and a closing message")
    args = ap.parse_args()

    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
    platforms: dict = cfg.get("platforms") or {}
    max_posts = int(cfg.get("max_posts_per_run", 15))
    delay = float(cfg.get("seconds_between_posts", 4))

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip().strip('"').strip("'")
    if token.lower().startswith("bot") and ":" in token[3:]:
        token = token[3:]  # pasted as "bot123:ABC" -> "123:ABC"
    chat_id = (os.environ.get("TELEGRAM_CHAT_ID", "") or str(cfg.get("telegram_chat_id") or "")).strip()
    if chat_id and not chat_id.startswith(("@", "-")) and not chat_id.isdigit():
        chat_id = "@" + chat_id  # "freelancers_op" -> "@freelancers_op"
    dry = args.dry_run or not token or not chat_id
    if dry and not args.dry_run:
        print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set -> dry run (nothing posted, state not saved)")

    if not dry and not check_telegram(token, chat_id):
        dry = True
        print("-> Telegram not usable: checking jobs but NOT posting or saving this run")

    if args.showcase:
        return showcase(cfg, platforms, args.showcase, token, chat_id, dry, delay)

    state = load_state()
    meta = load_meta()
    fetched: dict[str, list[Job]] = {}
    to_post: list[tuple[Job, dict]] = []
    failures = 0

    for key, pcfg in platforms.items():
        pcfg = pcfg or {}
        if not pcfg.get("enabled", True):
            continue
        fetch = SOURCES.get(key)
        if not fetch:
            print(f"[{key}] no fetcher in sources.py, skipping")
            continue
        every = float(pcfg.get("check_every_minutes", 0))
        last_check = meta.setdefault("last_checked", {}).get(key, 0)
        if every and not args.test and time.time() - last_check < every * 60 - 30:
            continue  # this platform is checked less often (see config.yaml)
        try:
            jobs = fetch()
            meta["last_checked"][key] = time.time()
        except Exception as ex:  # one broken site must not stop the others
            failures += 1
            print(f"[{key}] FETCH FAILED: {ex}")
            continue
        if not jobs:
            print(f"[{key}] 0 jobs returned (site may have changed) - skipping, state kept")
            continue

        fetched[key] = jobs
        if args.test:  # one sample per platform, state untouched
            to_post.append((jobs[0], pcfg))
            continue

        seen = set(state.get(key, []))
        new = [j for j in jobs if j.id not in seen]
        if key not in state:
            # First time we see this platform: remember everything, post nothing,
            # so the channel isn't flooded with hundreds of existing jobs.
            print(f"[{key}] first run: remembering {len(jobs)} existing jobs, posting none")
            state[key] = sorted(j.id for j in jobs)
            continue
        if len(new) > 40 and len(new) > 0.6 * len(jobs):
            print(f"[{key}] {len(new)}/{len(jobs)} look new - probably a site change; re-seeding without posting")
            state[key] = sorted(seen | {j.id for j in jobs})
            continue

        skipped = [j for j in new if not wanted(j, cfg, pcfg)]
        for j in skipped:  # filtered out: mark seen so they aren't re-checked
            seen.add(j.id)
        state[key] = sorted(seen)
        fresh = [j for j in new if j not in skipped]
        print(f"[{key}] {len(jobs)} jobs, {len(fresh)} new to post, {len(skipped)} filtered out")
        to_post += [(j, pcfg) for j in fresh]

    # oldest first so the channel reads in order; leftovers go next run
    to_post.sort(key=lambda t: t[0].posted_at or "")
    posted = 0
    for job, pcfg in to_post[:max_posts]:
        text, markup = build_message(job, cfg, pcfg)
        if dry:
            print("-" * 60 + "\n" + text)
        else:
            try:
                send(token, chat_id, text, markup)
            except Exception as ex:
                print(f"post failed for {job.platform}/{job.id}: {ex}")
                break  # stop; unposted jobs stay unseen and retry next run
            time.sleep(delay)
        if not args.test:
            state.setdefault(job.platform, [])
            if job.id not in state[job.platform]:
                state[job.platform].append(job.id)
        posted += 1

    if len(to_post) > max_posts:
        # not-yet-posted jobs were never added to state, so they go out next run
        print(f"{len(to_post) - max_posts} more queued for the next run")

    if not dry and not args.test:
        save_state(state)
        save_meta(meta)
    if not args.test or args.invite_now:
        try:
            maybe_post_invites(cfg, token, chat_id, dry, force=args.invite_now or args.dry_run)
        except Exception as ex:
            print(f"[invite post] failed: {ex}")
    if not args.test:
        try:
            maybe_post_growth(cfg, platforms, fetched, token, chat_id, dry,
                              force=args.growth_now or args.dry_run)
        except Exception as ex:
            print(f"[growth posts] failed: {ex}")
    print(f"done: {posted} posted{' (dry run)' if dry else ''}")
    return 1 if failures == len([p for p in platforms.values() if (p or {}).get("enabled", True)]) else 0


if __name__ == "__main__":
    sys.exit(main())
