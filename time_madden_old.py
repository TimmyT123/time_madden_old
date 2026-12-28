# VERSION: time_madden_old_v22.23.py
# v22.23: Preserve champion identities outside the live member list; private refresh and name correction.
# v22.22: Private Admin team-ownership audit in DM or WURD server, real duplicate-claim detection and explicit errors.
# v22.21: Private per-Admin temporary AP website access codes, revocation and live role rechecks. Keep owner ADMIN_TOKEN private.
# v22.20: Align reminders and AP bulletins with no-FW rules; show 72-hour playoff completion deadlines without automating outcomes; expand rule manager pages.
# v22.19: Insert rules after the selected rule, renumber the remainder, and keep published rule posts in order.
# v22.18: Label the interactive rule deletion and confirmation controls Delete/Archive Rule.
# v22.17: Private interactive rule manager with browse/edit/archive/add/sync controls and safe concurrent edits.
# v22.16: Set standard timed league advances to 3 PM Arizona, retaining 24/48-hour cycles and untimed playoffs.
# v22.15: Restrict technical commands to the configured bot maintainer; separate commissioner announcements.
# v22.14: Add AP website access and save/post instructions to the private Admin menu.
# v22.13: Organize public/private help, add !admin, and allow WURD Admin role to manage rules in DM.
# v22.12: Fix forum flyer call to match poster signature; anthem handled by shared poster.
# v22.11: Explicit flyer display order and live round heading in forum path.
# v22.10: Untimed playoffs; repair existing playoff deadline displays on startup.
# v22.9: Guided playoff seed_advance with pending matchups and explicit DM advance.
# v22.8: Mark regular-season division games; hide ownership in all schedules; preserve advance parsing.
# v22.7: Refresh flyer team IDs per request, pass live week, and reject incomplete poster data.
# v22.6: Load .env before importing scheduler/pregame modules.
# v22.5: Broadcast-only 20-minute pregame previews in #game-streams.
# v22.4: reworded the warning message
# v22.3: Commissioner !welcome posts to lobby-talk and records joining week in new-recruits.
# v22.2: !s20 operates in authorized bot DMs; no control channel required.
# v21 TEST: Route advances and GG to separate MacroDroid webhooks. Do not deploy until advance macro is verified.
# MODIFIED SECTIONS: no-communication storage/helpers, pre-advance watcher, advance channel cleanup snapshot, admin help, !nocomm command, and startup loops.
# This file is time_madden_old.py, dev on the windows laptop and automatically runs on the raspberrync
#!/usr/bin/env python3

import time
import nextcord  # Import the nextcord library for interacting with Discord's API
from nextcord.ext import commands  # Import commands module for bot commands
import random
import re  # Import regex for pattern matching in strings
from datetime import datetime, timedelta, timezone as dt_timezone
from pytz import timezone  # Import timezone handling for managing time zones
import pytz  # Import pytz for timezone support
import Wurd24Scheduler as wrd  # Import a custom scheduler module named Wurd24Scheduler
import csv  # Import CSV module for handling CSV files
import json
from dotenv import load_dotenv
import os
import sys
import asyncio
import logging
import requests
import hashlib
import secrets
import sqlite3
from contextlib import closing
import shutil
import tempfile

# Load configuration BEFORE importing modules that read environment variables at import time.
load_dotenv()
import game_scheduler
import pregame_broadcaster

from nextcord import File, AllowedMentions

from collections import defaultdict, OrderedDict
import glob

from logging.handlers import RotatingFileHandler
from nfl_teams_divisions import nfl_teams  # Import the complete NFL teams mapping

from ai_bot.ai_handler import generate_ai_reply, should_bot_stay_quiet
from ai_bot.ai_responses import is_bot_mentioned
from ai_bot.ai_memory import update_last_message_time

from ai_bot.lobby_bot import lobby_personality_loop, load_ai_advance_info
from flyers.pipeline import handle_game_stream_post
from flyers.renderer import generate_flyer_with_fallback
from flyers.ai_generator import build_flyer_caption, build_flyer_image_prompt
from flyers.registry import registry_has, registry_put
from flyers.poster import post_flyer_with_everyone, watch_first_link_and_edit

try:
    from zoneinfo import ZoneInfo
    def _tz(name: str): return ZoneInfo(name)
except Exception:
    import pytz
    def _tz(name: str): return pytz.timezone(name)


TEST = False  # Debug mode variable. If True, print outputs instead of sending to Discord advance or schedule forum

# Configuration loaded above, before scheduler/pregame imports.
token = os.getenv('DISCORD_BOT_TOKEN')

GUILD_ID = int(os.getenv("GUILD_ID"))  # WURD_CHAMPIONSHIPS
CATEGORY_ID = int(os.getenv("CATEGORY_ID"))  # Text Channels
ADMIN_ROLE_NAME = 'Admin'  # Admin role name
GAME_CHANNEL_COMMISSIONER_ROLE_NAME = os.getenv(
    "GAME_CHANNEL_COMMISSIONER_ROLE_NAME", "Commissioner"
).strip() or "Commissioner"
# AUTHORIZED_USERS stored as comma-separated string -> convert to list of ints
AUTHORIZED_USERS = [int(uid.strip()) for uid in os.getenv("AUTHORIZED_USERS", "").split(",") if uid.strip()]  # Bernard and me

# One explicit Discord account may perform technical maintenance. No role or
# AUTHORIZED_USERS fallback: an unset/invalid value disables the technical commands.
_maintainer_id_raw = os.getenv("WURD_BOT_MAINTAINER_ID", "").strip()
WURD_BOT_MAINTAINER_ID = (
    int(_maintainer_id_raw)
    if re.fullmatch(r"[0-9]{16,22}", _maintainer_id_raw) and int(_maintainer_id_raw) > 0
    else None
)

# ===============================
# WURD RULES SYSTEM
# ===============================
# Rule management is private (DM only) and requires WURD's Admin role.
# No additional Discord user-ID allowlist is required.
RULES_FILE = os.getenv("RULES_FILE", "data/rules.json")
RULES_DEFAULT_FILE = os.getenv("RULES_DEFAULT_FILE", "rules_default.json")
RULES_CHANNEL_ID = int(os.getenv("RULES_CHANNEL_ID", "0") or 0)
RULES_CHANNEL_NAME = os.getenv("RULES_CHANNEL_NAME", "league-rules").strip().lower() or "league-rules"
RULES_LOCK = asyncio.Lock()

# Key: channel_id, Value: {"created_at": datetime, "member_ids": [member1_id, member2_id], "responses": set()}
channel_activity_tracker = {}

# Add a new dictionary to track last reminder times - used in check_inactivity function
last_reminder_time = {}

# Configure logging
logger = logging.getLogger('discord_bot')
logger.setLevel(logging.INFO)

# Create a console handler with utf-8 encoding
console_handler = logging.StreamHandler(sys.stdout)  # Use sys.stdout for standard output
console_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))

# Create a rotating file handler with utf-8 encoding
file_handler = RotatingFileHandler('bot.log', maxBytes=5 * 1024 * 1024, backupCount=5, encoding='utf-8')


# === GG ALERT CONFIG (put this near the top; before on_message) ===
GG_COOLDOWN_SEC = 600  # 10 minutes
_last_gg_alert_ts = 0.0

EXPORT_RETRY_IN_PROGRESS = False
EXPORT_MAX_ATTEMPTS = 5
EXPORT_RETRY_DELAY = 120  # seconds

startup_loops_started = False
game_scheduler_view_registered = False
members_synced_on_startup = False
personality_loop_started = False

GG_WORD_RE = re.compile(
    r"\b(?:ggs?|good\s+game|great\s+game)\b",
    re.IGNORECASE
)

DEFAULT_LEAGUE_ID = os.getenv("DEFAULT_LEAGUE_ID", "1886931")

# Use YOUR provided IDs from .env (see sample below)
GG_GUILD_ID = int(os.getenv("GG_GUILD_ID", "0") or 0)
GG_CATEGORY_ID = int(os.getenv("GG_CATEGORY_ID", "0") or 0)  # category that holds your game threads/channels
GG_ALERT_CHANNEL_ID = int(os.getenv("GG_ALERT_CHANNEL_ID", "0") or 0)  # where the bot will post the alert
GG_ALERT_MENTION_USER_ID = int(os.getenv("GG_ALERT_MENTION_USER_ID", "0") or 0)  # who to @mention in the alert

GAME_STREAMS_FORUM_ID = int(os.getenv("GAME_STREAMS_FORUM_ID", "0") or 0)
GAME_STREAMS_CHANNEL_ID = int(os.getenv("GAME_STREAMS_CHANNEL_ID", "0") or 0)
STREAMERS_JSON_PATH = os.getenv(
    "STREAMERS_JSON_PATH",
    f"/home/pi/projects/madden_flask_app/uploads/{DEFAULT_LEAGUE_ID}/streamers.json"
)
LOGOS_DIR = os.getenv("LOGOS_DIR", "flyers/assets/logos")
FLYER_OUT_DIR = os.getenv("FLYER_OUT_DIR", "./static/flyers")
EVERYONE_MENTIONS = AllowedMentions(everyone=True, users=False, roles=False, replied_user=False)

TEAM_NAME_TO_ID = {}

WURD_LOGO_PATH = "flyers/assets/wurd_logo.png"

ADVANCE_INFO_FILE = "/home/pi/projects/advance_info.json"
ADVANCE_HOUR_AZ = 15  # Standard timed advance target: 3 PM Arizona.
PLAYOFF_DEADLINE_HOURS = 72  # Completion deadline, not an automatic advance or forfeit.

# ===============================
# AI GAME-CHANNEL SCHEDULING ASSISTANT
# ===============================
# Quiet by default. The AI sees matchup context on participant messages, but
# Discord receives a bot message only when the AI explicitly returns a valid
# JSON decision with should_respond=true.
GAME_AI_SCHEDULER_ENABLED = False
GAME_AI_SCHEDULER_HISTORY_LIMIT = int(os.getenv("GAME_AI_SCHEDULER_HISTORY_LIMIT", "24") or 24)
GAME_AI_SCHEDULER_COOLDOWN_MINUTES = int(os.getenv("GAME_AI_SCHEDULER_COOLDOWN_MINUTES", "30") or 30)
GAME_AI_GAME_DURATION_MINUTES = int(os.getenv("GAME_AI_GAME_DURATION_MINUTES", "60") or 60)
# 90 minutes before advance gives roughly 60 minutes to play plus setup/overtime/disconnect room.
GAME_AI_ADVANCE_BUFFER_MINUTES = int(os.getenv("GAME_AI_ADVANCE_BUFFER_MINUTES", "90") or 90)
GAME_AI_SCHEDULER_STATE_FILE = "data/game_ai_scheduler_state.json"
# Day 2 begins about 24 hours before the next advance in WURD's roughly 48-hour advance cycle.
GAME_AI_DAY2_HOURS_BEFORE_ADVANCE = int(os.getenv("GAME_AI_DAY2_HOURS_BEFORE_ADVANCE", "24") or 24)
GAME_AI_DAY2_POLL_SECONDS = int(os.getenv("GAME_AI_DAY2_POLL_SECONDS", "600") or 600)
_game_ai_scheduler_lock = asyncio.Lock()

# ===============================
# COMMISSIONER ADVANCE REMINDERS
# ===============================
# #commish-rm channel. The .env value can override this default if needed.
COMMISSIONER_ADVANCE_CHANNEL_ID = int(
    os.getenv(
        "COMMISSIONER_ADVANCE_CHANNEL_ID",
        "1144691107209412618"
    ) or 0
)
COMMISSIONER_ROLE_NAME = os.getenv(
    "COMMISSIONER_ROLE_NAME",
    ADMIN_ROLE_NAME
).strip() or ADMIN_ROLE_NAME
COMMISSIONER_ADVANCE_FOLLOWUP_MINUTES = int(
    os.getenv("COMMISSIONER_ADVANCE_FOLLOWUP_MINUTES", "30") or 30
)
COMMISSIONER_ADVANCE_POLL_SECONDS = int(
    os.getenv("COMMISSIONER_ADVANCE_POLL_SECONDS", "30") or 30
)
COMMISSIONER_ADVANCE_STATE_FILE = "data/commissioner_advance_reminder.json"
_commissioner_claim_lock = asyncio.Lock()

# ===============================
# NO-COMMUNICATION SEASON TRACKER
# ===============================
NO_COMM_HISTORY_FILE = os.getenv("NO_COMM_HISTORY_FILE", "data/no_communication_history.json")
# Keep season tracking active, but do not post automatic no-communication warnings to #commish-rm.
# Set NO_COMM_COMMISH_WARNING_ENABLED=true in .env later if commissioners want those alerts back.
NO_COMM_COMMISH_WARNING_ENABLED = os.getenv("NO_COMM_COMMISH_WARNING_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
NO_COMM_PRE_ADVANCE_MINUTES = int(os.getenv("NO_COMM_PRE_ADVANCE_MINUTES", "30") or 30)
NO_COMM_POLL_SECONDS = int(os.getenv("NO_COMM_POLL_SECONDS", "60") or 60)
_no_comm_lock = asyncio.Lock()


# =========================
# GAMES OF THE WEEK SYSTEM
# =========================

GOTW_CONFIG_FILE = "data/gotw_config.json"
GOTW_STATE_FILE = "data/gotw_state.json"

_current_gotw_pairs = set()

PLAYOFF_WEEKS = {19, 20, 21, 23}   # WC, Div, Conf, Super Bowl

def should_use_ai_flyer(week: int | None, t1: str, t2: str) -> bool:
    if not week:
        return False

    # Playoffs + Super Bowl ALWAYS AI
    if week in PLAYOFF_WEEKS:
        return True

    pair = tuple(sorted((t1, t2)))
    if pair in _current_gotw_pairs:
        return True

    return False

os.makedirs(os.path.dirname(FLYER_OUT_DIR), exist_ok=True)


def load_gotw_config():
    default_config = {
        "enabled": True,
        "start_week": 5,
        "min_games": 2,
        "max_games": 5,
        "delay_seconds": 480
    }

    try:
        if os.path.exists(GOTW_CONFIG_FILE):
            with open(GOTW_CONFIG_FILE, "r") as f:
                loaded = json.load(f)
                default_config.update(loaded)
    except Exception as e:
        print(f"[GOTW] Failed to load config: {e}")

    return default_config


def load_gotw_state():
    if os.path.exists(GOTW_STATE_FILE):
        try:
            with open(GOTW_STATE_FILE, "r") as f:
                return json.load(f)
        except:
            pass
    return {}


def save_gotw_state(state):
    try:
        with open(GOTW_STATE_FILE, "w") as f:
            json.dump(state, f)
    except Exception as e:
        print(f"[GOTW] Failed to save state: {e}")


def same_division_check(teamA, teamB):
    # Convert canonical uppercase names to proper case
    teamA_proper = teamA.title()
    teamB_proper = teamB.title()

    divA = nfl_teams.get(teamA_proper)
    divB = nfl_teams.get(teamB_proper)

    return divA is not None and divA == divB

async def select_games_of_the_week():
    global _current_gotw_pairs

    config = load_gotw_config()

    if not config.get("enabled", True):
        print("[GOTW] Disabled in config.")
        return

    if _current_week is None:
        print("[GOTW] No current week loaded yet.")
        return

    if _current_week < config.get("start_week", 5):
        print("[GOTW] Week below start threshold.")
        return

    if _current_week in PLAYOFF_WEEKS:
        print("[GOTW] Skipping playoffs.")
        return

    if not _current_pairs:
        print("[GOTW] No matchups loaded yet.")
        return

    state = load_gotw_state()

    if state.get("last_week_posted") == _current_week:
        print("[GOTW] Already posted for this week.")

        saved_pairs = state.get("pairs", [])
        _current_gotw_pairs.clear()
        for p in saved_pairs:
            _current_gotw_pairs.add(tuple(sorted(p)))

        print(f"[GOTW] Restored {len(_current_gotw_pairs)} GOTW pairs from state.")
        return

    # ---- fetch standings ----
    try:
        resp = requests.get(f"{API_BASE_URL}/teams", timeout=5)
        resp.raise_for_status()
        teams_data = resp.json()
    except Exception as e:
        print(f"[GOTW] Failed to fetch standings: {e}")
        return

    team_records = {}
    for team in teams_data:
        wins = team.get("wins", 0)
        losses = team.get("losses", 0)
        ties = team.get("ties", 0)
        games = wins + losses + ties
        pct = wins / games if games > 0 else 0
        team_records[(team.get("name") or "").upper()] = (wins, losses, pct)

    # ---- resolve team->member ----
    guild = bot.get_guild(GUILD_ID)
    if not guild:
        print("[GOTW] Guild not found.")
        return

    team_to_member = {}
    for m in guild.members:
        if getattr(m, "bot", False):
            continue
        t = extract_team_from_nick(m.display_name or "")
        if t:
            team_to_member[t] = m

    ap_list = load_ap_users()

    scored_games = []

    for teamA, teamB in _current_pairs:

        teamA = canonical_team(teamA)
        teamB = canonical_team(teamB)

        mA = team_to_member.get(teamA)
        mB = team_to_member.get(teamB)

        print(f"[CHECK] {teamA} vs {teamB}")  # DEBUG
        print(f"  mA: {bool(mA)}, mB: {bool(mB)}")  # DEBUG

        print(f"  AP: {is_on_ap(mA.id, ap_list) if mA else 'N/A'}")  # DEBUG

        # Must be user-user
        if not mA or not mB:
            continue

        # Skip AP users
        if is_on_ap(mA.id, ap_list) or is_on_ap(mB.id, ap_list):
            continue

        recA = team_records.get(teamA)
        recB = team_records.get(teamB)

        print(f"  recA: {recA}, recB: {recB}")  # DEBUG

        if not recA or not recB:
            continue

        pctA = recA[2]
        pctB = recB[2]

        print(f"  pctA: {pctA}, pctB: {pctB}")  # DEBUG
        # 🔥 HARD RULE: both teams must be .450+
        if pctA < 0.45 or pctB < 0.45:
            continue

        # 🔥 Remove big mismatches
        diff = abs(pctA - pctB)
        print(f"  diff: {diff}")  # DEBUG
        if diff >= 0.50:
            continue

        combined_strength = pctA + pctB
        closeness = (1 - diff) ** 2  # non-linear reward for close records

        both_strong = 1 if (pctA >= 0.6 and pctB >= 0.6) else 0
        same_division = 1 if same_division_check(teamA, teamB) else 0

        score = (
            (combined_strength * 50) +
            (closeness * 20) +
            (20) +                 # both winning guaranteed at this point
            (both_strong * 15) +
            (same_division * 10)
        )

        scored_games.append((score, teamA, teamB))

    scored_games.sort(key=lambda x: x[0], reverse=True)

    max_games = int(config.get("max_games", 5))
    selected = scored_games[:max_games]

    if not selected:
        print("[GOTW] No eligible games found.")
        return

    _current_gotw_pairs = set(tuple(sorted((a, b))) for _, a, b in selected)

    await post_gotw_message()
    await post_gotw_featured_game_prompts()

    save_gotw_state({
        "last_week_posted": _current_week,
        "pairs": [list(p) for p in _current_gotw_pairs]
    })


async def post_gotw_featured_game_prompts():
    """Post the GOTW streaming nudge once in each selected matchup channel."""
    guild = bot.get_guild(GUILD_ID)
    if not guild:
        logger.warning("[GOTW] Guild not found while posting Featured Game prompts.")
        return

    category = guild.get_channel(CATEGORY_ID)
    if not category or not isinstance(category, nextcord.CategoryChannel):
        logger.warning("[GOTW] Matchup category not found while posting Featured Game prompts.")
        return

    prompt = (
        "🔥 **FEATURED GAME**\n"
        "People want to see this one. 👀\n"
        "🎥 Stream it and your matchup gets an **AI poster** in **#game-streams**."
    )

    for teamA, teamB in sorted(_current_gotw_pairs):
        # GOTW pairs are stored sorted; restore the schedule's channel order when possible.
        left, right = order_by_advance(teamA, teamB)
        wanted_names = {
            f"{left.lower()}-{right.lower()}",
            f"{right.lower()}-{left.lower()}",
        }

        channel = next((ch for ch in category.text_channels if ch.name.lower() in wanted_names), None)
        if not channel:
            logger.warning("[GOTW] Matchup channel not found for %s vs %s", teamA, teamB)
            continue

        # History check makes manual !test_gotw runs / retries safe from duplicate prompts.
        already_posted = False
        try:
            async for msg in channel.history(limit=50):
                if (
                    msg.author.id == guild.me.id
                    and "🔥 **FEATURED GAME**" in (msg.content or "")
                    and "AI poster" in (msg.content or "")
                ):
                    already_posted = True
                    break
        except Exception as e:
            logger.warning("[GOTW] Could not check Featured Game history in #%s: %s", channel.name, e)

        if already_posted:
            logger.info("[GOTW] Featured Game prompt already exists in #%s", channel.name)
            continue

        try:
            await channel.send(prompt, allowed_mentions=AllowedMentions.none())
            logger.info("[GOTW] Featured Game prompt posted in #%s", channel.name)
            await asyncio.sleep(1.1)
        except Exception as e:
            logger.warning("[GOTW] Failed to post Featured Game prompt in #%s: %s", channel.name, e)


async def post_gotw_message():
    channel = bot.get_channel(GAME_STREAMS_CHANNEL_ID)
    if not channel:
        print("[GOTW] game-streams channel not found.")
        return

    lines = [
        "🏆━━━━━━━━━━━━━━━━━━━━━━",
        f"WURD • WEEK {_current_week}",
        "GAMES OF THE WEEK",
        "━━━━━━━━━━━━━━━━━━━━━━🏆",
        ""
    ]

    for teamA, teamB in sorted(_current_gotw_pairs):
        lines.append(f"🔥 {teamA} vs {teamB}")

    lines.append("")
    lines.append("🎥 These games will receive AI flyers if broadcasted.")

    msg = await channel.send("\n".join(lines))

    # 🔥 PIN MESSAGE
    try:
        await msg.pin()
        print("[GOTW] Message pinned successfully.")
    except Exception as e:
        print(f"[GOTW] Failed to pin message: {e}")

async def schedule_games_of_the_week():
    config = load_gotw_config()
    delay = config.get("delay_seconds", 480)
    await asyncio.sleep(delay)
    await select_games_of_the_week()

async def rebuild_channel_activity():
    guild = bot.get_guild(GUILD_ID)
    if not guild:
        return

    category = guild.get_channel(CATEGORY_ID)
    if not category or not isinstance(category, nextcord.CategoryChannel):
        return

    for ch in category.text_channels:
        # 🔥 Always rebuild tracker from explicit member overwrites
        member_ids = []

        for target, overwrite in ch.overwrites.items():
            if (
                isinstance(target, nextcord.Member)
                and overwrite.read_messages is True
                and not target.bot
            ):
                member_ids.append(target.id)

        tracker = {
            "created_at": datetime.now(pytz.utc),
            "member_ids": member_ids,
            "responses": set()
        }

        channel_activity_tracker[ch.id] = tracker

        # 🔎 Rebuild response set from message history
        try:
            async for msg in ch.history(limit=100):
                if msg.author.id in tracker["member_ids"]:
                    tracker["responses"].add(msg.author.id)
        except Exception as e:
            logger.warning(f"History scan failed for {ch.name}: {e}")

async def pre_advance_reminder_loop():
    await asyncio.sleep(15)

    while True:
        try:
            st = _load_week_state()

            week = int(st.get("week", 0))
            matchups = st.get("matchups", [])
            pre_sent = st.get("pre_reminder_sent", False)
            advance_time_str = st.get("advance_time")

            # Only run for regular season
            if not week or week < 1 or week > 18:
                await asyncio.sleep(60)
                continue

            if not advance_time_str:
                await asyncio.sleep(60)
                continue

            tz = pytz.timezone("US/Arizona")
            now = datetime.now(tz)

            # 🔥 Convert stored advance time
            advance_time = datetime.fromisoformat(advance_time_str).astimezone(tz)

            # 🔥 HARD RULE: 23 hours AFTER advance
            reminder_time = advance_time + timedelta(hours=23)

            # logger.info(
            #     "[24H DEBUG] week=%s | pre_sent=%s | advance_time_az=%s | reminder_time_az=%s | now_az=%s",
            #     week,
            #     pre_sent,
            #     advance_time.strftime("%Y-%m-%d %I:%M:%S %p %Z"),
            #     reminder_time.strftime("%Y-%m-%d %I:%M:%S %p %Z"),
            #     now.strftime("%Y-%m-%d %I:%M:%S %p %Z"),
            # )

            # Only fire once
            if now >= reminder_time and not pre_sent:

                guild = bot.get_guild(GUILD_ID)
                category = guild.get_channel(CATEGORY_ID)

                for ch in category.text_channels:
                    tracker = channel_activity_tracker.get(ch.id)
                    if not tracker:
                        continue

                    member_ids = tracker.get("member_ids", [])
                    if not member_ids:
                        continue

                    ap_list = load_ap_users()

                    # 🔥 Check AP status
                    ap_users_in_channel = [
                        mid for mid in member_ids
                        if is_on_ap(mid, ap_list)
                    ]

                    # 🚫 Skip if ANY user is on AP
                    if ap_users_in_channel:
                        logger.info(f"[24H REMINDER SKIP] {ch.name} has AP user(s), skipping.")
                        continue

                    # WURD Game Scheduler integration: button confirmations are
                    # commitments, even when a player has not typed in chat.
                    # Match by channel ID and week to avoid using stale records.
                    schedule_rec = game_scheduler._load().get(str(ch.id))
                    if schedule_rec:
                        record_week = schedule_rec.get("week")
                        record_users = {int(uid) for uid in schedule_rec.get("users", [])}
                        if str(record_week) != str(week) or record_users != set(member_ids):
                            schedule_rec = None

                    if schedule_rec:
                        # Completed game: never send an availability warning.
                        if game_scheduler.exported_game_completed(schedule_rec):
                            logger.info("[24H REMINDER SKIP] %s game already completed.", ch.name)
                            continue

                        official = (bool(schedule_rec.get("kickoff_utc"))
                                    and len(set(schedule_rec.get("confirmed", []))) == 2)
                        if official:
                            logger.info("[24H REMINDER SKIP] %s has an official kickoff.", ch.name)
                            continue

                        # A pending time proposal does not constitute agreement.
                        # Remind only the player(s) who have not confirmed it.
                        if schedule_rec.get("kickoff_utc"):
                            approvals = set(schedule_rec.get("confirmed", []))
                            non_responders = [uid for uid in member_ids if uid not in approvals]
                        else:
                            non_responders = [uid for uid in member_ids if uid not in tracker["responses"]]
                    else:
                        # Preserve the original behavior for legacy channels.
                        non_responders = [uid for uid in member_ids if uid not in tracker["responses"]]

                    if not non_responders:
                        continue

                    mentions = " ".join(
                        guild.get_member(mid).mention
                        for mid in non_responders
                        if guild.get_member(mid)
                    )

                    awaiting_proposal = bool(schedule_rec and schedule_rec.get("kickoff_utc"))
                    if awaiting_proposal:
                        reminder_message = (
                            "🔔 **24-Hour Game Time Confirmation Reminder**\n"
                            f"{mentions}\n"
                            "A kickoff has been proposed, but you haven't confirmed it. "
                            "Please review the time and click **Confirm Time** if you agree, "
                            "or propose another time. The existing WURD scheduling rules still apply."
                        )
                    else:
                        reminder_message = (
                            "🔔 **24-Hour Scheduling Reminder**\n"
                            f"{mentions}\n\n"
                            "Advance is approaching tomorrow.\n\n"
                            "🏈 **Both players must make a genuine effort to schedule their game.**\n\n"
                            "⏰ **30-MINUTE RESPONSE DEADLINE**\n"
                            "If one player has not communicated, they have 30 minutes "
                            "from this reminder to respond and make a scheduling effort.\n\n"
                            "If they fail to do so, the player who has actively attempted "
                            "to schedule may notify a Commissioner to request CPU/AP or FS, "
                            "subject to league rules and Commissioner approval.\n"
                            "⚠️ Simply saying hello or acknowledging this reminder "
                            "does not count as a genuine scheduling effort.\n"
                            "If neither player has made a genuine scheduling effort, "
                            "neither is entitled to an FS just for remaining silent. "
                            "Both may still arrange and play before advance.\n"
                            "❌ Force Wins (FW) are not permitted.\n\n"
                        )
                    await ch.send(reminder_message, allowed_mentions=AllowedMentions(users=True))

                    await asyncio.sleep(1.2)

                # 🔒 Mark as sent (prevents spam)
                _save_week_state(
                    week,
                    matchups,
                    pre_sent=True,
                    advance_time=advance_time_str
                )

            await asyncio.sleep(60)

        except Exception as e:
            logger.warning(f"pre_advance_reminder_loop error: {e}")
            await asyncio.sleep(120)


def _load_commissioner_advance_state() -> dict:
    try:
        with open(COMMISSIONER_ADVANCE_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.warning(f"Could not load commissioner advance state: {e}")
        return {}


def _save_commissioner_advance_state(state: dict) -> None:
    try:
        os.makedirs(os.path.dirname(COMMISSIONER_ADVANCE_STATE_FILE), exist_ok=True)
        tmp = COMMISSIONER_ADVANCE_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
        os.replace(tmp, COMMISSIONER_ADVANCE_STATE_FILE)
    except Exception as e:
        logger.error(f"Could not save commissioner advance state: {e}")


def _load_scheduled_advance_info() -> dict | None:
    try:
        with open(ADVANCE_INFO_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not data.get("advance_time_iso"):
            return None
        if int(data.get("current_week", data.get("week", 0))) in PLAYOFF_WEEKS:
            return None
        return data
    except FileNotFoundError:
        return None
    except Exception as e:
        logger.warning(f"Could not load scheduled advance info: {e}")
        return None


def _parse_scheduled_advance(value: str) -> datetime:
    tz = pytz.timezone("US/Arizona")
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = tz.localize(dt)
    return dt.astimezone(tz)


def _next_advance_week(current_week):
    """Return the league stage commissioners should advance TO."""
    try:
        current_week = int(current_week)
    except (TypeError, ValueError):
        return None

    # Madden preseason order used by this bot:
    # PRE 1=-3, PRE 2=-2, PRE 3=-1, PRE 4/cut week=-4, then Week 1.
    preseason_next = {
        -3: -2,
        -2: -1,
        -1: -4,
        -4: 1,
    }
    if current_week in preseason_next:
        return preseason_next[current_week]

    if 1 <= current_week <= 17:
        return current_week + 1
    if current_week == 18:
        return 19  # Wild Card
    if current_week == 19:
        return 20  # Divisional
    if current_week == 20:
        return 21  # Conference Championships
    if current_week == 21:
        return 23  # WURD Bowl
    if current_week == 23:
        return "OFFSEASON"

    return None


def _advance_week_label(week) -> str:
    if isinstance(week, str) and week.upper() == "OFFSEASON":
        return "Offseason"

    try:
        week = int(week)
    except (TypeError, ValueError):
        return "Next league stage"

    if week == -4:
        return "Preseason Week 4 (Cut Week)"
    if week in (-3, -2, -1):
        return f"Preseason Week {week + 4}"
    if week == 19:
        return "Wild Card"
    if week == 20:
        return "Divisional Round"
    if week == 21:
        return "Conference Championships"
    if week == 23:
        return "WURD Bowl"
    return f"Week {week}"


def _format_advance_date(advance_dt: datetime) -> str:
    clock = advance_dt.strftime("%I:%M %p").lstrip("0")
    return f"{advance_dt.strftime('%A, %B %d, %Y')} at {clock} AZ"


def _commissioner_role(guild: nextcord.Guild):
    return nextcord.utils.get(guild.roles, name=COMMISSIONER_ROLE_NAME)


def _is_commissioner(member: nextcord.Member | None) -> bool:
    if member is None or getattr(member, "bot", False):
        return False

    try:
        if int(member.id) in AUTHORIZED_USERS:
            return True
    except Exception:
        pass

    return any(role.name == COMMISSIONER_ROLE_NAME for role in member.roles)


def _build_commissioner_advance_message(
    guild: nextcord.Guild,
    advance_to_week,
    advance_dt: datetime,
    claimed_by: int | None = None
) -> str:
    role = _commissioner_role(guild)
    commissioner_text = role.mention if role else "Commissioners"

    lines = [
        "🚨 **WURD ADVANCE IS DUE**",
        f"**Advance league to:** {_advance_week_label(advance_to_week)}",
        f"**Scheduled:** {_format_advance_date(advance_dt)}",
        "",
    ]

    if claimed_by:
        lines.append(f"👍 **Claimed by:** <@{claimed_by}>")
        lines.append("Other commissioners now know this advance is covered.")
    else:
        lines.append(f"{commissioner_text} — react with 👍 to claim this advance.")
        lines.append("The first commissioner who reacts will be shown here.")

    return "\n".join(lines)


def _new_commissioner_advance_state(info: dict, advance_dt: datetime) -> dict:
    current_week = info.get("current_week", info.get("week"))
    advance_to_week = info.get("advance_to_week", _next_advance_week(current_week))
    advance_iso = advance_dt.isoformat()
    return {
        "advance_key": f"{current_week}|{advance_to_week}|{advance_iso}",
        "week": current_week,
        "current_week": current_week,
        "advance_to_week": advance_to_week,
        "advance_time_iso": advance_iso,
        "channel_id": COMMISSIONER_ADVANCE_CHANNEL_ID,
        "reminder_message_id": None,
        "claimed_by": None,
        "claimed_at": None,
        "followup_sent": False,
    }


async def _fetch_commissioner_reminder_message(state: dict):
    channel_id = int(state.get("channel_id") or 0)
    message_id = int(state.get("reminder_message_id") or 0)
    if not channel_id or not message_id:
        return None

    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except Exception:
            return None

    try:
        return await channel.fetch_message(message_id)
    except Exception:
        return None


async def commissioner_advance_reminder_loop():
    await bot.wait_until_ready()
    await asyncio.sleep(10)

    while not bot.is_closed():
        try:
            if not COMMISSIONER_ADVANCE_CHANNEL_ID:
                await asyncio.sleep(120)
                continue

            info = _load_scheduled_advance_info()
            if not info:
                await asyncio.sleep(COMMISSIONER_ADVANCE_POLL_SECONDS)
                continue

            advance_dt = _parse_scheduled_advance(info["advance_time_iso"])
            now = datetime.now(pytz.timezone("US/Arizona"))
            current_week = info.get("current_week", info.get("week"))
            advance_to_week = info.get("advance_to_week", _next_advance_week(current_week))
            expected_key = f"{current_week}|{advance_to_week}|{advance_dt.isoformat()}"

            state = _load_commissioner_advance_state()
            if state.get("advance_key") != expected_key:
                state = _new_commissioner_advance_state(info, advance_dt)
                _save_commissioner_advance_state(state)

            if now < advance_dt:
                await asyncio.sleep(COMMISSIONER_ADVANCE_POLL_SECONDS)
                continue

            guild = bot.get_guild(GUILD_ID)
            if not guild:
                await asyncio.sleep(COMMISSIONER_ADVANCE_POLL_SECONDS)
                continue

            channel = bot.get_channel(COMMISSIONER_ADVANCE_CHANNEL_ID)
            if channel is None:
                try:
                    channel = await bot.fetch_channel(COMMISSIONER_ADVANCE_CHANNEL_ID)
                except Exception as e:
                    logger.warning(f"Commissioner advance channel not found: {e}")
                    await asyncio.sleep(120)
                    continue

            # Post the due-time reminder once.
            if not state.get("reminder_message_id"):
                content = _build_commissioner_advance_message(
                    guild,
                    advance_to_week,
                    advance_dt
                )
                reminder = await channel.send(
                    content,
                    allowed_mentions=AllowedMentions(roles=True, users=False, everyone=False)
                )
                await reminder.add_reaction("👍")

                state["channel_id"] = channel.id
                state["reminder_message_id"] = reminder.id
                _save_commissioner_advance_state(state)
                logger.info(
                    "Commissioner advance reminder posted for %s",
                    _format_advance_date(advance_dt)
                )

            # If nobody claims it, post one follow-up 30 minutes later.
            followup_time = advance_dt + timedelta(
                minutes=COMMISSIONER_ADVANCE_FOLLOWUP_MINUTES
            )
            if (
                now >= followup_time
                and not state.get("claimed_by")
                and not state.get("followup_sent")
            ):
                reminder = await _fetch_commissioner_reminder_message(state)
                jump_url = reminder.jump_url if reminder else None
                role = _commissioner_role(guild)
                commissioner_text = role.mention if role else "Commissioners"

                followup_lines = [
                    "⏰ **Advance is still unclaimed**",
                    f"**Advance league to:** {_advance_week_label(state.get('advance_to_week', _next_advance_week(state.get('week'))))}",
                    f"**Scheduled:** {_format_advance_date(advance_dt)}",
                    f"{commissioner_text} — please react with 👍 on the original reminder.",
                ]
                if jump_url:
                    followup_lines.append(f"[Go to the original reminder]({jump_url})")

                await channel.send(
                    "\n".join(followup_lines),
                    allowed_mentions=AllowedMentions(roles=True, users=False, everyone=False)
                )
                state["followup_sent"] = True
                _save_commissioner_advance_state(state)
                logger.info("Unclaimed commissioner advance follow-up posted.")

            await asyncio.sleep(COMMISSIONER_ADVANCE_POLL_SECONDS)

        except Exception as e:
            logger.warning(f"commissioner_advance_reminder_loop error: {e}")
            await asyncio.sleep(120)


def _timed_advance_target(now_az: datetime, *, days: int) -> datetime:
    """Keep the existing league cadence, using the configured Arizona clock time."""
    return (now_az + timedelta(days=days)).replace(
        hour=ADVANCE_HOUR_AZ, minute=0, second=0, microsecond=0
    )


def _playoff_deadline(week, state=None) -> datetime | None:
    """Exact completion deadline from the persisted round-start timestamp.

    Do not infer a new start from a restart, or convert this into a scheduled
    advance. Commissioners still decide forfeits and when to advance.
    """
    if week not in PLAYOFF_WEEKS:
        return None
    state = _load_week_state() if state is None else state
    try:
        if int(state.get("week", 0)) != week or not state.get("advance_time"):
            return None
        start = _parse_scheduled_advance(state["advance_time"])
        return start + timedelta(hours=PLAYOFF_DEADLINE_HOURS)
    except (ValueError, TypeError, OverflowError, AttributeError):
        return None


def _playoff_deadline_notice(week) -> str:
    deadline = _playoff_deadline(week)
    when = _format_advance_date(deadline) if deadline else "Ask a Commissioner to confirm the round start time"
    return (
        f"⏰ **Playoff game deadline:** {when}\n"
        "Games must be completed within 72 hours. Unplayed games are subject to a Commissioner-determined forfeit. No Force Wins."
    )


def write_advance_file(advance_dt, week):
    try:
        advance_to_week = _next_advance_week(week)
        deadline = None
        if week in PLAYOFF_WEEKS:
            deadline = _playoff_deadline(week)
            advance_dt = None  # Keep manual playoff advances; this is only a game deadline.
            display = f"Playoff deadline: {_format_advance_date(deadline)}" if deadline else "TBD — Playoffs (72-hour game deadline)"
        else:
            display = advance_dt.strftime("%A, %b %d @ ~%I:%M %p AZ") if advance_dt else "Not scheduled"
        data = {
            "week": week,  # kept for compatibility with existing readers
            "current_week": week,
            "advance_to_week": advance_to_week,
            "advance_time_iso": advance_dt.isoformat() if advance_dt else None,
            "advance_display": display,
            "status_text": display if week in PLAYOFF_WEEKS else f"Next Advance: {display}",
            "updated_at": datetime.now(pytz.timezone("US/Arizona")).isoformat()
        }
        if week in PLAYOFF_WEEKS:
            data["playoff_deadline_iso"] = deadline.isoformat() if deadline else None

        tmp_file = ADVANCE_INFO_FILE + ".tmp"

        with open(tmp_file, "w") as f:
            json.dump(data, f, indent=2)

        os.replace(tmp_file, ADVANCE_INFO_FILE)

        logger.info(f"Advance file updated: {ADVANCE_INFO_FILE}")

    except Exception as e:
        logger.error(f"Failed to write advance file: {e}")

def load_team_id_mapping():
    global TEAM_NAME_TO_ID
    try:
        resp = requests.get("http://127.0.0.1:5000/api/teams", timeout=5)
        resp.raise_for_status()

        teams = resp.json()
        mapping = {}

        for team in teams:
            name = team.get("name") or team.get("displayName")
            team_id = team.get("teamId") or team.get("id")

            if name and team_id is not None:
                full = name.upper()
                short = name.upper().split()[-1]

                mapping[full] = str(team_id)
                mapping[short] = str(team_id)

        # Never accept a partial/empty league lookup as a valid fresh mapping.
        if len(teams) != 32 or len({str(t.get("teamId")) for t in teams}) != 32:
            raise ValueError(f"Expected 32 unique teams from /api/teams; got {len(teams)}")
        TEAM_NAME_TO_ID = mapping
        logger.info("Loaded %d fresh team ID mappings", len(TEAM_NAME_TO_ID))
        return True

    except Exception as e:
        logger.error("Failed to refresh team ID mapping: %s", e)
        TEAM_NAME_TO_ID = {}  # fail closed: never publish with old IDs
        return False

#--------------chatgpt flyers--------------

FLYER_API_BASE = "http://127.0.0.1:5000/api/flyer/game"
API_BASE_URL = os.getenv("API_BASE_URL", "http://127.0.0.1:5000/api")

def fetch_flyer_data(home_id: str, away_id: str, week: int | None = None):
    url = FLYER_API_BASE
    params = {"home": home_id, "away": away_id}
    if week is not None:
        params["week"] = f"week_{int(week)}"

    try:
        logger.info("[FLYER FETCH] Requesting %s params=%s", url, params)

        r = requests.get(url, params=params, timeout=5)
        logger.info("[FLYER FETCH] Status code: %s", r.status_code)

        if r.status_code != 200:
            logger.error("[FLYER FETCH] Non-200 response: %s | Body: %s",
                         r.status_code, r.text)
            return None

        data = r.json()
        logger.info("[FLYER FETCH] Raw data: %s", data)

        # 🔎 Validate structure
        if not isinstance(data, dict):
            logger.error("[FLYER FETCH] Payload is not a dict. Type=%s", type(data))
            return None

        if "home" not in data or "away" not in data:
            logger.error("[FLYER FETCH] Missing required keys. Keys present: %s",
                         list(data.keys()))
            return None

        if not data.get("home") or not data.get("away"):
            logger.error("[FLYER FETCH] Home or Away data is empty.")
            return None

        # A valid HTTP response can still contain fallback names / missing values.
        for side, expected_id in (("home", home_id), ("away", away_id)):
            team = data.get(side)
            if not isinstance(team, dict):
                logger.error("[FLYER FETCH] %s is not a team object", side)
                return None
            if str(team.get("teamId")) != str(expected_id):
                # Home/away reversal is legitimate, so check both IDs below instead.
                pass
            name = str(team.get("name") or "").strip()
            if not name or name.startswith("Team ") or team.get("ovr") is None or not team.get("record"):
                logger.error("[FLYER FETCH] Incomplete %s team info: %s", side, team)
                return None
        returned_ids = {str(data[s].get("teamId")) for s in ("home", "away")}
        if returned_ids != {str(home_id), str(away_id)}:
            logger.error("[FLYER FETCH] Mismatched returned teams: %s", returned_ids)
            return None

        logger.info("[FLYER FETCH] Flyer data validated successfully.")
        return data

    except requests.exceptions.Timeout:
        logger.error("[FLYER FETCH] Request timed out.")
        return None

    except requests.exceptions.ConnectionError:
        logger.error("[FLYER FETCH] Connection error — Flask server unreachable.")
        return None

    except Exception:
        logger.exception("[FLYER FETCH] Unexpected API error")
        return None


# Add handlers to the logger
logger.addHandler(console_handler)
logger.addHandler(file_handler)

# Initialize time zone variables
utc = pytz.utc
phoenix_time = datetime.now(pytz.timezone('US/Arizona'))
logger.info(f"AZ time now is: {phoenix_time.strftime('%I:%M %p')}")

# Print current system time
my_time = datetime.now()
logger.info(f"My time now is: {time.strftime('%I:%M %p  %Z')}")


# Load team data from NFL_Teams.csv into a list of lists
try:
    with open('NFL_Teams.csv', newline='') as f:
        reader = csv.reader(f)
        teams = list(reader)
    logger.info("Successfully loaded NFL_Teams.csv")
except FileNotFoundError:
    logger.error("NFL_Teams.csv file not found. Please ensure it exists in the script directory.")
    teams = []

# Configure bot permissions and initialize bot with command prefix "!"
intents = nextcord.Intents.default()
intents.members = True
intents.dm_messages = True  # Enable direct message handling
intents.message_content = True   # Enable content reading for messages
bot = commands.Bot(
    command_prefix="!",
    intents=intents,
    help_command=None,
    case_insensitive=True
)


# ===============================
# TECHNICAL COMMAND AUTHORIZATION
# ===============================
def _is_bot_maintainer(user_id: int) -> bool:
    return WURD_BOT_MAINTAINER_ID is not None and user_id == WURD_BOT_MAINTAINER_ID


def _maintainer_only(*, server_only: bool = False, dm_only: bool = False):
    """Fail closed; never grant maintenance because of an Admin role or allowlist."""
    async def predicate(ctx):
        if not _is_bot_maintainer(ctx.author.id):
            return False
        guild = ctx.guild
        if guild is not None and guild.id != GUILD_ID:
            return False
        if server_only and guild is None:
            return False
        if dm_only and guild is not None:
            return False
        return True
    return commands.check(predicate)


# ===============================
# PUBLIC HELP AND PRIVATE ADMIN MENU
# ===============================
_PUBLIC_HELP_TEXT = """🏈 **WURD Bot Commands**

📘 **League Information**
`!rules` — View the league rulebook.
`!rules 1` or `!rules trades` — Look up a rule by number or topic.
`!available_teams` — Show available teams.

📅 **Scheduling & Time**
`!advance` — Show the current league stage and next scheduled advance.
`!playtime <availability>` — Save your availability and update your matchup forum(s).
Example: `!playtime Weeknights after 7 PM, weekends open`
`!time` — Show PT, AZ, MT, CT and ET.

📊 **Scouting & Statistics**
`!team Bills` — Team scouting report (record, OVR, rankings, owner, opponent and top players).
`!powerrankings` — Show the current WURD Top 10.
`!leaders` — Show passing, rushing, receiving, sack and interception leaders.

🎮 **Streams & Extras**
`!stream [team]` — Show your saved stream or another team's, e.g. `!stream Chiefs`.
`!coinflip` — Flip the WURD coin (Heads = YES, Tails = NO).
`!help` — Show this command list."""


async def _wurd_member(user_id: int):
    """Resolve a sender against WURD, even when the command is used in DM."""
    guild = bot.get_guild(GUILD_ID)
    if guild is None:
        return None
    member = guild.get_member(user_id)
    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except Exception:
            return None
    return member


async def _admin_help_sections(user_id: int) -> list[str]:
    """Only list commands the sender's existing permissions allow."""
    member = await _wurd_member(user_id)
    roles = {role.name for role in getattr(member, "roles", [])}
    is_admin = ADMIN_ROLE_NAME in roles
    is_commissioner = COMMISSIONER_ROLE_NAME in roles
    is_authorized = user_id in AUTHORIZED_USERS
    is_maintainer = _is_bot_maintainer(user_id)

    if not (is_admin or is_commissioner or is_authorized or is_maintainer):
        return []

    sections = [
        "🔒 **WURD Admin Commands** *(Admin role; some commands allow other authorized staff; technical commands are maintainer only)*\n"
        "This menu is private. Only commands available to your access level are listed below.\n"
        "DM me `!admin` to reopen this menu or `!help` for all your commands."
    ]

    if is_admin:
        sections.append(
            "📘 **League Rule Management — Admin role only (DM)**\n"
            + _rules_management_commands()
        )

    if is_admin or is_commissioner or is_authorized:
        sections.append(
            "👥 **League Member Management**\n"
            "`!welcome @member` — Welcome an owner in #lobby-talk and record their joining week.\n"
            "`!nocomm [team/user]` — View current-season no-communication history; "
            "e.g. `!nocomm Bills`.\n"
            + (
                "`!check_users` — Audit Discord team claims and duplicates (Admin role; report sent privately; DM or WURD server)."
                if is_admin else ""
            )
        )

    if is_admin or is_authorized:
        sections.append(
            "🏆 **League Advancement**\n"
            "`!seed_advance` — Guided playoff round and matchup setup. "
            "Confirm, then follow the DM advance instructions."
        )

    if is_admin:
        sections.append(
            "🏝️ **Auto-Pilot (AP) Management — Admin role**\n"
            "**AP admin page:** https://wurd-madden.com/admin/ap-users/ui\n"
            "1. Click **Generate My AP Login Code** below. Copy your private code, "
            "open the AP admin page, paste the code and click **Sign In & Load List**. "
            "Codes expire after 60 minutes; regenerate or revoke your own code here. "
            "The site owner's private token is not shared.\n"
            "2. Enter the owner's numeric Discord User ID, Display name, AP Start Date, "
            "Reason, Return / Until Date and optional Notes. To copy a User ID, "
            "enable Discord Developer Mode and use Copy User ID.\n"
            "3. Click **Add / Update List**. For an existing entry, use Edit or Delete.\n"
            "4. Once all changes are ready, click **Save All & Post to Discord**. "
            "Verify the new bulletin in #on-vacation-ap.\n"
            "`!ap` — Manually repost the latest AP bulletin in #on-vacation-ap "
            "(Admin role; run in the server). It does not create or change AP entries."
        )

    if is_admin or is_authorized:
        log_access = (
            "Use in DM or in the server." if is_authorized else
            "Use in the WURD server; results are sent to your DM."
        )
        sections.append(
            "🔍 **Message Logs**\n"
            f"{log_access}\n"
            "`!logs date=YYYY-MM-DD` — Search by date.\n"
            "`!logs bills-panthers` — Search a matchup forum.\n"
            "`!logs user=panthers` — Search a user/team.\n"
            "`!logs forum=\"bills panthers\" limit=100` — Quoted forum name and result limit.\n"
            "Optional: `date=`, `limit=`; add `here` to return results in the current channel."
        )

    if is_admin or is_commissioner or is_authorized:
        sections.append(
            "📢 **Commissioner Announcements (DM)**\n"
            "`!send <message>` — Relay a message to #lobby-talk without pinging anyone."
        )

    if is_maintainer:
        sections.append(
            "🔧 **WURD Technical Administration — Bot Maintainer Only**\n"
            "`!rebuild_users` — Rebuild the team ownership file (server only).\n"
            "`!debug_advance` — Inspect the current week/matchups (server only).\n"
            "`!seed_week <week>` — Manually reset week state (maintenance only; DM or server).\n"
            "`!s20 week 4` — Export a single regular-season week without advancing (DM only).\n"
            "`!bot_permissions` — Inspect bot server permissions (server only).\n"
            "`!bot_channel_permissions` — Inspect bot permissions in the current channel (server only).\n"
            "`!test_gotw` — Run a test of Game of the Week selection (DM or server).\n"
            "`!champion_sync` — Refresh archived champion names (DM only).\n"
            "`!champion_name <Discord ID> <name>` — Correct a champion name (DM only)."
        )

    return sections


async def _send_admin_help(target, sections: list[str], user_id=None):
    """Send intact categories without exceeding Discord's message limit."""
    launcher = (
        RuleManagerLauncher(user_id)
        if user_id is not None and await _rules_admin_user(user_id) else None
    )

    async def send_chunk(message):
        nonlocal launcher
        kwargs = {"allowed_mentions": AllowedMentions.none()}
        if launcher is not None:
            kwargs["view"] = launcher
            launcher = None
        await target.send(message, **kwargs)

    message = ""
    for section in sections:
        section = section.strip()
        # Put AP controls under their own instructions, rather than attaching
        # them to another admin category or public help message.
        if section.startswith("🏝️ **Auto-Pilot (AP) Management"):
            if message:
                await send_chunk(message)
                message = ""
            if user_id is not None and await _rules_admin_user(user_id):
                await target.send(section, view=APAccessView(user_id),
                                  allowed_mentions=AllowedMentions.none())
            continue
        if message and len(message) + len(section) + 2 > 2000:
            await send_chunk(message)
            message = ""
        message = f"{message}\n\n{section}" if message else section
    if message:
        await send_chunk(message)


@bot.command(name="help", aliases=['commands'])
async def help_command(ctx):
    await ctx.send(_PUBLIC_HELP_TEXT, allowed_mentions=AllowedMentions.none())
    # Public help never advertises private administrative commands.
    if ctx.guild is None:
        sections = await _admin_help_sections(ctx.author.id)
        if sections:
            await _send_admin_help(ctx, sections, ctx.author.id)


@bot.command(name="admin")
async def admin_command(ctx):
    sections = await _admin_help_sections(ctx.author.id)
    if not sections:
        if ctx.guild is None:
            await ctx.send("You do not have access to the WURD admin menu.",
                           allowed_mentions=AllowedMentions.none())
        return
    if ctx.guild is None:
        await _send_admin_help(ctx, sections, ctx.author.id)
    else:
        # Never expose the admin menu in a public channel.
        try:
            await _send_admin_help(ctx.author, sections, ctx.author.id)
        except Exception:
            await ctx.send("I couldn't send you a DM. Please enable DMs and message me privately.",
                           allowed_mentions=AllowedMentions.none())


# Link finder + nickname/team parsing (helpers)
LINK_RE = re.compile(
    r"(https?://(?:www\.)?twitch\.tv/[^\s<>]+"
    r"|https?://(?:www\.)?youtube\.com/[^\s<>]+"
    r"|https?://(?:www\.)?youtu\.be/[^\s<>]+)",
    re.IGNORECASE
)

TITLE_RE = re.compile(
    r"(?:W|Week)\s*(\d+).*?\b([A-Z0-9][A-Z0-9 ]+?)\b\s+vs\s+\b([A-Z0-9][A-Z0-9 ]+?)\b",
    re.IGNORECASE
)


ADVANCE_CHANNEL_ID = int(os.getenv("ADVANCE_CHANNEL_ID", "0") or 0)

WEEK_STATE_FILE = "data/week_state.json"
os.makedirs("data", exist_ok=True)

# Learned each advance:
_current_week: int | None = None
# team -> opponent
_current_matchups: dict[str, str] = {}
# list of (left_team, right_team) in the written order
_current_pairs: list[tuple[str, str]] = []

TEAM_NAME_RE = r"[A-Z0-9][A-Za-z0-9 ]+"  # simple, forgiving

# === PLAYTIME: storage & helpers =============================================
PLAYTIME_FILE = "data/playtime.json"
os.makedirs("data", exist_ok=True)

def _load_playtime_map() -> dict[str, str]:
    try:
        with open(PLAYTIME_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            # normalize keys to string
            return {str(k): str(v) for k, v in data.items()}
    except FileNotFoundError:
        return {}
    except Exception:
        return {}

def _save_playtime_map(d: dict[str, str]) -> None:
    tmp = PLAYTIME_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PLAYTIME_FILE)

MENTION_TOKENS_RE = re.compile(
    r"(?:<@!?\d+>|<@&\d+>|@everyone|@here)",  # user, role, mass mentions
    flags=re.IGNORECASE,
)

def sanitize_playtime_text(raw: str) -> str:
    """
    Remove Discord mention tokens and trim whitespace.
    Keeps everything else verbatim (times, days, emojis, punctuation).
    """
    if not raw:
        return ""
    txt = MENTION_TOKENS_RE.sub("", raw)
    # collapse accidental double spaces left by removals
    txt = re.sub(r"\s{2,}", " ", txt).strip()
    # guardrail: avoid empty string after stripping mentions
    return txt if txt else "(no details provided)"

def get_playtime(user_id: int | str) -> str | None:
    d = _load_playtime_map()
    return d.get(str(user_id))

def set_playtime(user_id: int | str, text: str) -> str:
    d = _load_playtime_map()
    d[str(user_id)] = text
    _save_playtime_map(d)
    return text

async def _find_availability_message(channel: nextcord.TextChannel) -> nextcord.Message | None:
    """
    Look back a bit for our board message so we can edit it in place.
    """
    try:
        async for m in channel.history(limit=50, oldest_first=False):
            if m.author.id == channel.guild.me.id and (m.content or "").startswith("📅 Availability"):
                return m
    except Exception:
        pass
    return None

def _availability_panel_lines(guild: nextcord.Guild, member_ids: list[int]) -> list[str]:
    """
    Build 2-3 clean lines showing each user and their latest availability text.
    """
    lines = ["📅 Availability Schedule — set with !playtime (auto-updating)"]
    for uid in member_ids:
        m = guild.get_member(uid)
        disp = (m.display_name if m else f"User {uid}")
        txt = get_playtime(uid) or "— not set —  Set by typing: !playtime <your availability message here>"
        lines.append(f"• **{disp}**: {txt}")
    return lines

async def _ensure_or_update_availability_board(channel: nextcord.TextChannel) -> None:
    """
    Create or update the '📅 Availability' message for this matchup channel.
    Uses channel_activity_tracker[channel.id]['member_ids'] to show both players.
    """
    try:
        tracker = channel_activity_tracker.get(channel.id)
        if not tracker or not tracker.get("member_ids"):
            return

        lines = _availability_panel_lines(channel.guild, tracker["member_ids"])
        content = "\n".join(lines)

        board = await _find_availability_message(channel)
        if board:
            await board.edit(content=content, allowed_mentions=AllowedMentions.none())
        else:
            await channel.send(content, allowed_mentions=AllowedMentions.none())

    except Exception as e:
        logger.warning(f"availability board update failed in #{getattr(channel, 'name', '?')}: {e}")

async def _update_user_matchup_boards(user: nextcord.Member | nextcord.User) -> int:
    """
    After a user runs !playtime, update every matchup channel they are part of.
    Returns number of channels updated.
    """
    guild = bot.get_guild(GUILD_ID)
    if not guild:
        return 0
    category = guild.get_channel(CATEGORY_ID)
    if not category or not isinstance(category, nextcord.CategoryChannel):
        return 0

    updated = 0
    for ch in category.text_channels:
        tracker = channel_activity_tracker.get(ch.id)
        if tracker and user.id in tracker.get("member_ids", []):
            await _ensure_or_update_availability_board(ch)
            updated += 1
    return updated
# === END PLAYTIME helpers ======================================================

def _canon_team_upper(s: str) -> str | None:
    t = extract_team_from_nick(s or "")
    return t if t else None

def _load_nfl_title_and_upper():
    with open('NFL_Teams.csv', 'r', encoding='utf-8') as f:
        titles = [ln.strip() for ln in f if ln.strip()]
    uppers = {t.upper(): t for t in titles}
    return titles, uppers

def _scan_guild_for_team_claims(guild):
    """Return (claims, conflicts, unknowns)
       claims: dict[TEAM_UPPER] -> list[member]
       conflicts: subset of claims where more than one member matches the same team
       unknowns: members whose name looks like a team but isn't in NFL_Teams.csv
    """
    titles, upper_map = _load_nfl_title_and_upper()
    claims = {}
    unknowns = []
    for m in guild.members:
        if getattr(m, "bot", False):
            continue
        team_up = _canon_team_upper(m.display_name or m.name)
        if not team_up:
            continue
        if team_up in upper_map:
            claims.setdefault(team_up, []).append(m)
        else:
            unknowns.append((m, team_up))
    conflicts = {t: members for t, members in claims.items() if len(members) > 1}
    return claims, conflicts, unknowns, upper_map

def _format_audit_report(guild, claims, conflicts, unknowns, upper_map):
    total_claimed = len(claims)
    unique_members = sum(len(v) for v in claims.values())
    taken_titles = sorted(upper_map[t] for t in claims.keys())
    lines = []
    lines.append(f"**WURD users → teams audit for {guild.name}**")
    lines.append(f"Claimed teams: {total_claimed} | Claiming members: {unique_members}")
    if conflicts:
        lines.append("")
        lines.append("__Conflicts (multiple members claiming same team)__")
        for t, members in sorted(conflicts.items(), key=lambda x: upper_map[x[0]]):
            who = ", ".join(f"{m.display_name} ({m.id})" for m in members)
            lines.append(f"- {upper_map[t]}: {who}")
    else:
        lines.append("")
        lines.append("No conflicts detected ✅")

    if unknowns:
        lines.append("")
        lines.append("__Unknown team-like prefixes (not in NFL_Teams.csv)__")
        for m, t in unknowns:
            lines.append(f"- {m.display_name} ({m.id}) → “{t}”")
    else:
        lines.append("")
        lines.append("No unknown/invalid team prefixes detected ✅")

    lines.append("")
    lines.append("__Teams currently considered taken__")
    for tt in taken_titles:
        lines.append(f"- {tt}")

    return "\n".join(lines)


# --- Preseason support ---
# Internally:
# PRE 1 -> -3
# PRE 2 -> -2
# PRE 3 -> -1
# PRE 4 -> -4  # cut week / no games
def _pre_to_week(n: int) -> int:
    if n == 4:
        return -4
    return -(4 - n)


def parse_week_token(text: str) -> int | None:
    if not text:
        return None

    t = text.upper()

    # ---- PLAYOFFS ----
    if re.search(r"\bWILD\s*CARD\b|\bWC\b", t):
        return 19

    if re.search(r"\bDIVISIONAL\b|\bDIVISION\b|\bDIV\b", t):
        return 20

    if re.search(r"\bCONFERENCE\b|\bCONF\b|\bCF\b", t):
        return 21

    if re.search(r"\bSUPER\s*BOWL\b|\bSUPERBOWL\b|\bSB\b", t):
        return 23

    # ---- REGULAR SEASON ----
    m = re.search(r"\bW(?:EEK)?\s*(\d{1,2})\b", t)
    if m:
        return int(m.group(1))

    # ---- PRESEASON ----
    m = re.search(r"\bPRE(?:SEASON)?\s*(\d)\b", t)
    if m:
        n = int(m.group(1))
        if 1 <= n <= 4:
            return _pre_to_week(n)

    return None


def _canon_team_for_lookup(s: str) -> str:
    return canonical_team(s.upper())

DIVISION_GAME_LABEL = " — **⚔️ Division Game**"
DIVISION_GAME_SUFFIX_RE = re.compile(
    r"\s+[—–-]\s*(?:\*\*)?(?:⚔️?\s*)?Division Game(?:\*\*)?\s*$",
    re.IGNORECASE,
)


def strip_division_game_label(line: str) -> str:
    return DIVISION_GAME_SUFFIX_RE.sub("", line).strip()


def _parse_advance_block(text: str):
    """
    Parses an advance post like:
      WEEK 17
      Eagles(U) vs Bills(U)
      ...
    Returns (week, pairs, mapping)
    """
    week = None
    pairs = []
    mapping = {}

    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    for ln in lines:
        ln = strip_division_game_label(ln)
        wk_token = parse_week_token(ln)
        if wk_token is not None:
            week = wk_token
            continue

        m = re.match(
            rf"^\s*({TEAM_NAME_RE})\s*\([^)]*\)\s*vs\s*({TEAM_NAME_RE})\s*\([^)]*\)\s*$",
            ln, flags=re.IGNORECASE
        )
        if not m:
            # try without (U)/(C)
            m = re.match(
                rf"^\s*({TEAM_NAME_RE})\s*vs\s*({TEAM_NAME_RE})\s*$",
                ln, flags=re.IGNORECASE
            )
        if m:
            left = _canon_team_for_lookup(m.group(1))
            right = _canon_team_for_lookup(m.group(2))
            pairs.append((left, right))
            mapping[left] = right
            mapping[right] = left

    return week, pairs, mapping


def _load_week_state():
    try:
        with open(WEEK_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

            if "pre_reminder_sent" not in data:
                data["pre_reminder_sent"] = False

            if "advance_time" not in data:
                data["advance_time"] = None

            return data
    except:
        return {
            "week": 0,
            "matchups": [],
            "pre_reminder_sent": False,
            "advance_time": None
        }

def _save_week_state(wk, pairs, pre_sent=None, advance_time="__KEEP__"):
    existing = _load_week_state()

    data = {
        "week": wk,
        "matchups": pairs,
        "pre_reminder_sent": (
            pre_sent if pre_sent is not None
            else existing.get("pre_reminder_sent", False)
        ),
        "advance_time": (
            existing.get("advance_time")
            if advance_time == "__KEEP__"
            else advance_time
        )
    }

    with open(WEEK_STATE_FILE, "w") as f:
        json.dump(data, f, indent=2)

# === NO-COMMUNICATION TRACKING ==============================================
def _load_no_comm_history() -> dict:
    try:
        with open(NO_COMM_HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                data.setdefault("season_started_at", None)
                data.setdefault("last_week_seen", None)
                data.setdefault("incidents", [])
                data.setdefault("finalized_weeks", [])
                return data
    except FileNotFoundError:
        pass
    except Exception as e:
        logger.warning(f"Could not load no-communication history: {e}")

    return {
        "season_started_at": None,
        "last_week_seen": None,
        "incidents": [],
        "finalized_weeks": [],
    }


def _save_no_comm_history(data: dict) -> None:
    try:
        os.makedirs(os.path.dirname(NO_COMM_HISTORY_FILE), exist_ok=True)
        tmp = NO_COMM_HISTORY_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, NO_COMM_HISTORY_FILE)
    except Exception as e:
        logger.error(f"Could not save no-communication history: {e}")


def _reset_no_comm_history(reason: str) -> None:
    now_az = datetime.now(pytz.timezone("US/Arizona")).isoformat()
    data = {
        "season_started_at": now_az,
        "last_week_seen": None,
        "incidents": [],
        "finalized_weeks": [],
        "reset_reason": reason,
    }
    _save_no_comm_history(data)
    logger.info("No-communication history reset: %s", reason)


def _maybe_reset_no_comm_for_new_season(new_week: int | None, previous_week: int | None = None) -> None:
    """Reset at PRE 1; Week 1 is a fallback if preseason was skipped."""
    try:
        new_week = int(new_week) if new_week is not None else None
    except (TypeError, ValueError):
        return

    data = _load_no_comm_history()

    # Primary reset point: Preseason Week 1 (-3).
    if new_week == -3:
        if data.get("last_week_seen") != -3 or data.get("incidents"):
            _reset_no_comm_history("Preseason Week 1 started")
        data = _load_no_comm_history()
        data["last_week_seen"] = -3
        _save_no_comm_history(data)
        return

    # Fallback: league jumps straight into Week 1 after an old season/cut week.
    if new_week == 1:
        old = previous_week
        if old is None:
            old = data.get("last_week_seen")
        try:
            old = int(old) if old is not None else None
        except (TypeError, ValueError):
            old = None

        if old in (-4, 19, 20, 21, 23) or (old is not None and old > 1):
            _reset_no_comm_history("Week 1 started (new-season fallback)")
            data = _load_no_comm_history()

    data["last_week_seen"] = new_week
    _save_no_comm_history(data)


def _team_for_member(member: nextcord.Member | None) -> str | None:
    if member is None:
        return None
    return extract_team_from_nick(member.display_name or member.name or "")


def _no_comm_week_label(week: int) -> str:
    return _advance_week_label(week)


async def _collect_no_comm_incidents(guild: nextcord.Guild, week: int) -> list[dict]:
    """Return users who never posted in their User-vs-User matchup channel."""
    if not guild or not week or week < 1:
        return []

    category = guild.get_channel(CATEGORY_ID)
    if not category or not isinstance(category, nextcord.CategoryChannel):
        return []

    ap_list = load_ap_users()
    found = []

    for ch in category.text_channels:
        tracker = channel_activity_tracker.get(ch.id)
        if not tracker:
            continue

        member_ids = [int(x) for x in tracker.get("member_ids", [])]
        # A valid User-vs-User matchup channel should have two player members.
        # CPU matchups have no matchup channel and therefore never reach this code.
        if len(member_ids) != 2:
            continue

        # If either player is on AP, this matchup is effectively CPU-play eligible.
        # Do not treat the AP player (or opponent) as a no-communication incident.
        if any(is_on_ap(mid, ap_list) for mid in member_ids):
            continue

        # Make this restart-safe: rebuild responses from channel history before finalizing.
        responses = set(tracker.get("responses", set()))
        try:
            async for hist_msg in ch.history(limit=200):
                if hist_msg.author.id in member_ids:
                    responses.add(hist_msg.author.id)
        except Exception as e:
            logger.warning("No-comm history scan failed in #%s: %s", ch.name, e)

        tracker["responses"] = responses

        members = {mid: guild.get_member(mid) for mid in member_ids}
        teams = {mid: _team_for_member(members[mid]) for mid in member_ids}

        # If team parsing failed, channel name still gives commissioners context,
        # but avoid inventing an opponent team.
        for mid in member_ids:
            if mid in responses:
                continue

            other_id = member_ids[0] if member_ids[1] == mid else member_ids[1]
            member = members.get(mid)
            other = members.get(other_id)
            found.append({
                "week": int(week),
                "user_id": int(mid),
                "display_name": member.display_name if member else f"User {mid}",
                "team": teams.get(mid) or "UNKNOWN",
                "opponent_team": teams.get(other_id) or "UNKNOWN",
                "opponent_user_id": int(other_id),
                "opponent_display_name": other.display_name if other else f"User {other_id}",
                "channel_id": int(ch.id),
                "channel_name": ch.name,
                "recorded_at": datetime.now(pytz.timezone("US/Arizona")).isoformat(),
            })

    return found


def _merge_no_comm_incidents(week: int, incidents: list[dict], finalize_week: bool = False) -> list[dict]:
    data = _load_no_comm_history()
    existing = data.get("incidents", [])

    # A final snapshot is authoritative for that week. This removes a preliminary
    # flag if the user communicated after the pre-advance warning but before the
    # old matchup channel was deleted.
    if finalize_week:
        existing = [
            x for x in existing
            if not isinstance(x, dict) or int(x.get("week", -999)) != int(week)
        ]

    keys = {
        (int(x.get("week", -999)), int(x.get("user_id", 0)), str(x.get("opponent_team", "")))
        for x in existing
        if isinstance(x, dict)
    }

    added = []
    for item in incidents:
        key = (int(item.get("week", -999)), int(item.get("user_id", 0)), str(item.get("opponent_team", "")))
        if key not in keys:
            existing.append(item)
            keys.add(key)
            added.append(item)

    data["incidents"] = existing
    data["last_week_seen"] = int(week)
    if finalize_week:
        finalized = {int(w) for w in data.get("finalized_weeks", []) if str(w).lstrip("-").isdigit()}
        finalized.add(int(week))
        data["finalized_weeks"] = sorted(finalized)
    _save_no_comm_history(data)
    return added


async def _record_no_communication_for_week(
    guild: nextcord.Guild,
    week: int,
    notify_channel=None,
    finalize_week: bool = False,
    force_notify: bool = False,
) -> list[dict]:
    """Scan current matchup channels, persist incidents, and optionally notify commissioners."""
    try:
        week = int(week)
    except (TypeError, ValueError):
        return []

    if week < 1:
        return []

    async with _no_comm_lock:
        incidents = await _collect_no_comm_incidents(guild, week)
        added = _merge_no_comm_incidents(week, incidents, finalize_week=finalize_week)

    if notify_channel and (incidents or force_notify):
        if incidents:
            lines = [
                f"⚠️ **NO-COMMUNICATION CHECK — {_no_comm_week_label(week)}**",
                "These users have **no player message** in their User-vs-User game channel:",
                "",
            ]
            for item in incidents:
                mention = f"<@{item['user_id']}>"
                lines.append(
                    f"• {mention} — **{item['team']}** vs **{item['opponent_team']}**"
                )
            lines.extend([
                "",
                "CPU matchups are not counted. AP matchups are skipped.",
                "Use `!nocomm` for the current-season history.",
            ])
            await notify_channel.send(
                "\n".join(lines),
                allowed_mentions=AllowedMentions(users=True, roles=False, everyone=False),
            )
        elif force_notify:
            await notify_channel.send(
                f"✅ **NO-COMMUNICATION CHECK — {_no_comm_week_label(week)}**\n"
                "Every tracked User-vs-User participant has communicated in the game channel."
            )

    return incidents


async def no_communication_pre_advance_loop():
    """Run once per week shortly before the scheduled advance."""
    await bot.wait_until_ready()
    await asyncio.sleep(20)

    while not bot.is_closed():
        try:
            info = _load_scheduled_advance_info()
            if not info:
                await asyncio.sleep(NO_COMM_POLL_SECONDS)
                continue

            current_week = info.get("current_week", info.get("week"))
            try:
                current_week = int(current_week)
            except (TypeError, ValueError):
                await asyncio.sleep(NO_COMM_POLL_SECONDS)
                continue

            if current_week < 1:
                await asyncio.sleep(NO_COMM_POLL_SECONDS)
                continue

            advance_dt = _parse_scheduled_advance(info["advance_time_iso"])
            now_az = datetime.now(pytz.timezone("US/Arizona"))
            check_time = advance_dt - timedelta(minutes=NO_COMM_PRE_ADVANCE_MINUTES)

            data = _load_no_comm_history()
            finalized = {int(w) for w in data.get("finalized_weeks", []) if str(w).lstrip("-").isdigit()}
            if now_az >= check_time and current_week not in finalized:
                guild = bot.get_guild(GUILD_ID)
                notify_channel = (
                    bot.get_channel(COMMISSIONER_ADVANCE_CHANNEL_ID)
                    if NO_COMM_COMMISH_WARNING_ENABLED
                    else None
                )
                if guild:
                    # Mark the week finalized so this watcher posts only once.
                    await _record_no_communication_for_week(
                        guild,
                        current_week,
                        notify_channel=notify_channel,
                        finalize_week=False,
                        force_notify=False,
                    )
                    # Mark only the warning/check as sent. The authoritative final
                    # history is reconciled when the old channels are deleted.
                    data = _load_no_comm_history()
                    finalized = {int(w) for w in data.get("finalized_weeks", []) if str(w).lstrip("-").isdigit()}
                    finalized.add(current_week)
                    data["finalized_weeks"] = sorted(finalized)
                    _save_no_comm_history(data)
                    logger.info("No-communication pre-advance check completed for week %s", current_week)

            await asyncio.sleep(NO_COMM_POLL_SECONDS)

        except Exception as e:
            logger.warning("no_communication_pre_advance_loop error: %s", e)
            await asyncio.sleep(120)
# === END NO-COMMUNICATION TRACKING ==========================================


def get_current_week_and_matchups():
    st = _load_week_state()
    return int(st.get("week", 0)), st.get("matchups", [])

ADVANCE_LINE_RE = re.compile(
    r"^\s*([A-Za-z0-9 .’'-]+)\s*\([^)]*\)\s*vs\s*([A-Za-z0-9 .’'-]+)\s*\([^)]*\)\s*$",
    re.IGNORECASE
)

def parse_advance_message(text: str):
    """
    Expects something like:
      WEEK 16
      49ers(U) vs Colts(U)
      Bengals(U) vs Dolphins(U)
      ...
    Returns: (week:int, matchups:[[TEAM, TEAM], ...]) with canonical ALL-CAPS names
    """
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    if not lines:
        return 0, []

    # find "WEEK N"
    week = 0
    for ln in lines[:3]:
        wk = parse_week_token(strip_division_game_label(ln))
        if wk is not None:
            week = wk
            break

    matchups = []
    for ln in lines:
        m = ADVANCE_LINE_RE.match(strip_division_game_label(ln))
        if not m:
            continue
        a = canonical_team(m.group(1).upper())
        b = canonical_team(m.group(2).upper())
        if a and b:
            matchups.append([a, b])
    return week, matchups

def opponent_for_team(team: str, matchups: list[list[str]]):
    team = canonical_team(team)
    for a, b in matchups:
        if team == a: return b
        if team == b: return a
    return None


def find_stream_link(text: str) -> str | None:
    if not text:
        return None

    # Remove Discord embed wrappers <...>
    cleaned = text.replace("<", "").replace(">", "")

    logger.info(f"[LINK DEBUG] Cleaned message: {repr(cleaned)}")

    m = LINK_RE.search(cleaned)
    if m:
        logger.info(f"[LINK DEBUG] Matched link: {m.group(1)}")
        return m.group(1)

    logger.warning("[LINK DEBUG] No link detected in message.")
    return None

def canonical_team(s: str) -> str:
    s = (s or "").upper().strip()
    # keep digits (for 49ERS) but drop punctuation
    s = re.sub(r"[^A-Z0-9 ]+", "", s)

    # common aliases
    aliases = {
        "DAL": "COWBOYS", "DALLAS": "COWBOYS",
        "MIN": "VIKINGS", "MINNESOTA": "VIKINGS",
        "NYG": "GIANTS", "SF": "49ERS", "SAN FRANCISCO": "49ERS",
        "NINERS": "49ERS"
    }
    s = aliases.get(s, s)
    return s

def extract_team_from_nick(nick: str) -> str | None:
    """
    Return a canonical TEAM (ALL CAPS) if the nickname starts with an official team
    name (Title Case in NFL_Teams.csv), ignoring leading symbols/digits/emoji.
    """
    if not nick:
        return None

    # normalize: drop leading non-alnum, then casefold for robust comparison
    lead = _leading_alnum_lower(nick)

    try:
        titles, upper_map = _load_nfl_title_and_upper()  # Title Case list + UPPER->Title map
    except Exception:
        return None

    # Find the first official team whose name is a prefix of the nickname
    for title in titles:                  # e.g., "Raiders"
        if lead.startswith(title.casefold()):
            return title.upper()          # -> "RAIDERS"

    return None

# put this near TITLE_RE (or replace TITLE_RE with this teams-only regex)
TEAMS_IN_TITLE_RE = re.compile(
    r"\b([A-Z0-9][A-Z0-9 ]+?)\b\s+vs\s+\b([A-Z0-9][A-Z0-9 ]+?)\b",
    re.IGNORECASE
)

def parse_title_for_week_and_teams(title: str) -> tuple[int | None, str | None, str | None]:
    # week can be regular (e.g., WEEK 7) or preseason (e.g., PRE 2 / PRESEASON 2 -> negative week)
    wk = parse_week_token(title or "")

    m = TEAMS_IN_TITLE_RE.search(title or "")
    if not m:
        return wk, None, None

    t1 = canonical_team(m.group(1))
    t2 = canonical_team(m.group(2))
    return wk, t1, t2


def _leading_alnum_lower(s: str) -> str:
    """Lowercased display name starting at the first letter/digit."""
    s = s or ""
    i = 0
    while i < len(s) and not s[i].isalnum():
        i += 1
    return s[i:].casefold()

def name_starts_with_team(display_name: str, team_name: str) -> bool:
    """True if display_name starts with team_name (case-insensitive), ignoring leading symbols."""
    return _leading_alnum_lower(display_name).startswith(team_name.strip().casefold())



def _check_users_member_label(member) -> str:
    # Nicknames are user-controlled; keep every label on one line and avoid
    # letting Markdown in a nickname visually impersonate report headings.
    name = " ".join(str(member.display_name or member.name or "Unknown").split())
    name = nextcord.utils.escape_markdown(name)
    return f"{name} ({member.id})"


def _build_check_users_report(guild, members, official) -> str:
    """Read-only nickname audit using the bot's existing team-prefix convention."""
    lookup = {}
    for title in official:
        title = title.strip()
        if title:
            lookup.setdefault(title.casefold(), title)

    claims = {}
    unknown = []
    seen = set()
    for member in members:
        if getattr(member, "bot", False) or member.id in seen:
            continue
        seen.add(member.id)
        disp = member.display_name or member.name or ""
        lead = _leading_alnum_lower(disp)
        # Same prefix test as the existing team resolver. This is a Discord
        # nickname claim, not proof of Madden franchise ownership.
        found = next((title for key, title in lookup.items() if lead.startswith(key)), None)
        if found is None:
            unknown.append(member)
        else:
            claims.setdefault(found, []).append(member)

    conflicts = {team: owners for team, owners in claims.items() if len(owners) > 1}
    available = sorted(
        (title for title in lookup.values() if title not in claims), key=str.casefold
    )
    member_count = sum(len(owners) for owners in claims.values())
    lines = [
        "**WURD Discord team ownership audit**",
        f"Server: {nextcord.utils.escape_markdown(guild.name)}",
        f"Claimed teams: **{len(claims)} of {len(lookup)}**",
        f"Claiming members: **{member_count}** | Unclaimed teams: **{len(available)}**",
        f"Duplicate team claims: **{len(conflicts)}**",
        "This is based on Discord nickname prefixes, not verified in-game Madden ownership.",
        "",
    ]
    if conflicts:
        lines.append("⚠️ **Conflicts — multiple members claiming the same team**")
        for team in sorted(conflicts, key=str.casefold):
            lines.append(f"**{team} ({len(conflicts[team])} claims)**")
            for member in sorted(conflicts[team], key=lambda m: (m.display_name or m.name or "").casefold()):
                lines.append(f"• {_check_users_member_label(member)}")
    else:
        lines.append("✅ No duplicate team claims detected.")

    lines.extend(["", "**Claimed teams and Discord members**"])
    if claims:
        for team in sorted(claims, key=str.casefold):
            owners = claims[team]
            lines.append(f"**{team}**" + (" — ⚠️ duplicate claims" if len(owners) > 1 else ""))
            for member in sorted(owners, key=lambda m: (m.display_name or m.name or "").casefold()):
                lines.append(f"• {_check_users_member_label(member)}")
    else:
        lines.append("No recognized team claims.")

    lines.extend(["", "**Teams without a recognized Discord claim**"])
    if available:
        lines.append(", ".join(available))
    else:
        lines.append("None.")

    lines.extend(["", f"**Members without a recognized team prefix ({len(unknown)})**",
                  "Informational only — may include recruits, Queue members and other non-owners."])
    if unknown:
        for member in sorted(unknown, key=lambda m: (m.display_name or m.name or "").casefold()):
            lines.append(f"• {_check_users_member_label(member)}")
    else:
        lines.append("None.")

    return "\n".join(lines)


@bot.command(name="check_users")
async def check_users(ctx):
    # DMs have no guild roles on ctx.author. Resolve the caller against the
    # WURD server instead, and never send the audit to a shared channel.
    if ctx.guild is not None and ctx.guild.id != GUILD_ID:
        await ctx.send("Use this command in WURD or in a private DM.", allowed_mentions=AllowedMentions.none())
        return

    guild = bot.get_guild(GUILD_ID)
    if guild is None:
        await ctx.send("❌ WURD is unavailable. Try again after the bot reconnects.", allowed_mentions=AllowedMentions.none())
        return

    try:
        requester = await guild.fetch_member(ctx.author.id)
    except nextcord.NotFound:
        requester = None
    except Exception as exc:
        logger.warning("Check users role verification failed (%s)", type(exc).__name__)
        await ctx.send("❌ Could not verify your WURD Admin role. Try again shortly.", allowed_mentions=AllowedMentions.none())
        return
    if requester is None or not any(role.name == ADMIN_ROLE_NAME for role in requester.roles):
        await ctx.send("⛔ Only WURD members with the Admin role can run this audit.", allowed_mentions=AllowedMentions.none())
        return

    target = ctx if ctx.guild is None else ctx.author
    try:
        with open(Path(__file__).resolve().parent / "NFL_Teams.csv", "r", encoding="utf-8") as f:
            official = [line.strip() for line in f if line.strip()]
        if not official:
            raise ValueError("empty team list")
    except (OSError, UnicodeError, ValueError) as exc:
        logger.warning("Check users team list unavailable (%s)", type(exc).__name__)
        await ctx.send("❌ NFL_Teams.csv is missing, empty, or unreadable. No audit was generated.", allowed_mentions=AllowedMentions.none())
        return

    try:
        # Acknowledge the command while retrieving a fresh member list.
        # If the requester cannot receive DMs, stop without publishing data.
        await target.send("🔎 Checking the current WURD member list…", allowed_mentions=AllowedMentions.none())
    except Exception:
        if ctx.guild is not None:
            await ctx.send("❌ I couldn't send you a DM. Enable DMs and try again.", allowed_mentions=AllowedMentions.none())
        return

    try:
        members = [member async for member in guild.fetch_members(limit=None)]
    except Exception as exc:
        logger.warning("Check users member fetch failed (%s)", type(exc).__name__)
        await target.send("❌ Could not retrieve the current member list. No audit was generated.", allowed_mentions=AllowedMentions.none())
        return

    # Avoid disclosing the report if the caller lost access while the member
    # list was loading. The fetched list includes their current roles.
    if not any(m.id == ctx.author.id and any(r.name == ADMIN_ROLE_NAME for r in m.roles) for m in members):
        await target.send("⛔ Your Admin role could not be confirmed. No audit was sent.", allowed_mentions=AllowedMentions.none())
        return

    report = _build_check_users_report(guild, members, official)
    try:
        for chunk in _rule_text_pages(report, 1950):
            if chunk:
                await target.send(chunk, allowed_mentions=AllowedMentions.none())
    except Exception as exc:
        logger.warning("Check users report delivery failed (%s)", type(exc).__name__)
        if ctx.guild is not None:
            await ctx.send("❌ Couldn't deliver the complete audit by DM. No audit data was posted here.", allowed_mentions=AllowedMentions.none())
        return

    if ctx.guild is not None:
        await ctx.send("✅ Team ownership audit sent to your DM.", allowed_mentions=AllowedMentions.none())


@bot.command(name="rebuild_users")
@_maintainer_only(server_only=True)
async def rebuild_users(ctx):
    guild = bot.get_guild(GUILD_ID)
    if not guild:
        return await ctx.reply("Guild not found.")
    claims, conflicts, unknowns, upper_map = _scan_guild_for_team_claims(guild)

    # Write Title Case team names to wurd24users.csv
    titles = [upper_map[t] for t in sorted(claims.keys())]
    with open('wurd24users.csv', 'w', encoding='utf-8', newline='') as f:
        for t in titles:
            f.write(t + '\n')

    report = _format_audit_report(guild, claims, conflicts, unknowns, upper_map)
    try:
        await ctx.author.send("`wurd24users.csv` regenerated.\n\n" + report)
        await ctx.reply("Regenerated `wurd24users.csv` and DM’d you the summary.")
    except:
        await ctx.reply("`wurd24users.csv` regenerated.\n\n" + report)

def get_current_season(flyer_data: dict | None = None) -> int | str:
    if not flyer_data:
        return "unknown"

    raw = flyer_data.get("season")

    if not raw:
        return "unknown"

    try:
        # Handle "season_4" → 4
        if isinstance(raw, str) and raw.startswith("season_"):
            return int(raw.split("_")[1])

        # Handle normal int or numeric string
        return int(raw)

    except Exception:
        return raw  # fallback to raw instead of "unknown"

def prefer_learned_week(parsed_week: int | None) -> int | None:
    """If we’ve learned a week from the advance, prefer it over any parsed/user week."""
    return _current_week if _current_week is not None else parsed_week

def order_by_advance(a: str, b: str) -> tuple[str, str]:
    """
    Return (L,R) in the exact left/right order from _current_pairs if possible,
    otherwise return (a,b) unchanged.
    """
    if _current_pairs:
        ab = {a, b}
        for L, R in _current_pairs:
            if {L, R} == ab:
                return (L, R)
    return (a, b)

def normalize_matchup_with_learned(t1: str | None, t2: str | None, author=None) -> tuple[str | None, str | None]:
    """
    Use _current_matchups/_current_pairs to complete/override/validate the matchup.
    Priority is the learned schedule:
      - If only one team, fill opponent from _current_matchups
      - If both teams but not a learned pair, force the correct opponent from mapping
      - If nothing parsed, try author’s nickname -> team -> opponent
      - Finally, enforce advance left/right order
    """
    t1 = canonical_team(t1) if t1 else None
    t2 = canonical_team(t2) if t2 else None

    if _current_matchups:
        if t1 and not t2:
            t2 = _current_matchups.get(t1)
        elif t2 and not t1:
            t1 = _current_matchups.get(t2)
        elif t1 and t2:
            # If user provided the wrong opponent, snap to the learned opponent
            mapped = _current_matchups.get(t1)
            if mapped and mapped != t2:
                t2 = mapped

        # If still missing both, try author nickname
        if not (t1 and t2) and author:
            author_team = extract_team_from_nick(getattr(author, "display_name", "") or "")
            if author_team:
                t1 = author_team
                t2 = _current_matchups.get(author_team)

    if t1 and t2:
        t1, t2 = order_by_advance(t1, t2)
    return t1, t2

# v21: GG uses the verified single-week Controller v2.1.
# A week advance uses a DIFFERENT MacroDroid trigger for previous + current exports.
MACRODROID_GG_URL = "https://trigger.macrodroid.com/0173acce-c77b-4627-9c87-25fb2f03d580/wurd_advance"
MACRODROID_WEEK_ADVANCE_URL = "https://trigger.macrodroid.com/0173acce-c77b-4627-9c87-25fb2f03d580/wurd_week_advance"

def trigger_macrodroid_advance(kind="gg"):
    if kind not in ("gg", "advance"):
        logger.error("Invalid WURD export kind: %s", kind)
        return
    url = MACRODROID_WEEK_ADVANCE_URL if kind == "advance" else MACRODROID_GG_URL
    try:
        r = requests.get(url, timeout=5)
        logger.info("MacroDroid %s webhook sent. Status: %s", kind, r.status_code)
        r.raise_for_status()
    except Exception as e:
        logger.error("MacroDroid %s webhook failed: %s", kind, e)


# === S20 SINGLE-WEEK REMOTE EXPORT (bot maintainer DM only) ===
# Never use the existing wurd_advance / wurd_week_advance hooks here: those
# have different purposes and are NOT safe substitutes for single-week export.
# Set these in the bot .env only AFTER installing a dedicated S20 receiver:
# WURD_S20_SINGLE_WEEK_WEBHOOK_URL=https://trigger.macrodroid.com/YOUR-S20-DEVICE-ID/wurd_single_week
# Authorization is now WURD_BOT_MAINTAINER_ID (the old WURD_S20_ALLOWED_USERS
# list is no longer used).
WURD_S20_SINGLE_WEEK_WEBHOOK_URL = os.getenv("WURD_S20_SINGLE_WEEK_WEBHOOK_URL", "").strip()
_wurd_s20_request_lock = asyncio.Lock()

@bot.group(name="s20", invoke_without_command=True)
@_maintainer_only(dm_only=True)
async def wurd_s20(ctx):
    await ctx.send("Use `!s20 week 4` to request a single-week export. This does not advance the league.",
                   allowed_mentions=AllowedMentions.none())

@wurd_s20.command(name="week")
@_maintainer_only(dm_only=True)
async def wurd_s20_week(ctx, week: int):
    # The subcommand has its own maintainer check, independent of the parent group.
    if not 1 <= week <= 18:
        await ctx.send("Only regular-season Weeks 1–18 are supported for this command.")
        return
    if not WURD_S20_SINGLE_WEEK_WEBHOOK_URL.startswith("https://trigger.macrodroid.com/"):
        await ctx.send("S20 remote receiver is not configured. Nothing was triggered.")
        return
    # Explicitly reject any webhook used for a league advance or the GG exporter.
    clean_url = WURD_S20_SINGLE_WEEK_WEBHOOK_URL.split("?", 1)[0].rstrip("/")
    if clean_url.rsplit("/", 1)[-1] != "wurd_single_week":
        await ctx.send("Unsafe remote receiver URL configuration. Nothing was triggered.")
        return
    if _wurd_s20_request_lock.locked():
        await ctx.send("Another request is being submitted. Try again after it is acknowledged.")
        return
    async with _wurd_s20_request_lock:
        # Dedicated webhook supplies integer WURD_S20_WEEK; macro validates 1..18 and confirms on-screen week.
        # HTTP success means webhook delivery only, NOT export completion.
        try:
            def _send():
                return requests.get(clean_url, params={"WURD_S20_WEEK": str(week)}, timeout=8)
            response = await asyncio.to_thread(_send)
            response.raise_for_status()
        except Exception as exc:
            logger.warning("S20 single-week webhook failed: %s", exc)
            await ctx.send(f"Could not deliver the Week {week} request to S20. No export completion is claimed.")
            return
        await ctx.send(f"Requested **Week {week}** on S20. Awaiting phone-side confirmation; this is not an export-success report.",
                       allowed_mentions=AllowedMentions.none())

# The trigger: on_thread_create (new block)
@bot.event
async def on_thread_create(thread: nextcord.Thread):
    if thread.parent_id != GAME_STREAMS_FORUM_ID:
        return

    parsed_week, pt1, pt2 = parse_title_for_week_and_teams(thread.name or "")

    try:
        author = await thread.guild.fetch_member(thread.owner_id)
    except Exception:
        author = None

    # ✅ Prefer learned week over user/title week
    week = prefer_learned_week(parsed_week)

    # ✅ Force teams to the learned mapping/order
    t1, t2 = normalize_matchup_with_learned(pt1, pt2, author=author)

    if not week or not (t1 and t2):
        return

    # eligibility unchanged...
    allowed = False
    if author:
        is_staff = any(r.name in (ADMIN_ROLE_NAME, "Broadcaster") for r in author.roles)
        if is_staff:
            allowed = True
        else:
            author_team = extract_team_from_nick(getattr(author, "display_name", "") or "")
            if author_team and author_team in (t1, t2):
                allowed = True
    if not allowed:
        return

    # Refresh for EVERY flyer. A mapping loaded at startup may be from last season.
    if not load_team_id_mapping():
        logger.error("[FLYER] Skipping %s vs %s: current team IDs unavailable", t1, t2)
        return

    home_id = TEAM_NAME_TO_ID.get(t1)
    away_id = TEAM_NAME_TO_ID.get(t2)
    if not home_id or not away_id or home_id == away_id:
        logger.error("[FLYER] Skipping: missing/duplicate team IDs for %s vs %s", t1, t2)
        return

    logger.info("MATCHUP LOOKUP: %s (%s) vs %s (%s)",
                t1, home_id, t2, away_id)

    flyer_data = (
        fetch_flyer_data(home_id, away_id, week=week)
    )

    if flyer_data:
        if "home" in flyer_data and "team1" not in flyer_data:
            flyer_data["team1"] = flyer_data["home"]
            flyer_data["team2"] = flyer_data["away"]

    season = get_current_season(flyer_data)

    if not flyer_data:
        logger.error("[FLYER] Skipping poster: could not validate current team data for %s vs %s", t1, t2)
        return
    else:
        if registry_has(season, week, t1, t2):
            logger.info(
                f"Thread: flyer already exists for season={season} week={week} {t1} vs {t2}"
            )
            return

    link = None
    try:
        parent = thread.parent
        starter = await parent.fetch_message(thread.id)
        link = find_stream_link(getattr(starter, "content", ""))
    except Exception:
        pass

    streamer_display = getattr(author, "display_name", "Unknown")

    use_ai = should_use_ai_flyer(week, t1, t2)

    if flyer_data and use_ai:
        flyer_caption = build_flyer_caption(flyer_data)
        flyer_prompt = build_flyer_image_prompt(flyer_data, left_id=home_id, right_id=away_id, week=week)
    else:
        flyer_caption = None
        flyer_prompt = None  # forces static fallback

    logger.info("=== FLYER API DATA ===")
    logger.info(json.dumps(flyer_data, indent=2))
    logger.info("=== FLYER CAPTION ===")
    logger.info(flyer_caption)
    logger.info("=== FLYER IMAGE PROMPT ===")
    logger.info(flyer_prompt)

    flyer_path, flyer_source = generate_flyer_with_fallback(
        week=week,
        t1=t1,
        t2=t2,
        streamer=streamer_display,
        link=link,
        flyer_prompt=flyer_prompt,
        flyer_data=flyer_data
    )

    # ❌ was: post_flyer_with_everyone(..., *sorted_pair(t1, t2), ...)
    msg = await post_flyer_with_everyone(
        thread,
        flyer_path,
        week,
        t1,
        t2,
        streamer_display,
        link
    )

    # Keep dedupe key sorted so A/B == B/A for registry only
    registry_put(season, week, t1, t2, {
        "thread_id": thread.id,
        "message_id": msg.id,
        "flyer_path": flyer_path,
        "author_id": getattr(author, "id", 0),
        "ts": datetime.now(dt_timezone.utc).isoformat()
    })

    if not link and author:
        bot.loop.create_task(
            watch_first_link_and_edit(
                bot,
                thread,
                author.id,
                msg.id,
                week,
                t1,
                t2,
                streamer_display,
                find_stream_link
            )
        )

# Timezone explanation helper
def extract_timezone_code(nickname):
    if not nickname:
        return None
    match = re.search(r'\b(PT|AZ|MT|CT|ET)\b(?=[^\w]*$)', nickname, flags=re.IGNORECASE)
    return match.group(1) if match else None

def get_timezone_offset_info(tz1_code, tz2_code, tz1_nick, tz2_nick):
    tz_map = {
        'PT': 'US/Pacific',
        'AZ': 'US/Arizona',
        'MT': 'US/Mountain',
        'CT': 'US/Central',
        'ET': 'US/Eastern'
    }

    if tz1_code not in tz_map or tz2_code not in tz_map:
        return None

    now = datetime.now(pytz.utc)
    tz1 = pytz.timezone(tz_map[tz1_code])
    tz2 = pytz.timezone(tz_map[tz2_code])

    time1 = now.astimezone(tz1)
    time2 = now.astimezone(tz2)
    offset1 = time1.utcoffset().total_seconds() // 3600
    offset2 = time2.utcoffset().total_seconds() // 3600
    diff = int(offset1 - offset2)

    if diff == 0:
        return f"You're both in the same time zone ({tz1_code})."

    ahead_behind = "ahead of" if diff > 0 else "behind"
    tz1_time = time1.strftime('%I').lstrip('0') + time1.strftime(' %p')
    tz2_time = time2.strftime('%I').lstrip('0') + time2.strftime(' %p')

    return f"**{tz1_code} is {abs(diff)} hour(s) {ahead_behind} {tz2_code}**\n" \
           f"example:\n{tz1_nick:<24} is {tz1_time}\n{tz2_nick:<24} is {tz2_time}\n"

MATCHUP_TZ_MAP = {
    'PT': 'US/Pacific',
    'AZ': 'US/Arizona',
    'MT': 'US/Mountain',
    'CT': 'US/Central',
    'ET': 'US/Eastern',
}

def _format_matchup_advance_line(member_info) -> str | None:
    """Return the scheduled advance or playoff deadline in the users' local time zones."""
    info = _load_scheduled_advance_info()
    label = "ADVANCE"
    try:
        if info and info.get("advance_time_iso"):
            advance_dt = _parse_scheduled_advance(info["advance_time_iso"])
        else:
            state = _load_week_state()
            week = int(state.get("week", 0))
            advance_dt = _playoff_deadline(week, state)
            if advance_dt is None:
                return None
            label = "PLAYOFF GAME DEADLINE"
    except Exception as e:
        logger.warning(f"Could not format matchup deadline line: {e}")
        return None

    # Keep each zone only once and preserve the players' channel order.
    zone_codes = []
    for _mention, display_name in member_info:
        code = extract_timezone_code(display_name)
        if code and code in MATCHUP_TZ_MAP and code not in zone_codes:
            zone_codes.append(code)

    # A matchup should normally have two timezone-tagged users. If a tag is
    # missing, still show the league deadline in Arizona time rather than omit it.
    if not zone_codes:
        zone_codes = ['AZ']

    converted = []
    for code in zone_codes:
        local_dt = advance_dt.astimezone(pytz.timezone(MATCHUP_TZ_MAP[code]))
        converted.append((code, local_dt))

    # Normal WURD advances land on the same calendar day in all U.S. zones.
    # If that ever changes, include each local day explicitly to avoid ambiguity.
    local_dates = {dt.date() for _, dt in converted}
    if len(local_dates) == 1:
        day = converted[0][1].strftime('%A')
        times = ' / '.join(
            f"{dt.strftime('%I:%M %p').lstrip('0')} {code}"
            for code, dt in converted
        )
        return f"🕐 **{label}: {day} @ {times}**"

    parts = [
        f"{dt.strftime('%A')} @ {dt.strftime('%I:%M %p').lstrip('0')} {code}"
        for code, dt in converted
    ]
    return f"🕐 **{label}: {' / '.join(parts)}**"


AP_FILE = 'ap_users.json'
# The bot and Flask app must use the same private file on the Pi, owned by
# the service user; never publish it or the owner ADMIN_TOKEN.
AP_ACCESS_DB = os.path.abspath(os.path.expanduser(os.getenv(
    "WURD_AP_ACCESS_DB", "/home/pi/projects/time_madden_old/data/ap_access.sqlite3"
)))
AP_ACCESS_CODE_SECONDS = 60 * 60
AP_ACCESS_ROLE_RECHECK_SECONDS = 30
AP_ACCESS_ROLE_FRESH_SECONDS = 120
_ap_access_issue_lock = asyncio.Lock()
# --- AP auto-reload state ---
_AP_MTIME = 0
_AP_CACHE = None

ON_VACATION_FORUM_ID = int(os.getenv("ON_VACATION_FORUM_ID", "0"))

AP_NOTIFIED_FILE = 'ap_notified.json'
AP_ALERT_ADMIN_ID = int(os.getenv("AP_ALERT_ADMIN_ID", "0"))
AP_ALERT_CHANNEL_ID = int(os.getenv("AP_ALERT_CHANNEL_ID", "0"))
AP_ALERT_TZ = os.getenv("AP_ALERT_TZ", "US/Arizona")


os.makedirs("data", exist_ok=True)


def _parse_date(d: str) -> datetime:
    # Stored as YYYY-MM-DD (no time); treat as midnight UTC for comparisons
    return datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=dt_timezone.utc)

def load_ap_users(force=False):
    global _AP_MTIME, _AP_CACHE

    try:
        mtime = os.path.getmtime(AP_FILE)
    except FileNotFoundError:
        return []

    if force or mtime != _AP_MTIME:
        with open(AP_FILE, "r", encoding="utf-8") as f:
            _AP_CACHE = json.load(f)
        _AP_MTIME = mtime

    # 🔥 ALWAYS FILTER HERE
    tz = _tz(AP_ALERT_TZ)
    today_local = datetime.now(tz).date()

    active = []
    for u in _AP_CACHE:
        try:
            start_date = _start_date(u)
            until_date = _date_from_str(u["until"])

            # skip invalid ranges
            if start_date > until_date:
                continue

            if start_date <= today_local < until_date:
                u = dict(u)
                u["user_id"] = _normalize_id(u.get("user_id"))
                active.append(u)
        except Exception:
            continue

    return active


def _normalize_id(value) -> str | None:
    """
    Coerce a Discord ID (int or string) to a normalized numeric-string.
    Returns None if it cannot be parsed as an integer.
    """
    if value is None:
        return None

    # Keep ONLY ASCII digits — no int() conversion!
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return digits if digits else None

def is_on_ap(user_id: int | str, ap_users=None):
    """
    Returns the AP entry dict if user_id is currently on AP, else None.
    Works whether ap_users.json stores IDs as ints or strings.
    """
    ap_users = ap_users if ap_users is not None else load_ap_users()
    target = _normalize_id(user_id)
    if target is None:
        return None
    for u in ap_users:
        uid = _normalize_id(u.get("user_id"))
        if uid is not None and uid == target:
            return u
    return None

# =============================== AP WEBSITE TEMPORARY ACCESS ===============================
def _ap_access_connect():
    """Create the private hashed-code database. Only the bot writes to it."""
    os.makedirs(os.path.dirname(AP_ACCESS_DB), exist_ok=True)
    try:
        fd = os.open(AP_ACCESS_DB, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    os.chmod(AP_ACCESS_DB, 0o600)
    conn = sqlite3.connect(AP_ACCESS_DB, timeout=5)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ap_access_codes ("
            "user_id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, "
            "expires_at INTEGER NOT NULL, verified_at INTEGER NOT NULL)"
        )
        conn.commit()
        return conn
    except Exception:
        conn.close()
        raise


def _ap_access_issue(user_id: int) -> tuple[str, int]:
    """One random, AP-only bearer code per administrator; store only its hash."""
    code = "ap_" + secrets.token_urlsafe(32)
    digest = hashlib.sha256(code.encode("ascii")).hexdigest()
    now = int(time.time())
    expires_at = now + AP_ACCESS_CODE_SECONDS
    with closing(_ap_access_connect()) as conn, conn:
        conn.execute("DELETE FROM ap_access_codes WHERE expires_at <= ?", (now,))
        conn.execute(
            "INSERT INTO ap_access_codes (user_id, token_hash, expires_at, verified_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
            "token_hash=excluded.token_hash, expires_at=excluded.expires_at, "
            "verified_at=excluded.verified_at",
            (str(user_id), digest, expires_at, now),
        )
    return code, expires_at


def _ap_access_revoke(user_id: int) -> bool:
    """Invalidate only this user's code, even if their Admin role was removed."""
    if not os.path.exists(AP_ACCESS_DB):
        return False
    with closing(_ap_access_connect()) as conn, conn:
        cur = conn.execute("DELETE FROM ap_access_codes WHERE user_id = ?", (str(user_id),))
        return cur.rowcount > 0


def _ap_access_active():
    if not os.path.exists(AP_ACCESS_DB):
        return []
    with closing(_ap_access_connect()) as conn, conn:
        conn.execute("DELETE FROM ap_access_codes WHERE expires_at <= ?", (int(time.time()),))
        return conn.execute("SELECT user_id, token_hash FROM ap_access_codes").fetchall()


def _ap_access_mark_role(user_id: str, digest: str, allowed: bool):
    """Only refresh/revoke the specific code checked, never a newly issued one."""
    with closing(_ap_access_connect()) as conn, conn:
        if allowed:
            now = int(time.time())
            conn.execute(
                "UPDATE ap_access_codes SET verified_at = ? WHERE user_id = ? "
                "AND token_hash = ? AND expires_at > ?", (now, user_id, digest, now)
            )
        else:
            conn.execute(
                "DELETE FROM ap_access_codes WHERE user_id = ? AND token_hash = ?",
                (user_id, digest),
            )


async def _ap_access_current_admin(user_id: int) -> bool | None:
    """Fetch the current WURD member from Discord; None means could not verify."""
    guild = bot.get_guild(GUILD_ID)
    if guild is None:
        return None
    try:
        member = await guild.fetch_member(int(user_id))
    except nextcord.NotFound:
        return False
    except Exception:
        return None
    return not getattr(member, "bot", False) and any(
        role.name == ADMIN_ROLE_NAME for role in member.roles
    )


async def _ap_access_role_watcher():
    """Renew a brief server-side role lease; deny codes when checks go stale."""
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            for uid, digest in await asyncio.to_thread(_ap_access_active):
                allowed = await _ap_access_current_admin(int(uid))
                if allowed is not None:
                    await asyncio.to_thread(_ap_access_mark_role, uid, digest, allowed)
        except Exception as exc:
            logger.warning("AP website access recheck failed (%s)", type(exc).__name__)
        await asyncio.sleep(AP_ACCESS_ROLE_RECHECK_SECONDS)


async def _ap_access_revoke_member(user_id: int):
    async with _ap_access_issue_lock:
        try:
            await asyncio.to_thread(_ap_access_revoke, user_id)
        except Exception as exc:
            logger.warning("AP website access revocation failed (%s)", type(exc).__name__)


@bot.event
async def on_member_update(before, after):
    if (
        after.guild.id == GUILD_ID
        and any(role.name == ADMIN_ROLE_NAME for role in before.roles)
        and not any(role.name == ADMIN_ROLE_NAME for role in after.roles)
    ):
        await _ap_access_revoke_member(after.id)


@bot.event
async def on_member_remove(member):
    if member.guild.id == GUILD_ID:
        await _ap_access_revoke_member(member.id)


class APAccessView(nextcord.ui.View):
    """DM controls only; link opens an unauthenticated shell with protected APIs."""
    def __init__(self, user_id: int):
        super().__init__(timeout=900)
        self.user_id = int(user_id)
        self.add_item(nextcord.ui.Button(
            label="Open AP Admin Page", url="https://wurd-madden.com/admin/ap-users/ui",
            style=nextcord.ButtonStyle.link, row=0,
        ))

    def _private_owner(self, interaction):
        return interaction.guild is None and interaction.user.id == self.user_id

    @nextcord.ui.button(label="Generate My AP Login Code", style=nextcord.ButtonStyle.green, row=1)
    async def generate_code(self, button, interaction: nextcord.Interaction):
        if not self._private_owner(interaction):
            await interaction.response.send_message("⛔ This private menu is not available to you.", ephemeral=True)
            return
        await interaction.response.defer()
        async with _ap_access_issue_lock:
            allowed = await _ap_access_current_admin(self.user_id)
            if allowed is not True:
                if allowed is False:
                    try:
                        await asyncio.to_thread(_ap_access_revoke, self.user_id)
                    except Exception:
                        pass
                await interaction.followup.send(
                    "⛔ Current WURD Admin role could not be verified. No code was issued.",
                    allowed_mentions=AllowedMentions.none(),
                )
                return
            try:
                code, expires_at = await asyncio.to_thread(_ap_access_issue, self.user_id)
            except Exception as exc:
                logger.error("AP website access issue failed (%s)", type(exc).__name__)
                await interaction.followup.send("❌ Could not generate an AP login code. Contact the bot maintainer.")
                return
        # Never write the plaintext code to logs, the shared file, or a URL.
        await interaction.followup.send(
            f"🔐 **Your private AP Login Code**\n`{code}`\n\n"
            f"Expires <t:{expires_at}:R>. Paste it only on the WURD AP admin page. "
            "Generating a new code invalidates your old one; this does not affect other admins.",
            allowed_mentions=AllowedMentions.none(),
        )

    @nextcord.ui.button(label="Revoke My AP Access Code", style=nextcord.ButtonStyle.red, row=1)
    async def revoke_code(self, button, interaction: nextcord.Interaction):
        if not self._private_owner(interaction):
            await interaction.response.send_message("⛔ This private menu is not available to you.", ephemeral=True)
            return
        await interaction.response.defer()
        async with _ap_access_issue_lock:
            try:
                removed = await asyncio.to_thread(_ap_access_revoke, self.user_id)
            except Exception as exc:
                logger.error("AP website access revoke failed (%s)", type(exc).__name__)
                await interaction.followup.send("❌ Could not revoke your code. Contact the bot maintainer.")
                return
        await interaction.followup.send(
            "✅ Your AP access code was revoked." if removed else "You do not have an active AP access code.",
            allowed_mentions=AllowedMentions.none(),
        )


AP_STATE_FILE = "ap_state.json"


def get_current_ap_state():
    ap_users = load_ap_users()

    # Only store what matters for comparison
    return sorted([
        {
            "user_id": _normalize_id(u.get("user_id")),
            "until": u.get("until")
        }
        for u in ap_users
    ], key=lambda x: x["user_id"] or "")


def load_last_ap_state():
    try:
        with open(AP_STATE_FILE, "r") as f:
            return json.load(f)
    except:
        return []


def save_ap_state(state):
    with open(AP_STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)

def ap_state_changed():
    current = get_current_ap_state()
    previous = load_last_ap_state()

    if current != previous:
        save_ap_state(current)
        return True

    return False


AP_TRIGGER_FILE = "_ap_trigger.json"
LAST_TRIGGER_TS = 0
LAST_POST_TIME = 0

def _ack_ap_trigger(generation):
    """Clear only the request just posted, not a newer Save All request."""
    def _inner():
        with open(AP_TRIGGER_FILE, "r", encoding="utf-8") as f:
            current = json.load(f)
        if not current.get("ready") or current.get("generation") != generation:
            return
        current["ready"] = False
        tmp = AP_TRIGGER_FILE + ".tmp.bot"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(current, f, indent=2)
            os.replace(tmp, AP_TRIGGER_FILE)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    try:
        import fcntl
    except ImportError:
        return _inner()
    with open(os.path.splitext(AP_FILE)[0] + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            return _inner()
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


async def ap_trigger_watcher():
    await bot.wait_until_ready()

    while not bot.is_closed():
        try:
            with open(AP_TRIGGER_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)

            if data.get("ready"):
                print("🔥 AP TRIGGER FIRED")
                if await post_ap_bulletin(bot):
                    await asyncio.to_thread(_ack_ap_trigger, data.get("generation"))
                else:
                    await asyncio.sleep(30)

        except FileNotFoundError:
            pass
        except Exception as e:
            logger.warning("AP trigger error: %s", type(e).__name__)

        await asyncio.sleep(2)

def _start_date(u: dict):
    """
    Returns the date the AP should begin (date object).
    If 'start' missing/invalid, treat as today in the alert timezone.
    """
    tz = _tz(AP_ALERT_TZ)
    today_local = datetime.now(tz).date()
    s = (u.get("start") or "").strip()
    if not s:
        return today_local
    try:
        return _date_from_str(s)
    except Exception:
        return today_local

def _date_from_str(dstr: str):
    """Return a date object from 'YYYY-MM-DD' (no timezone math)."""
    return datetime.strptime(dstr, "%Y-%m-%d").date()

# Add timedelta to the bot's datetime import:
# from datetime import datetime, timedelta


def human_date_from_date(d) -> str:
    """Pretty-print a date object without timezone shifting."""
    dummy = datetime(d.year, d.month, d.day)
    return f"{dummy.strftime('%a')}, {dummy.strftime('%b')} {d.day}, {dummy.strftime('%Y')}"


def human_date(dstr: str) -> str:
    """Pretty-print a YYYY-MM-DD string without timezone shifting."""
    return human_date_from_date(_date_from_str(dstr))


def _ap_week_after_advances(start_week, advances=3):
    """Return the league stage reached after a number of advances."""
    week = start_week
    for _ in range(advances):
        week = _next_advance_week(week)
        if week is None or (isinstance(week, str) and week.upper() == "OFFSEASON"):
            break
    return week


def _ensure_ap_fw_begin_weeks():
    # Flask uses this same ap_users.lock file around its read/modify/write.
    try:
        import fcntl
    except ImportError:
        return _ensure_ap_fw_begin_weeks_locked()  # Windows development only
    lock_path = os.path.splitext(AP_FILE)[0] + ".lock"
    try:
        with open(lock_path, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                return _ensure_ap_fw_begin_weeks_locked()
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
    except OSError as exc:
        logger.warning("Could not lock AP data for tracking migration (%s)", type(exc).__name__)


def _ensure_ap_fw_begin_weeks_locked():
    """
    Lock each AP entry to the fourth advance (after the initial three).

    The legacy JSON key ``fw_begin_week`` remains for compatibility with existing
    AP data and any external readers. It no longer denotes FW eligibility.
    New entries without that value are assigned from the current week + 3
    advances; once written, the value does not move forward with the league.
    """
    global _AP_MTIME, _AP_CACHE

    try:
        with open(AP_FILE, "r", encoding="utf-8") as f:
            raw_users = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return
    except Exception as e:
        logger.warning(f"Could not read {AP_FILE} for AP week migration: {e}")
        return

    if not isinstance(raw_users, list):
        return

    try:
        current_week, _ = get_current_week_and_matchups()
    except Exception:
        current_week = 0

    if not current_week:
        return

    changed = False
    for u in raw_users:
        if not isinstance(u, dict):
            continue
        if u.get("fw_begin_week") not in (None, ""):
            continue

        fw_begin_week = _ap_week_after_advances(current_week, 3)
        if fw_begin_week is None or (isinstance(fw_begin_week, str) and fw_begin_week.upper() == "OFFSEASON"):
            continue

        u["ap_start_week"] = current_week
        u["fw_begin_week"] = fw_begin_week
        changed = True

    if not changed:
        return

    try:
        tmp = AP_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(raw_users, f, ensure_ascii=False, indent=2)
        os.replace(tmp, AP_FILE)

        # Force the normal AP loader to refresh after the migration/write.
        _AP_MTIME = 0
        _AP_CACHE = None
        logger.info(
            "Locked AP fourth-advance weeks using current league week %s.",
            _advance_week_label(current_week),
        )
    except Exception as e:
        logger.warning(f"Could not save AP begin-week migration: {e}")


def render_ap_bulletin():
    _ensure_ap_fw_begin_weeks()
    ap_users = sorted(load_ap_users(force=True), key=lambda u: _date_from_str(u["until"]))
    today_str = datetime.now(_tz(AP_ALERT_TZ)).strftime("%b %d, %Y")

    if not ap_users:
        return (
            f"🏝️ Auto-Pilot (AP) Status — updated {today_str}\n\n"
            "No users are on Auto-Pilot right now."
        )

    lines = [f"🏝️ Auto-Pilot (AP) Status — updated {today_str}", ""]

    for u in ap_users:
        disp = u.get("display", f"User {u.get('user_id')}")
        reason = u.get("reason", "").strip()
        start = (u.get("start") or "").strip()
        until = (u.get("until") or "").strip()
        notes = u.get("notes", "").strip()

        header = f"• {disp}" + (f" — {reason}" if reason else "")
        lines.append(header)

        if start:
            lines.append(f"  AP started: {human_date(start)}")
        else:
            lines.append("  AP started: Not recorded")

        fw_begin_week = u.get("fw_begin_week")
        if fw_begin_week not in (None, ""):
            lines.append(f"  4th advance begins: {_advance_week_label(fw_begin_week)}")
        else:
            lines.append("  4th advance begins: Week not available")

        lines.append(f"  Returns: {human_date(until)}")

        if notes:
            lines.append(f"  Notes: {notes}")

        lines.append("")

    lines.append("AP opponent options:")
    lines.append("• First 3 advances: CPU or FS.")
    lines.append("• Beginning with the 4th advance: Play CPU. If the game cannot be played, contact a Commissioner.")
    lines.append("❌ Force Wins (FW) are not permitted.")
    lines.append("🔒 Inactive users or users on AP cannot make trades while in that status.")

    return "\n".join(lines).rstrip()

async def post_ap_bulletin(bot):
    if not ON_VACATION_FORUM_ID:
        logger.warning("ON_VACATION_FORUM_ID not set; skipping AP bulletin.")
        return False
    ch = bot.get_channel(ON_VACATION_FORUM_ID)
    if not ch:
        logger.warning("on-vacation-not-avail channel not found.")
        return False
    msg = render_ap_bulletin()
    for chunk in split_message(msg):
        await ch.send(chunk)
    return True


@bot.command(name='ap')
@commands.has_role(ADMIN_ROLE_NAME)
async def ap(ctx):
    if await post_ap_bulletin(bot):
        await ctx.send("AP bulletin posted.")
    else:
        await ctx.send("Could not post the AP bulletin. Contact the bot maintainer.")


def _load_notified():
    try:
        with open(AP_NOTIFIED_FILE, "r", encoding="utf-8") as f:
            return set(tuple(x) for x in json.load(f))
    except FileNotFoundError:
        return set()
    except Exception:
        return set()

def _save_notified(s: set[tuple]):
    try:
        with open(AP_NOTIFIED_FILE, "w", encoding="utf-8") as f:
            json.dump(list(s), f)
    except Exception:
        pass


async def ap_return_reminder_loop():
    notified = _load_notified()
    tz = _tz(AP_ALERT_TZ)

    while True:
        try:
            ap_users = load_ap_users()
            now_local = datetime.now(tz)
            today_local = now_local.date()
            tomorrow_local = today_local + timedelta(days=1)

            due = []
            for u in ap_users:
                try:
                    until_date = _date_from_str(u["until"])
                    if until_date == tomorrow_local:
                        due.append(u)
                except Exception:
                    continue
            if due:
                guild = bot.get_guild(GUILD_ID)
                # Where to send: DM admin if set; else channel if set; else skip
                admin_member = guild.get_member(AP_ALERT_ADMIN_ID) if AP_ALERT_ADMIN_ID else None
                alert_channel = bot.get_channel(AP_ALERT_CHANNEL_ID) if AP_ALERT_CHANNEL_ID else None

                # Prepare message
                header = f"⚠️ AP return reminder for {tomorrow_local.strftime('%a, %b %d, %Y')}"
                lines = [header, ""]
                for u in due:
                    uid = _normalize_id(u.get("user_id")) or ""
                    key = (uid, u.get("until"))
                    if key in notified:
                        continue  # already sent for this (user, date)
                    disp = u.get("display", f"User {u.get('user_id')}")
                    reason = u.get("reason", "").strip()
                    line = f"• {disp}" + (f" — {reason}" if reason else "")
                    line += f"\n  Returns: {human_date(u['until'])}\n  Action: Turn off AP."
                    lines.append(line)
                    lines.append("")
                msg = "\n".join(lines).rstrip()

                # If there is something new to notify
                if len(lines) > 2:
                    sent_ok = False
                    if admin_member:
                        try:
                            await admin_member.send(msg)
                            sent_ok = True
                        except Exception:
                            pass
                    if not sent_ok and alert_channel:
                        try:
                            await alert_channel.send(msg)
                            sent_ok = True
                        except Exception:
                            pass

                    if sent_ok:
                        for u in due:
                            uid = _normalize_id(u.get("user_id")) or ""
                            key = (uid, u.get("until"))
                            notified.add(key)
                        _save_notified(notified)
        except Exception as e:
            logger.warning(f"ap_return_reminder_loop: {e}")

        # Check hourly
        await asyncio.sleep(3600)

# ===============================
# AI MATCHUP SCHEDULING HELPERS
# ===============================

def _load_game_ai_scheduler_state() -> dict:
    try:
        with open(GAME_AI_SCHEDULER_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.warning(f"Could not load game AI scheduler state: {e}")
        return {}


def _save_game_ai_scheduler_state(state: dict) -> None:
    try:
        os.makedirs(os.path.dirname(GAME_AI_SCHEDULER_STATE_FILE), exist_ok=True)
        tmp = GAME_AI_SCHEDULER_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
        os.replace(tmp, GAME_AI_SCHEDULER_STATE_FILE)
    except Exception as e:
        logger.warning(f"Could not save game AI scheduler state: {e}")


def _game_ai_timezone_from_member(member) -> tuple[str, str] | None:
    """Infer the member's league time-zone tag from the Discord display name."""
    name = (getattr(member, "display_name", "") or "").upper()
    matches = re.findall(r"(?:^|[^A-Z])(ET|CT|MT|PT|AZ)(?:$|[^A-Z])", name)
    if not matches:
        return None

    tag = matches[-1]
    zone_map = {
        "ET": "US/Eastern",
        "CT": "US/Central",
        "MT": "US/Mountain",
        "PT": "US/Pacific",
        "AZ": "US/Arizona",
    }
    return tag, zone_map[tag]


def _game_ai_format_dt(dt: datetime, tz_name: str = "US/Arizona") -> str:
    local = dt.astimezone(pytz.timezone(tz_name))
    return local.strftime("%A, %b %d at %I:%M %p").replace(" 0", " ")


# A concrete clock time such as 6 PM, 6:30pm, 9 AM, etc.
_GAME_AI_EXPLICIT_TIME_RE = re.compile(
    r"\b(?:1[0-2]|0?[1-9])(?::[0-5]\d)?\s*(?:a\.?m\.?|p\.?m\.?)\b",
    re.IGNORECASE,
)

_GAME_AI_SIMPLE_ACCEPT_RE = re.compile(
    r"^\s*(?:yeah|yea|yep|yes|yup|ok|okay|sure|bet|works|that works|sounds good|good with me|confirmed|i can do that|i can make that)(?:[!. ]*)$",
    re.IGNORECASE,
)


def _game_ai_is_player_scheduling_turn(text: str) -> bool:
    """
    Return True when the newest player message is itself a scheduling proposal/question.

    The bot should NOT immediately paraphrase or repeat that message. It should give
    the opponent a chance to answer first.
    """
    t = (text or "").strip()
    if not t:
        return False

    # A concrete proposed time is already useful scheduling progress.
    if _GAME_AI_EXPLICIT_TIME_RE.search(t):
        return True

    low = t.casefold()
    scheduling_words = (
        "tomorrow", "tonight", "today", "monday", "tuesday", "wednesday",
        "thursday", "friday", "saturday", "sunday", "after mnf", "after snf",
        "after work", "before work", "when can", "what time", "can we play",
        "can you play", "you good with", "work for you", "how does", "later",
    )

    # Questions like "After MNF still?" or "Can you play tomorrow?" should be
    # answered by the opponent, not echoed by WURD Bot.
    if "?" in t and any(word in low for word in scheduling_words):
        return True

    return False


async def _game_ai_previous_participant_message(msg, member_ids: list[int]):
    """Get the most recent participant message before the current message."""
    try:
        async for prior in msg.channel.history(limit=12, before=msg, oldest_first=False):
            if getattr(prior.author, "bot", False):
                continue
            if prior.author.id not in member_ids:
                continue
            content = (prior.content or "").strip()
            if content:
                return prior
    except Exception as e:
        logger.warning(f"[GAME AI] previous-message lookup failed in #{getattr(msg.channel, 'name', '?')}: {e}")
    return None


def _game_ai_parse_json_reply(raw: str) -> dict | None:
    """Strict parser: invalid/non-JSON AI output means stay silent."""
    if not raw:
        return None
    txt = raw.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    try:
        obj = json.loads(txt)
    except Exception:
        logger.info("[GAME AI] Non-JSON AI response; staying silent: %r", txt[:300])
        return None
    if not isinstance(obj, dict):
        return None
    if obj.get("should_respond") is not True:
        return {"should_respond": False, "reason": str(obj.get("reason") or "")}
    message = str(obj.get("message") or "").strip()
    if not message:
        return None
    return {
        "should_respond": True,
        "reason": str(obj.get("reason") or ""),
        "message": message[:1500],
    }


async def _game_ai_recent_history(channel, limit: int) -> list[str]:
    rows = []
    try:
        async for m in channel.history(limit=limit, oldest_first=True):
            content = (m.content or "").strip()
            if not content:
                continue
            author = getattr(m.author, "display_name", getattr(m.author, "name", "Unknown"))
            stamp = m.created_at.astimezone(pytz.timezone("US/Arizona")).strftime("%a %I:%M %p AZ")
            rows.append(f"[{stamp}] {author}: {content[:700]}")
    except Exception as e:
        logger.warning(f"[GAME AI] history read failed in #{getattr(channel, 'name', '?')}: {e}")
    return rows[-limit:]


def _game_ai_is_matchup_channel(msg) -> bool:
    if not msg.guild or not isinstance(msg.channel, nextcord.TextChannel):
        return False
    category = getattr(msg.channel, "category", None)
    if not category or category.id != CATEGORY_ID:
        return False
    tracker = channel_activity_tracker.get(msg.channel.id)
    member_ids = tracker.get("member_ids", []) if tracker else []
    return len(member_ids) == 2


async def _game_ai_recent_participant_history(channel, member_ids: list[int], limit: int) -> list[str]:
    """Recent human matchup conversation only; excludes bot chatter/welcome text."""
    rows = []
    try:
        async for m in channel.history(limit=max(limit * 3, 40), oldest_first=False):
            if getattr(m.author, "bot", False) or m.author.id not in member_ids:
                continue
            content = (m.content or "").strip()
            if not content:
                continue
            author = getattr(m.author, "display_name", getattr(m.author, "name", "Unknown"))
            stamp = m.created_at.astimezone(pytz.timezone("US/Arizona")).strftime("%a %I:%M %p AZ")
            rows.append(f"[{stamp}] {author}: {content[:700]}")
            if len(rows) >= limit:
                break
    except Exception as e:
        logger.warning(f"[GAME AI] participant history read failed in #{getattr(channel, 'name', '?')}: {e}")
    rows.reverse()
    return rows


def _game_ai_week_number(info: dict) -> int | None:
    value = info.get("current_week", info.get("week"))
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _game_ai_nudge_already_sent(ch_state: dict, week: int | None, advance_dt: datetime) -> bool:
    """Honor v14 week state and conservatively honor a recent v13 post during this cycle."""
    if week is not None and ch_state.get("nudge_sent_week") == week:
        return True

    # Migration safety: if v13 already posted in this channel during the current
    # roughly-48-hour cycle, count that as this matchup's one allowed statement.
    legacy = ch_state.get("last_sent_at")
    if legacy and not ch_state.get("nudge_sent_week"):
        try:
            dt = datetime.fromisoformat(legacy)
            az = pytz.timezone("US/Arizona")
            if dt.tzinfo is None:
                dt = az.localize(dt)
            if advance_dt - timedelta(hours=60) <= dt.astimezone(az) <= advance_dt:
                return True
        except Exception:
            pass
    return False


async def _maybe_send_game_scheduling_nudge(channel, trigger_msg=None) -> None:
    """
    One-and-done Day-2 scheduling coach.

    The bot may post at most one scheduling statement in a matchup channel for
    the current week. It reviews player conversation + !playtime + the real
    advance deadline, and only speaks when scheduling is still unresolved.
    """
    if not GAME_AI_SCHEDULER_ENABLED:
        return
    if not isinstance(channel, nextcord.TextChannel):
        return

    tracker = channel_activity_tracker.get(channel.id) or {}
    member_ids = list(tracker.get("member_ids", []))
    if len(member_ids) != 2:
        return

    # If this check was triggered by a player message, do not echo a fresh
    # scheduling proposal/question. Give the opponent a chance to answer.
    if trigger_msg is not None:
        if trigger_msg.author == bot.user or getattr(trigger_msg.author, "bot", False):
            return
        if trigger_msg.author.id not in member_ids:
            return
        if (trigger_msg.content or "").lstrip().startswith("!"):
            return
        newest_text = (trigger_msg.content or "").strip()
        if _game_ai_is_player_scheduling_turn(newest_text):
            return
        if _GAME_AI_SIMPLE_ACCEPT_RE.match(newest_text):
            prior = await _game_ai_previous_participant_message(trigger_msg, member_ids)
            if prior and _GAME_AI_EXPLICIT_TIME_RE.search((prior.content or "")):
                # They naturally confirmed a concrete time. No bot statement needed.
                return

    info = _load_scheduled_advance_info()
    if not info or not info.get("advance_time_iso"):
        return
    try:
        advance_dt = _parse_scheduled_advance(info["advance_time_iso"])
    except Exception as e:
        logger.warning(f"[GAME AI] Could not parse advance deadline: {e}")
        return

    az = pytz.timezone("US/Arizona")
    now_az = datetime.now(az)
    if now_az >= advance_dt:
        return

    # WURD advances roughly every 48 hours. We intentionally wait until Day 2
    # (about the final 24 hours) before spending the channel's one bot nudge.
    day2_start = advance_dt - timedelta(hours=GAME_AI_DAY2_HOURS_BEFORE_ADVANCE)
    if now_az < day2_start:
        return

    safe_cutoff = advance_dt - timedelta(minutes=GAME_AI_ADVANCE_BUFFER_MINUTES)
    week = _game_ai_week_number(info)

    async with _game_ai_scheduler_lock:
        state = _load_game_ai_scheduler_state()
        ch_state = state.get(str(channel.id), {})
        if _game_ai_nudge_already_sent(ch_state, week, advance_dt):
            return

        history = await _game_ai_recent_participant_history(
            channel, member_ids, GAME_AI_SCHEDULER_HISTORY_LIMIT
        )

        guild = channel.guild
        participant_lines = []
        for uid in member_ids:
            member = guild.get_member(uid)
            if not member:
                continue
            tz_info = _game_ai_timezone_from_member(member)
            tz_text = "unknown league timezone"
            if tz_info:
                tag, zone_name = tz_info
                local_now = now_az.astimezone(pytz.timezone(zone_name))
                tz_text = f"{tag}; current local time {local_now.strftime('%I:%M %p').lstrip('0')}"
            availability = get_playtime(uid) or "not set"
            participant_lines.append(
                f"- {member.display_name} (Discord ID {uid}): {tz_text}; !playtime={availability}"
            )

        safe_status = (
            "The safe scheduling window is already closed. If scheduling is unresolved, the only useful nudge is to say there is not enough safe time left for a new start before advance and to contact a commissioner."
            if now_az >= safe_cutoff
            else "The safe scheduling window is still open."
        )

        prompt = f"""
You are the WURD Madden league GAME-CHANNEL SCHEDULING ASSISTANT.

This is a ONE-AND-DONE reminder system. You get at most ONE public scheduling statement in this matchup for the entire week, so spend it only if the players genuinely need help. Your default is SILENCE.

The league is now in Day 2 of an approximately 48-hour advance cycle. Review the players' actual conversation and decide whether they still lack a SPECIFIC, mutually agreed game start time.

Speak ONLY when one of these is true:
- there has been little/no scheduling activity by Day 2;
- the conversation is vague (for example "when u free", "tomorrow", "after MNF", "hit me up", "later") and no exact start time is mutually confirmed;
- one player offered windows/times but the players still have not actually agreed to one specific start;
- the safe scheduling window is nearly/fully closed and the game is still unresolved.

Stay SILENT when:
- the players already agreed to a specific day/date AND clock time;
- a player just made a reasonable specific proposal and is waiting for the opponent;
- the conversation is naturally progressing and does not yet need intervention.

Rules:
1. A game is scheduled only when BOTH players agree to a SPECIFIC day/date and start time.
2. Never repeat, paraphrase, or act as a middleman for a player's latest message.
3. Use !playtime as context, but live conversation overrides generic availability.
4. Never suggest a start after the safe cutoff.
5. Never make, recommend, or imply an FW, FS, AP, or commissioner ruling.
6. Keep the public message short, friendly, and practical. This is the only nudge they will get.
7. Do not say "Day 2" unless it helps. The main point is to get a specific time locked in.
8. A Madden game takes about {GAME_AI_GAME_DURATION_MINUTES} minutes. WURD reserves {GAME_AI_ADVANCE_BUFFER_MINUTES} minutes before advance as the safe-start cutoff.

Current Arizona time: {_game_ai_format_dt(now_az)} AZ
League advance: {_game_ai_format_dt(advance_dt)} AZ
Latest safe START time: {_game_ai_format_dt(safe_cutoff)} AZ
Status: {safe_status}

Players:
{chr(10).join(participant_lines)}

Recent PLAYER conversation, oldest to newest:
{chr(10).join(history) if history else '(no player scheduling conversation yet)'}

Return EXACTLY one JSON object and nothing else:
{{"should_respond": false, "reason": "brief internal reason", "message": ""}}
or
{{"should_respond": true, "reason": "brief internal reason", "message": "short reminder telling them what scheduling step is still missing"}}
"""

        ai_context = load_ai_advance_info(logger, ADVANCE_INFO_FILE)
        raw = generate_ai_reply(prompt, ai_context)
        decision = _game_ai_parse_json_reply(raw)
        if not decision or not decision.get("should_respond"):
            logger.info(
                "[GAME AI DAY2] Silent in #%s%s",
                channel.name,
                f": {decision.get('reason')}" if decision else ""
            )
            return

        mentions = " ".join(f"<@{uid}>" for uid in member_ids)
        content = f"{mentions}\n{decision['message']}" if mentions else decision["message"]
        sent = await channel.send(
            content,
            allowed_mentions=AllowedMentions(users=True, roles=False, everyone=False, replied_user=False),
        )

        state[str(channel.id)] = {
            "nudge_sent_week": week,
            "nudge_sent_at": now_az.isoformat(),
            "last_sent_at": now_az.isoformat(),
            "last_reason": decision.get("reason", ""),
            "last_message_id": sent.id,
        }
        _save_game_ai_scheduler_state(state)
        logger.info("[GAME AI DAY2] One-and-done nudge posted in #%s: %s", channel.name, decision.get("reason", ""))


async def maybe_send_game_scheduling_ai(msg) -> None:
    """Message-triggered check; same Day-2/one-and-done rules as the background watcher."""
    if not _game_ai_is_matchup_channel(msg):
        return
    await _maybe_send_game_scheduling_nudge(msg.channel, trigger_msg=msg)


async def game_ai_day2_watcher_loop() -> None:
    """Background scan so stalled channels get help even when nobody sends a new message."""
    await bot.wait_until_ready()
    await asyncio.sleep(30)

    while not bot.is_closed():
        try:
            if not GAME_AI_SCHEDULER_ENABLED:
                await asyncio.sleep(GAME_AI_DAY2_POLL_SECONDS)
                continue

            guild = bot.get_guild(GUILD_ID)
            category = guild.get_channel(CATEGORY_ID) if guild else None
            if not category or not isinstance(category, nextcord.CategoryChannel):
                await asyncio.sleep(GAME_AI_DAY2_POLL_SECONDS)
                continue

            ap_list = load_ap_users()
            for ch in category.text_channels:
                tracker = channel_activity_tracker.get(ch.id) or {}
                member_ids = list(tracker.get("member_ids", []))
                if len(member_ids) != 2:
                    continue

                # AP matchups are commissioner/AP-rule situations, not normal scheduling nudges.
                if any(is_on_ap(uid, ap_list) for uid in member_ids):
                    continue

                await _maybe_send_game_scheduling_nudge(ch)
                await asyncio.sleep(1.0)

            await asyncio.sleep(GAME_AI_DAY2_POLL_SECONDS)

        except Exception as e:
            logger.warning(f"game_ai_day2_watcher_loop error: {e}")
            await asyncio.sleep(120)

def _is_in_target_game_channel(ch) -> bool:
    try:
        # Text channel under the category
        if ch.type == nextcord.ChannelType.text:
            cat = getattr(ch, "category", None)
            return bool(cat and cat.id == GG_CATEGORY_ID)

        # Threads whose parent (forum/text) is under the category
        if ch.type in (
            nextcord.ChannelType.public_thread,
            nextcord.ChannelType.private_thread,
            nextcord.ChannelType.news_thread,
        ):
            parent = getattr(ch, "parent", None)
            cat = getattr(parent, "category", None) if parent else None
            return bool(cat and cat.id == GG_CATEGORY_ID)

        # Forum channel itself
        if ch.type == nextcord.ChannelType.forum:
            cat = getattr(ch, "category", None)
            return bool(cat and cat.id == GG_CATEGORY_ID)
    except Exception:
        pass
    return False


# BOT CREATING PRIVATE CHANNELS
async def create_channel_helper(guild, team_name, member_ids, ctx=None, message_content="Good Luck and Have Fun!"):
    category = guild.get_channel(CATEGORY_ID)
    if category is None or not isinstance(category, nextcord.CategoryChannel):
        if ctx:
            await ctx.send("Category not found or is not a valid category.")
        else:
            logger.warning("Category not found or is not valid.")
        return

    admin_role = nextcord.utils.get(guild.roles, name=ADMIN_ROLE_NAME)
    if not admin_role:
        if ctx:
            await ctx.send(f"Unable to find the admin role '{ADMIN_ROLE_NAME}'. Please check your server settings.")
        else:
            print(f"Admin role '{ADMIN_ROLE_NAME}' not found.")
        return

    commissioner_role = nextcord.utils.get(
        guild.roles,
        name=GAME_CHANNEL_COMMISSIONER_ROLE_NAME
    )

    overwrites = {
        guild.default_role: nextcord.PermissionOverwrite(read_messages=False),
        guild.me: nextcord.PermissionOverwrite(read_messages=True, send_messages=True),
        admin_role: nextcord.PermissionOverwrite(read_messages=True, send_messages=True)
    }

    # Allow all WURD commissioners to view and participate in every matchup channel.
    # This is a role overwrite, so commissioners are not added to the matchup
    # participant tracker, which only tracks explicit member overwrites.
    if commissioner_role:
        overwrites[commissioner_role] = nextcord.PermissionOverwrite(
            read_messages=True,
            send_messages=True
        )
    else:
        logger.warning(
            "Commissioner role '%s' not found; creating matchup channel without commissioner access.",
            GAME_CHANNEL_COMMISSIONER_ROLE_NAME
        )

    member_info = []
    for member_id in member_ids:
        member = guild.get_member(member_id)
        if member:
            overwrites[member] = nextcord.PermissionOverwrite(read_messages=True, send_messages=True)
            member_info.append((member.mention, member.display_name or member.name))

    existing_channel = nextcord.utils.get(guild.channels, name=team_name, category=category)
    if existing_channel:
        logger.info(f"Channel '{team_name}' already exists in the category '{category.name}'.")
    else:
        try:
            channel = await guild.create_text_channel(
                name=team_name,
                category=category,
                overwrites=overwrites,
                reason="Creating a private channel with the bot."
            )

            await asyncio.sleep(1.5)  # throttle between channel creations (prevents global rate limit)

            channel_activity_tracker[channel.id] = {
                "created_at": datetime.now(pytz.utc),
                "member_ids": member_ids,
                "responses": set()
            }

            # === MENTIONS (TOP) ===
            ap_list = load_ap_users()
            non_ap_mentions = []

            for member_id in member_ids:
                member = guild.get_member(member_id)
                if not member:
                    continue
                if not is_on_ap(member_id, ap_list):
                    non_ap_mentions.append(member.mention)

            if non_ap_mentions:
                await channel.send(" ".join(non_ap_mentions))
                await asyncio.sleep(1.1)  # throttle between sends

            # channel welcome message
            await channel.send(message_content)
            await asyncio.sleep(1.1)

            # Show the advance deadline near the top in the matchup users' local time zone(s).
            advance_line = _format_matchup_advance_line(member_info)
            if advance_line:
                await channel.send(advance_line, allowed_mentions=AllowedMentions.none())
                await asyncio.sleep(1.1)

            await channel.send("\u200b")
            await asyncio.sleep(1.1)

            # Timezone difference logic (keep as-is)
            if len(member_info) == 2:
                tz1_code = extract_timezone_code(member_info[0][1])
                tz2_code = extract_timezone_code(member_info[1][1])
                if tz1_code and tz2_code:
                    tz_msg = get_timezone_offset_info(tz1_code, tz2_code, member_info[0][1], member_info[1][1])
                    if tz_msg:
                        await channel.send(tz_msg)
                        await channel.send("\u200b")  # zero-width space

            # === PLAYTIME: seed or update the availability board for this matchup
            try:
                await _ensure_or_update_availability_board(channel)
            except Exception as e:
                logger.warning(f"could not seed availability board for {channel.name}: {e}")

            await channel.send("\u200b")  # zero-width space

            # Scheduling: persistent two-player approval panel (Discord only v0.1).
            try:
                await game_scheduler.create_panel(
                    channel, member_ids, team_name,
                    league_id=get_latest_league_id(),
                    season=(json.load(open(os.path.join(MADDEN_UPLOADS_DIR, "_latest.json"))).get("season") if os.path.isfile(os.path.join(MADDEN_UPLOADS_DIR, "_latest.json")) else None),
                    week=_current_week
                )
            except Exception as e:
                logger.exception("Could not create game scheduling panel in %s: %s", channel.name, e)

            # Mention reminder
            await channel.send("**Reminder:** Please **@mention** your opponent — some users won’t see messages otherwise.")

            # === AP INSERT START ===
            # spacer so AP notice stands alone
            await channel.send("\u200b")

            # === AP HEADS-UP (BOTTOM) ===
            ap_notes = []

            for member_id in member_ids:
                member = guild.get_member(member_id)
                if not member:
                    continue

                ap = is_on_ap(member_id, ap_list)
                if ap:
                    shown_name = ap.get("display", member.display_name)
                    until = ap.get("until", "")
                    ap_notes.append(
                        f"🚨 **Heads-up:** {shown_name} is on **Auto-Pilot** until "
                        f"**{human_date(until)}**.\n"
                        f"➡️ Please play the **CPU** for this matchup."
                    )

            if ap_notes:
                await channel.send("\n\n".join(ap_notes))
            # === AP INSERT END ===

            logger.info(f"Channel '{channel.name}' created successfully in category '{category.name}'.")
        except nextcord.Forbidden:
            logger.error("Bot does not have permission to create channels.")
        except nextcord.HTTPException as e:
            logger.error(f"Failed to create channel: {e}")


# Function to delete all channels in the specified category
async def delete_category_channels(guild):
    if TEST:
        logger.info("Test mode is ON: Skipping channel deletions.")
        return

    category = guild.get_channel(CATEGORY_ID)
    if category is None or not isinstance(category, nextcord.CategoryChannel):
        logger.warning("Category not found or is not a valid category.")
        return

    # Iterate through each channel in the category and delete it
    for channel in category.text_channels:
        try:
            await channel.delete(reason="Clearing category for new user-user channels")
            logger.info(f"Deleted channel '{channel.name}' in category '{category.name}'.")

            await asyncio.sleep(1.5)  # 🔴 throttle deletions (very important)

        except nextcord.Forbidden:
            logger.error(f"Bot does not have permission to delete channel '{channel.name}'.")
        except nextcord.HTTPException as e:
            logger.error(f"Failed to delete channel '{channel.name}': {e}")


# Load the user-user team names from the file generated by Wurd24Scheduler.py
def load_user_user_teams():
    try:
        with open('user_user_teams.txt', 'r') as f:
            return [line.strip() for line in f if line.strip()]
    except FileNotFoundError:
        logger.error("user_user_teams.txt file not found. Please run Wurd24Scheduler to generate it.")
        return []

# Function to fetch members of each team
async def fetch_team_members(guild, team_name):
    # Example logic to match users based on a naming convention or a lookup list (adjust based on your server setup)
    member_ids = []
    for member in guild.members:
        # Check if the member's nickname or username contains part of the team name
        if any(team_part in (member.display_name or member.name).lower() for team_part in team_name.split('-')):
            member_ids.append(member.id)
    return member_ids

async def check_inactivity():
    while True:
        now = datetime.now(pytz.utc)
        for channel_id, data in channel_activity_tracker.items():
            elapsed_time = (now - data["created_at"]).total_seconds()
            non_responders = [member_id for member_id in data["member_ids"] if member_id not in data["responses"]]

            # Check if a reminder has been sent for this channel and ensure 4-hour interval
            if channel_id in last_reminder_time:
                time_since_last_reminder = (now - last_reminder_time[channel_id]).total_seconds()
                if time_since_last_reminder < 4 * 3600:  # 4 hours
                    continue  # Skip sending another reminder

            # If no recent reminder or 4+ hours have passed, send a new reminder
            guild = bot.get_guild(GUILD_ID)
            channel = guild.get_channel(channel_id)

            if len(non_responders) == 1:
                member = guild.get_member(non_responders[0])
                await channel.send(f"{member.mention}, your opponent is waiting. Please respond.")
            elif len(non_responders) == 2:
                mentions = " ".join([guild.get_member(mid).mention for mid in non_responders])
                await channel.send(f"{mentions}, let's get this game on. Please respond.")

            # Update the last reminder time for the channel
            last_reminder_time[channel_id] = now

        # Check inactivity every 4 hours
        await asyncio.sleep(4 * 3600)

# Create channels for each user-user team with member invites
async def create_user_user_channels(guild):
    # 🔄 Load the latest AP file before creating any new channels
    # ap_list = load_ap_users()

    user_user_teams = load_user_user_teams()
    for team_name in user_user_teams:
        # Fetch the member IDs associated with the team
        member_ids = await fetch_team_members(guild, team_name)
        # Create the channel for the team and invite members
        await create_channel_helper(
            guild,
            team_name=team_name,
            member_ids=member_ids,
            message_content=f"Welcome to the {team_name} channel!",
            )
        await asyncio.sleep(0.8)


def get_time_zones():
    pt_time = datetime.now(pytz.timezone('US/Pacific'))
    az_time = datetime.now(pytz.timezone('US/Arizona'))
    mtn_time = datetime.now(pytz.timezone('US/Mountain'))
    central_time = datetime.now(pytz.timezone('US/Central'))
    eastern_time = datetime.now(pytz.timezone('US/Eastern'))
    return (pt_time, az_time, mtn_time, central_time, eastern_time)


# Function to split a long message into chunks of a specific size
def split_message(message, max_length=2000):
    # Initialize list to hold split messages
    split_messages = []

    # Split message by return characters
    paragraphs = message.split('\n')
    current_message = ""

    for paragraph in paragraphs:
        # Add the paragraph and a newline to the current message if it stays within max_length
        if len(current_message) + len(paragraph) + 1 <= max_length:
            current_message += paragraph + '\n'
        else:
            # Append the current message to split_messages and start a new one
            split_messages.append(current_message.strip())
            current_message = paragraph + '\n'

    # Append the remaining message part
    if current_message:
        split_messages.append(current_message.strip())

    return split_messages


# Function to check members in a specific channel and save nicknames matching NFL teams
from pathlib import Path


# ============================================================================
# WURD RULES: public lookup + private commissioner management
# ============================================================================
def _rules_now_iso() -> str:
    return datetime.now(pytz.timezone("US/Arizona")).isoformat()


def _ensure_rules_live_file() -> bool:
    """
    Ensure the live mutable rules file exists.

    Git should track RULES_DEFAULT_FILE (normally rules_default.json at the
    project root), while data/rules.json remains ignored and is modified by
    Discord rule-management commands. On a fresh Pi checkout, copy the seed
    file into the live data location exactly once. Existing live rules are
    never overwritten.
    """
    if os.path.exists(RULES_FILE):
        return True

    if not os.path.exists(RULES_DEFAULT_FILE):
        logger.error(
            "Live rules file is missing (%s) and seed file was not found (%s)",
            RULES_FILE,
            RULES_DEFAULT_FILE,
        )
        return False

    parent = os.path.dirname(RULES_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)

    tmp = RULES_FILE + ".seed.tmp"
    try:
        shutil.copyfile(RULES_DEFAULT_FILE, tmp)
        os.replace(tmp, RULES_FILE)
        logger.info(
            "Created live rules file %s from tracked seed %s",
            RULES_FILE,
            RULES_DEFAULT_FILE,
        )
        return True
    except Exception as e:
        logger.error(
            "Could not initialize live rules file %s from %s: %s",
            RULES_FILE,
            RULES_DEFAULT_FILE,
            e,
        )
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def _load_rules_data() -> dict:
    _ensure_rules_live_file()
    try:
        with open(RULES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
            raise ValueError("rules.json must contain a top-level 'rules' list")
        data.setdefault("schema_version", 2)
        data.setdefault("sync_enabled", False)
        data.setdefault("rules_channel_id", None)
        data.setdefault("index_message_id", None)
        data.setdefault("audit_log", [])
        ids = set()
        for rule in data["rules"]:
            if not isinstance(rule, dict) or not isinstance(rule.get("id"), (str, int)):
                raise ValueError("Rules must have unique non-empty IDs")
            rule_id = str(rule["id"])
            if not rule_id.strip() or rule_id in ids:
                raise ValueError("Rules must have unique non-empty IDs")
            ids.add(rule_id)
            rule.setdefault("active", True)
            rule.setdefault("aliases", [])
            rule.setdefault("discord_message_id", None)
            rule.setdefault("updated_by", None)
            rule.setdefault("updated_at", None)
        _normalize_rule_numbers(data)
        return data
    except FileNotFoundError:
        logger.error("Rules file not found: %s", RULES_FILE)
        return {"schema_version": 2, "rules": [], "sync_enabled": False, "audit_log": [], "_load_error": True}
    except Exception as e:
        logger.error("Could not load rules data: %s", e)
        return {"schema_version": 2, "rules": [], "sync_enabled": False, "audit_log": [], "_load_error": True}


def _save_rules_data(data: dict, *, backup: bool = True) -> None:
    """Atomically save rules.json. Keep one .bak copy of the previous file."""
    if data.get("_load_error"):
        raise ValueError("Cannot save unavailable rule data")
    parent = os.path.dirname(RULES_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)

    if backup and os.path.exists(RULES_FILE):
        try:
            with open(RULES_FILE, "rb") as src_f, open(RULES_FILE + ".bak", "wb") as bak_f:
                bak_f.write(src_f.read())
        except Exception as e:
            logger.warning("Could not create rules backup: %s", e)

    tmp = RULES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, RULES_FILE)


def _normalize_rule_numbers(data: dict) -> None:
    """Keep active public rules numbered contiguously; preserve old numbers on archived rules."""
    rules = data.get("rules", [])
    active = [r for r in rules if r.get("active", True)]
    active.sort(key=lambda r: (
        r.get("number") if isinstance(r.get("number"), int) else 10**9,
        str(r.get("title", "")).casefold(),
    ))

    for idx, rule in enumerate(active, start=1):
        rule["number"] = idx

    for rule in rules:
        if not rule.get("active", True):
            if rule.get("number") is not None:
                rule.setdefault("former_number", rule.get("number"))
            rule["number"] = None

    data["next_rule_number"] = len(active) + 1


def _active_rules(data: dict) -> list[dict]:
    _normalize_rule_numbers(data)
    return sorted(
        [r for r in data.get("rules", []) if r.get("active", True)],
        key=lambda r: int(r.get("number") or 10**9),
    )


def _rule_token(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").casefold())


def _resolve_rule(data: dict, query: str) -> tuple[dict | None, list[dict]]:
    """Resolve a public rule by displayed number, ID, title, or alias."""
    q = (query or "").strip()
    active = _active_rules(data)
    if not q:
        return None, []

    if q.isdigit():
        wanted = int(q)
        for rule in active:
            if int(rule.get("number") or -1) == wanted:
                return rule, []
        return None, []

    token = _rule_token(q)
    exact = []
    partial = []
    for rule in active:
        candidates = [
            str(rule.get("id", "")),
            str(rule.get("title", "")),
            *[str(a) for a in rule.get("aliases", [])],
        ]
        candidate_tokens = [_rule_token(x) for x in candidates if x]
        if token in candidate_tokens:
            exact.append(rule)
        elif token and any(token in ct or ct in token for ct in candidate_tokens if ct):
            partial.append(rule)

    if len(exact) == 1:
        return exact[0], []
    if len(exact) > 1:
        return None, exact
    if len(partial) == 1:
        return partial[0], []
    return None, partial[:5]


def _rule_by_id(data: dict, rule_id: str, *, include_inactive: bool = False) -> dict | None:
    for rule in data.get("rules", []):
        if str(rule.get("id")) == str(rule_id):
            if include_inactive or rule.get("active", True):
                return rule
    return None


def _rules_slug(title: str, data: dict) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", (title or "rule").casefold()).strip("_") or "rule"
    used = {str(r.get("id")) for r in data.get("rules", [])}
    candidate = base
    n = 2
    while candidate in used:
        candidate = f"{base}_{n}"
        n += 1
    return candidate


def _parse_rule_aliases(raw: str) -> list[str]:
    parts = re.split(r"[,\n]+", raw or "")
    result = []
    seen = set()
    for part in parts:
        alias = re.sub(r"\s+", " ", part).strip()
        if not alias:
            continue
        key = alias.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(alias)
    return result[:30]


def _rules_audit(data: dict, action: str, user_id: int, rule: dict | None = None, details: str | None = None) -> None:
    entry = {
        "at": _rules_now_iso(),
        "action": action,
        "user_id": int(user_id),
    }
    if rule:
        entry["rule_id"] = rule.get("id")
        entry["rule_number"] = rule.get("number")
        entry["title"] = rule.get("title")
    if details:
        entry["details"] = details
    log = data.setdefault("audit_log", [])
    log.append(entry)
    if len(log) > 200:
        del log[:-200]


async def _rules_admin_user(user_id: int) -> bool:
    """Only members of WURD with the Admin role may manage rules."""
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return False

    member = await _wurd_member(uid)
    return any(role.name == ADMIN_ROLE_NAME for role in getattr(member, "roles", []))


async def _rules_private_interaction(interaction, user_id: int) -> bool:
    return (
        interaction.guild is None
        and interaction.user.id == user_id
        and await _rules_admin_user(interaction.user.id)
    )


def _rule_utf16_length(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _rule_text_pages(text: str, limit: int) -> list[str]:
    """Preserve every character; split even an unbroken paragraph at Discord-safe limits."""
    pages = []
    start = units = 0
    for i, char in enumerate(text):
        width = 2 if ord(char) > 0xFFFF else 1
        if units + width > limit:
            pages.append(text[start:i])
            start, units = i, 0
        units += width
    if start < len(text):
        pages.append(text[start:])
    return pages or [""]


def _rule_clip(text: str, limit: int) -> str:
    if _rule_utf16_length(text) <= limit:
        return text
    return _rule_text_pages(text, limit - 1)[0] + "…"


def _rule_snapshot(rule: dict) -> tuple:
    """Compare actual wording/aliases, not the changing public rule number or message ID."""
    return (
        rule.get("title"), rule.get("content"), tuple(rule.get("aliases", [])),
        rule.get("updated_at"),
    )


_RULE_EDIT_TOO_LONG = (
    "This existing rule exceeds Discord's safe edit-form limits. "
    "Its complete text can still be read here; contact the bot maintainer to edit it without truncation."
)


def _rule_edit_form_fits(rule: dict) -> bool:
    return (
        _rule_utf16_length(str(rule.get("title") or "")) <= 100
        and _rule_utf16_length(str(rule.get("content") or "")) <= 4000
        and _rule_utf16_length(", ".join(str(a) for a in rule.get("aliases", []))) <= 300
    )


def _rule_archive_prompt(rule: dict) -> str:
    return (
        f"⚠️ **Delete/Archive Rule {rule['number']} — {rule['title']}?**\n\n"
        "It will disappear from the active rulebook and bot-managed #league-rules, "
        "but its data is retained for recovery."
    )


_RULE_PUBLISH_PROMPT = (
    "📘 **Publish the bot-managed WURD rulebook?**\n\n"
    "This will post a new rules index plus one bot-owned message for every active rule in #league-rules.\n"
    "**It will not delete the old manual messages.**"
)


def _rules_index_text(data: dict, *, include_admin: bool = False) -> str:
    rules = _active_rules(data)
    lines = [
        "📘 **WURD LEAGUE RULES**",
        "",
    ]
    for rule in rules:
        lines.append(f"**{rule['number']}.** {rule.get('title', 'Untitled Rule')}")

    lines += [
        "",
        "Type `!rules <number>` or a topic name.",
        "Examples: `!rules 1`, `!rules ap`, `!rules trades`",
        "",
        "Full rulebook: **#league-rules**",
    ]

    if include_admin:
        lines += ["", "🔧 **ADMIN RULE MANAGEMENT — Admin role only (DM)**",
                  _rules_management_commands()]
    return "\n".join(lines)


def _rules_management_commands() -> str:
    """Shared command descriptions for !help, !admin and !rules."""
    return (
        "`!rules manage` — Open the interactive rule manager (select, read, edit or archive).\n"
        "`!rules add` — Append a rule. Select a rule in the manager to insert after it.\n"
        "`!rules edit <number or topic>` — Edit a rule, e.g. `!rules edit 6`.\n"
        "`!rules delete <number or topic>` — Delete/archive a rule after confirmation.\n"
        "`!rules publish` — First-time publish of the bot-managed #league-rules rulebook.\n"
        "`!rules sync` — Resync the bot-managed #league-rules messages."
    )


def _rules_admin_help_text() -> str:
    return (
        "🔧 **WURD RULE MANAGEMENT — Admin role only (DM)**\n\n"
        + _rules_management_commands()
        + "\n\nNormal lookups still work: `!rules 1`, `!rules ap`, etc."
    )


def _rule_lookup_text(rule: dict) -> str:
    return (
        f"📘 **RULE {rule.get('number')} — {rule.get('title', 'Untitled Rule').upper()}**\n\n"
        f"{rule.get('content', '').strip()}\n\n"
        "📌 Full rulebook: **#league-rules**"
    )


def _rule_embed(rule: dict) -> nextcord.Embed:
    embed = nextcord.Embed(
        title=f"📘 RULE {rule.get('number')} — {rule.get('title', 'Untitled Rule')}",
        description=(rule.get("content") or "(No rule text.)")[:4096],
    )
    embed.set_footer(text="WURD official rules data • Quick lookup: !rules <number or topic>")
    return embed


async def _get_rules_channel():
    guild = bot.get_guild(GUILD_ID)
    if guild is None:
        return None

    if RULES_CHANNEL_ID:
        channel = guild.get_channel(RULES_CHANNEL_ID)
        if channel is None:
            try:
                channel = await bot.fetch_channel(RULES_CHANNEL_ID)
            except Exception:
                channel = None
        if channel is not None:
            return channel

    for channel in guild.text_channels:
        if channel.name.casefold() == RULES_CHANNEL_NAME.casefold():
            return channel
    return None


async def _fetch_rules_message(channel, message_id):
    if not message_id:
        return None
    try:
        return await channel.fetch_message(int(message_id))
    except Exception:
        return None


def _rule_message_ids(values) -> set[int]:
    result = set()
    for value in values:
        try:
            value = int(value)
        except (TypeError, ValueError):
            continue
        if value > 0:
            result.add(value)
    return result


async def _cleanup_replaced_rule_messages(channel, data: dict) -> set[int]:
    """Delete only explicitly tracked, retired bot-owned posts; keep failures for retry."""
    protected = _rule_message_ids(
        [data.get("index_message_id")] +
        [rule.get("discord_message_id") for rule in _active_rules(data)]
    )
    pending = _rule_message_ids(data.get("pending_rule_message_cleanup", [])) - protected
    remaining = set()
    for message_id in sorted(pending):
        try:
            msg = await channel.fetch_message(message_id)
            if msg.author.id != bot.user.id:
                logger.warning("Skipped non-bot message %s during rule cleanup", message_id)
                continue
            await msg.delete()
        except nextcord.NotFound:
            pass  # Already gone.
        except Exception as exc:
            logger.warning("Rule cleanup will retry message %s: %s", message_id, exc)
            remaining.add(message_id)
    data["pending_rule_message_cleanup"] = sorted(remaining)
    _save_rules_data(data, backup=False)
    return remaining


async def _sync_rules_channel(data: dict) -> tuple[bool, str]:
    """Keep bot-managed rule posts in number order, without touching manual posts."""
    if data.get("_load_error"):
        return False, "Rules data is unavailable."
    channel = await _get_rules_channel()
    if channel is None:
        return False, "I couldn't find the `#league-rules` channel."

    data["rules_channel_id"] = int(channel.id)
    index_text = (
        "🏈 **WURD MADDEN LEAGUE RULES**\n\n"
        "These rules exist to keep the league competitive, fair, organized, and drama-free. "
        "By joining WURD, you agree to follow all league rules.\n\n"
        + _rules_index_text(data, include_admin=False)
        + "\n\n📌 This channel is generated from the official `rules.json` data."
    )

    index_msg = await _fetch_rules_message(channel, data.get("index_message_id"))
    if index_msg and index_msg.author.id == bot.user.id:
        try:
            await index_msg.edit(content=index_text, embed=None, allowed_mentions=AllowedMentions.none())
        except Exception:
            index_msg = None
    else:
        index_msg = None

    if index_msg is None:
        try:
            index_msg = await channel.send(index_text, allowed_mentions=AllowedMentions.none())
            data["index_message_id"] = int(index_msg.id)
            # Save its reference immediately so a later post failure cannot duplicate the index.
            _save_rules_data(data, backup=False)
            try:
                await index_msg.pin(reason="WURD official rules index")
            except Exception as e:
                logger.warning("Could not pin WURD rules index: %s", e)
        except Exception as e:
            return False, f"I found #league-rules but could not post the index: {e}"

    active = _active_rules(data)
    # Discord snowflakes sort by message creation. Keep the longest existing
    # prefix in increasing order. A missing or out-of-order post means the
    # suffix must be published again (Discord cannot move older messages).
    rebuild_from = len(active)
    previous_id = 0
    for i, rule in enumerate(active):
        msg = await _fetch_rules_message(channel, rule.get("discord_message_id"))
        if not msg or msg.author.id != bot.user.id or int(msg.id) <= previous_id:
            rebuild_from = i
            break
        try:
            await msg.edit(content=None, embed=_rule_embed(rule), allowed_mentions=AllowedMentions.none())
        except Exception as exc:
            logger.warning("Will republish rule suffix after edit failure: %s", exc)
            rebuild_from = i
            break
        previous_id = int(msg.id)
        await asyncio.sleep(0.15)

    suffix = active[rebuild_from:]
    staged = []
    try:
        # Stage a complete ordered suffix before removing any old rule posts.
        for rule in suffix:
            msg = await channel.send(embed=_rule_embed(rule), allowed_mentions=AllowedMentions.none())
            staged.append(msg)
            await asyncio.sleep(0.15)
    except Exception as exc:
        # Old references are untouched; safely retire only the incomplete new posts.
        pending = _rule_message_ids(data.get("pending_rule_message_cleanup", []))
        pending.update(int(msg.id) for msg in staged)
        data["pending_rule_message_cleanup"] = sorted(pending)
        _save_rules_data(data, backup=False)
        await _cleanup_replaced_rule_messages(channel, data)
        return False, f"Could not publish the complete ordered rule list: {exc}. Existing rule posts were retained; use Sync to retry."

    pending = _rule_message_ids(data.get("pending_rule_message_cleanup", []))
    for rule, msg in zip(suffix, staged):
        pending.update(_rule_message_ids([rule.get("discord_message_id")]))
        rule["discord_message_id"] = int(msg.id)
    for rule in data.get("rules", []):
        if not rule.get("active", True) and rule.get("discord_message_id"):
            pending.update(_rule_message_ids([rule["discord_message_id"]]))
            rule["discord_message_id"] = None

    # Commit the new references and the deletion queue before deleting anything.
    # A failed delete is retried on the next Sync, including after bot restart.
    data["pending_rule_message_cleanup"] = sorted(pending)
    _save_rules_data(data, backup=False)
    remaining = await _cleanup_replaced_rule_messages(channel, data)
    if remaining:
        return False, (
            f"Published {len(active)} rules in order, but {len(remaining)} retired bot post(s) could not be removed. "
            "Use Sync to retry cleanup."
        )
    return True, f"Synced {len(active)} rules to #{getattr(channel, 'name', 'league-rules')}."


async def _sync_after_rule_change(data: dict) -> str:
    if not data.get("sync_enabled", False):
        return "Rule saved. #league-rules sync is not enabled yet; DM `!rules publish` when you're ready to publish the bot-managed rulebook."
    ok, detail = await _sync_rules_channel(data)
    return ("Rule saved and " + detail) if ok else ("Rule saved, but channel sync failed: " + detail)


async def _send_rules_chunks(target, text: str) -> None:
    for chunk in _rule_text_pages(text, 1950):
        if chunk:
            await target.send(chunk, allowed_mentions=AllowedMentions.none())


class RuleAddModal(nextcord.ui.Modal):
    def __init__(self, user_id: int, *, manager=None, after_rule=None):
        title = f"Insert After Rule {after_rule['number']}" if after_rule is not None else "Add WURD Rule"
        super().__init__(title=title, timeout=300)
        self.user_id = int(user_id)
        self.manager = manager
        # Record the stable ID, not the number displayed when the form opened.
        self.after_rule_id = str(after_rule["id"]) if after_rule is not None else None
        self.rule_title = nextcord.ui.TextInput(
            label="Rule title",
            placeholder="Example: Salary Cap Rules",
            required=True,
            max_length=100,
        )
        self.aliases = nextcord.ui.TextInput(
            label="Aliases (comma separated)",
            placeholder="salary, cap, contracts",
            required=False,
            max_length=300,
        )
        self.rule_text = nextcord.ui.TextInput(
            label="Rule text",
            placeholder="Enter the full official rule wording...",
            style=nextcord.TextInputStyle.paragraph,
            required=True,
            max_length=4000,
        )
        self.add_item(self.rule_title)
        self.add_item(self.aliases)
        self.add_item(self.rule_text)

    async def callback(self, interaction: nextcord.Interaction):
        if not await _rules_private_interaction(interaction, self.user_id):
            await interaction.response.send_message("⛔ You are not authorized to manage WURD rules.")
            return

        title = re.sub(r"\s+", " ", str(self.rule_title.value or "")).strip()
        content = str(self.rule_text.value or "").strip()
        if not title or not content:
            await interaction.response.send_message("❌ A title and rule text are required.")
            return

        await interaction.response.defer()
        async with RULES_LOCK:
            data = _load_rules_data()
            if data.get("_load_error"):
                await interaction.followup.send("❌ Rules data is unavailable. Nothing was saved.")
                return
            active = _active_rules(data)
            after_rule = None
            if self.after_rule_id is not None:
                after_rule = _rule_by_id(data, self.after_rule_id)
                if after_rule is None:
                    await interaction.followup.send(
                        "❌ The rule you wanted to insert after is no longer active. Reopen the manager and select another rule. Nothing was saved."
                    )
                    return
            position = after_rule["number"] if after_rule is not None else len(active)
            rule = {
                "number": position + 1,
                "id": _rules_slug(title, data),
                "title": title,
                "aliases": _parse_rule_aliases(str(self.aliases.value or "")),
                "active": True,
                "content": content,
                "source": "Added via Discord rule manager",
                "discord_message_id": None,
                "updated_by": int(interaction.user.id),
                "updated_at": _rules_now_iso(),
            }
            # Reassign all active numbers explicitly before normalization, so
            # the new rule never ties an existing number or sorts by title.
            active.insert(position, rule)
            for number, active_rule in enumerate(active, start=1):
                active_rule["number"] = number
            data.setdefault("rules", []).append(rule)
            _normalize_rule_numbers(data)
            details = (
                f"Inserted after Rule {after_rule['number']} ({after_rule['id']})"
                if after_rule is not None else None
            )
            _rules_audit(data, "add", interaction.user.id, rule, details=details)
            _save_rules_data(data)
            sync_note = await _sync_after_rule_change(data)

        result = (
            f"✅ Inserted **Rule {rule['number']} — {rule['title']}** after Rule {position}. "
            "Later active rules have been renumbered."
            if self.after_rule_id is not None
            else f"✅ Added **Rule {rule['number']} — {rule['title']}** at the end."
        )
        await interaction.followup.send(
            f"{result}\n{sync_note}",
            allowed_mentions=AllowedMentions.none(),
        )
        if self.manager:
            await self.manager.refresh_after_change(rule_id=rule["id"])


class RuleAddView(nextcord.ui.View):
    def __init__(self, user_id: int):
        super().__init__(timeout=180)
        self.user_id = int(user_id)

    @nextcord.ui.button(label="Add Rule", style=nextcord.ButtonStyle.green, emoji="➕")
    async def add_rule(self, button: nextcord.ui.Button, interaction: nextcord.Interaction):
        if not await _rules_private_interaction(interaction, self.user_id):
            await interaction.response.send_message("⛔ This control is not available to you.")
            return
        await interaction.response.send_modal(RuleAddModal(interaction.user.id))


class RuleEditModal(nextcord.ui.Modal):
    def __init__(self, user_id: int, rule: dict, *, manager=None):
        if not _rule_edit_form_fits(rule):
            raise ValueError(_RULE_EDIT_TOO_LONG)
        super().__init__(title=f"Edit Rule {rule.get('number')}", timeout=300)
        self.user_id = int(user_id)
        self.rule_id = str(rule.get("id"))
        self.expected_rule = _rule_snapshot(rule)
        self.manager = manager
        self.rule_title = nextcord.ui.TextInput(
            label="Rule title",
            required=True,
            max_length=100,
            default_value=str(rule.get("title") or ""),
        )
        self.aliases = nextcord.ui.TextInput(
            label="Aliases (comma separated)",
            required=False,
            max_length=300,
            default_value=", ".join(str(a) for a in rule.get("aliases", [])) or None,
        )
        self.rule_text = nextcord.ui.TextInput(
            label="Rule text",
            style=nextcord.TextInputStyle.paragraph,
            required=True,
            max_length=4000,
            default_value=str(rule.get("content") or ""),
        )
        self.add_item(self.rule_title)
        self.add_item(self.aliases)
        self.add_item(self.rule_text)

    async def callback(self, interaction: nextcord.Interaction):
        if not await _rules_private_interaction(interaction, self.user_id):
            await interaction.response.send_message("⛔ You are not authorized to manage WURD rules.")
            return

        title = re.sub(r"\s+", " ", str(self.rule_title.value or "")).strip()
        content = str(self.rule_text.value or "").strip()
        if not title or not content:
            await interaction.response.send_message("❌ A title and rule text are required.")
            return

        await interaction.response.defer()
        async with RULES_LOCK:
            data = _load_rules_data()
            rule = _rule_by_id(data, self.rule_id)
            if rule is None:
                await interaction.followup.send("❌ That rule is unavailable or has been archived. Nothing was saved.")
                return
            if _rule_snapshot(rule) != self.expected_rule:
                await interaction.followup.send("⚠️ Someone changed this rule while your form was open. Reopen the rule and try again; nothing was overwritten.")
                return

            rule["title"] = title
            rule["aliases"] = _parse_rule_aliases(str(self.aliases.value or ""))
            rule["content"] = content
            rule["updated_by"] = int(interaction.user.id)
            rule["updated_at"] = _rules_now_iso()
            _rules_audit(data, "edit", interaction.user.id, rule)
            _save_rules_data(data)
            sync_note = await _sync_after_rule_change(data)

        await interaction.followup.send(
            f"✅ Updated **Rule {rule['number']} — {rule['title']}**.\n{sync_note}",
            allowed_mentions=AllowedMentions.none(),
        )
        if self.manager:
            await self.manager.refresh_after_change(rule_id=rule["id"])


class RuleEditView(nextcord.ui.View):
    def __init__(self, user_id: int, rule_id: str, rule_number: int, title: str):
        super().__init__(timeout=180)
        self.user_id = int(user_id)
        self.rule_id = str(rule_id)
        self.rule_number = int(rule_number)
        self.title = title

    @nextcord.ui.button(label="Edit Rule", style=nextcord.ButtonStyle.blurple, emoji="✏️")
    async def edit_rule(self, button: nextcord.ui.Button, interaction: nextcord.Interaction):
        if not await _rules_private_interaction(interaction, self.user_id):
            await interaction.response.send_message("⛔ This control is not available to you.")
            return
        data = _load_rules_data()
        rule = _rule_by_id(data, self.rule_id)
        if rule is None:
            await interaction.response.send_message("❌ That rule no longer exists or has been archived.")
            return
        if not _rule_edit_form_fits(rule):
            await interaction.response.send_message(_RULE_EDIT_TOO_LONG)
            return
        await interaction.response.send_modal(RuleEditModal(interaction.user.id, rule))


class RuleDeleteConfirmView(nextcord.ui.View):
    def __init__(self, user_id: int, rule_id: str, *, rule=None, manager=None):
        super().__init__(timeout=180)
        self.user_id = int(user_id)
        self.rule_id = str(rule_id)
        self.expected_rule = _rule_snapshot(rule) if rule is not None else None
        self.manager = manager

    @nextcord.ui.button(label="Delete/Archive Rule", style=nextcord.ButtonStyle.red, emoji="🗑️")
    async def confirm_delete(self, button: nextcord.ui.Button, interaction: nextcord.Interaction):
        if not await _rules_private_interaction(interaction, self.user_id):
            await interaction.response.send_message("⛔ This control is not available to you.")
            return

        await interaction.response.defer()
        async with RULES_LOCK:
            data = _load_rules_data()
            rule = _rule_by_id(data, self.rule_id)
            if rule is None:
                await interaction.followup.send("❌ That rule is unavailable or has already been archived. Nothing was deleted.")
                return
            if self.expected_rule is not None and _rule_snapshot(rule) != self.expected_rule:
                await interaction.followup.send("⚠️ This rule changed after you opened the confirmation. Refresh and review it again; nothing was archived.")
                return

            old_number = rule.get("number")
            old_title = rule.get("title")
            rule["former_number"] = old_number
            rule["active"] = False
            rule["number"] = None
            rule["deleted_by"] = int(interaction.user.id)
            rule["deleted_at"] = _rules_now_iso()
            _normalize_rule_numbers(data)
            _rules_audit(data, "delete", interaction.user.id, rule, details=f"Former Rule {old_number}")
            _save_rules_data(data)
            sync_note = await _sync_after_rule_change(data)

        try:
            if interaction.message:
                await interaction.message.edit(view=None)
        except Exception:
            pass
        self.stop()
        await interaction.followup.send(
            f"✅ Archived former **Rule {old_number} — {old_title}**.\n{sync_note}",
            allowed_mentions=AllowedMentions.none(),
        )
        if self.manager:
            await self.manager.refresh_after_change(show_list=True)

    @nextcord.ui.button(label="Cancel", style=nextcord.ButtonStyle.gray, emoji="✖️")
    async def cancel_delete(self, button: nextcord.ui.Button, interaction: nextcord.Interaction):
        if not await _rules_private_interaction(interaction, self.user_id):
            await interaction.response.send_message("This private confirmation is not available to you.")
            return
        try:
            await interaction.response.edit_message(content="✅ Delete cancelled.", view=None)
        except Exception:
            await interaction.response.send_message("✅ Delete cancelled.")
        self.stop()


class RulePublishConfirmView(nextcord.ui.View):
    def __init__(self, user_id: int, *, manager=None):
        super().__init__(timeout=180)
        self.user_id = int(user_id)
        self.manager = manager

    @nextcord.ui.button(label="Publish Bot-Managed Rulebook", style=nextcord.ButtonStyle.green, emoji="📘")
    async def publish(self, button: nextcord.ui.Button, interaction: nextcord.Interaction):
        if not await _rules_private_interaction(interaction, self.user_id):
            await interaction.response.send_message("⛔ This control is not available to you.")
            return

        await interaction.response.defer()
        async with RULES_LOCK:
            data = _load_rules_data()
            if data.get("_load_error"):
                await interaction.followup.send("❌ Rules data is unavailable. Nothing was published.")
                return
            if data.get("sync_enabled", False):
                await interaction.followup.send("Already published. Use Sync #league-rules to refresh.")
                return
            data["sync_enabled"] = True
            _rules_audit(data, "publish", interaction.user.id, details="Enabled #league-rules synchronization")
            _save_rules_data(data)
            ok, detail = await _sync_rules_channel(data)
            if not ok:
                data["sync_enabled"] = False
                _save_rules_data(data, backup=False)

        try:
            if interaction.message:
                await interaction.message.edit(view=None)
        except Exception:
            pass
        self.stop()

        if ok:
            await interaction.followup.send(
                "✅ " + detail + "\n\n"
                "I did **not** delete the old manually-posted rule messages. Review the bot-managed rulebook first, "
                "then you can remove the old manual copies when you're satisfied.",
                allowed_mentions=AllowedMentions.none(),
            )
        else:
            await interaction.followup.send("❌ Publish failed: " + detail, allowed_mentions=AllowedMentions.none())
        if self.manager:
            await self.manager.refresh_after_change()


class RuleManagerView(nextcord.ui.View):
    """One private, paginated rulebook with controls that act on stable rule IDs."""

    PAGE_SIZE = 25  # Discord select menus allow up to 25 choices.

    def __init__(self, user_id: int, data: dict):
        super().__init__(timeout=900)
        self.user_id = int(user_id)
        self.page = 0
        self.selected_id = None
        self.text_page = 0
        self.message = None
        self.content = ""
        self.embed = None
        self._render(data)

    async def interaction_check(self, interaction: nextcord.Interaction) -> bool:
        if await _rules_private_interaction(interaction, self.user_id):
            return True
        await interaction.response.send_message("⛔ This private rule manager is not available to you.")
        return False

    def _button(self, label, callback, *, row, style=None, disabled=False):
        button = nextcord.ui.Button(
            label=label, row=row, style=style or nextcord.ButtonStyle.secondary,
            disabled=disabled,
        )
        button.callback = callback
        self.add_item(button)

    def _select_rule(self, rule_id):
        self.selected_id = str(rule_id) if rule_id is not None else None
        self.text_page = 0

    def _render(self, data: dict):
        self.clear_items()
        self.embed = None
        header = "🔧 **WURD Rule Management — Admin role only (DM)**"
        if data.get("_load_error"):
            self.content = header + "\n\n❌ Rules data is unavailable. No changes can be made."
            self._button("Refresh", self._refresh, row=0)
            return

        active = _active_rules(data)
        last_page = max(0, (len(active) - 1) // self.PAGE_SIZE)
        self.page = min(max(0, self.page), last_page)
        selected = _rule_by_id(data, self.selected_id) if self.selected_id is not None else None

        if selected is None:
            missing = self.selected_id is not None
            self._select_rule(None)
            start = self.page * self.PAGE_SIZE
            visible = active[start:start + self.PAGE_SIZE]
            lines = [header, ""]
            if missing:
                lines += ["That rule is no longer active. Select another rule.", ""]
            if visible:
                lines.append(f"📘 **Active rules {start + 1}–{start + len(visible)} of {len(active)}**")
                rule_lines = [
                    f"**{rule['number']}.** {_rule_clip(str(rule.get('title') or 'Untitled Rule'), 100)}"
                    for rule in visible
                ]
                tail = [
                    "", "Choose a rule below to read its full wording and edit or delete/archive it.",
                    "", "**Typed shortcuts**", _rules_management_commands(),
                ]
                # Up to 25 full titles in the dropdown; shorten list labels only
                # when needed to stay below Discord's 2,000-unit message limit.
                if _rule_utf16_length("\n".join(lines + rule_lines + tail)) > 1950:
                    budget = 1950 - _rule_utf16_length("\n".join(lines + tail)) - len(rule_lines)
                    cap = max(1, budget // len(rule_lines))
                    rule_lines = [_rule_clip(line, cap) for line in rule_lines]
                lines += rule_lines + tail
            else:
                lines += ["No active rules. Choose Add New Rule to create one.",
                          "", "**Typed shortcuts**", _rules_management_commands()]
            self.content = "\n".join(lines)

            if visible:
                # Use short option values mapped to the stable IDs of this exact page.
                # A later renumbering cannot redirect an edit to a different rule.
                ids = [str(rule["id"]) for rule in visible]
                options = [
                    nextcord.SelectOption(
                        label=_rule_clip(f"{rule['number']}. {rule.get('title') or 'Untitled Rule'}", 100),
                        value=str(i),
                    ) for i, rule in enumerate(visible)
                ]
                select = nextcord.ui.Select(placeholder="Select a rule to view or edit", options=options, row=0)

                async def selected_option(interaction):
                    self._select_rule(ids[int(select.values[0])])
                    await self._show(interaction)

                select.callback = selected_option
                self.add_item(select)
                self._button("Previous Page", self._previous_page, row=1, disabled=self.page == 0)
                self._button("Next Page", self._next_page, row=1, disabled=self.page == last_page)
                self._button("View All Rules", self._browse_all, row=1)

            self._button("Refresh", self._refresh, row=1)
            self._button("Add New Rule", self._add, row=2, style=nextcord.ButtonStyle.green)
            if data.get("sync_enabled", False):
                self._button("Sync #league-rules", self._sync, row=2, style=nextcord.ButtonStyle.blurple)
            else:
                self._button("Publish Rulebook", self._publish, row=2, style=nextcord.ButtonStyle.blurple)
            return

        rid = str(selected["id"])
        displayed_snapshot = _rule_snapshot(selected)
        pos = next(i for i, rule in enumerate(active) if str(rule["id"]) == rid)
        self.page = pos // self.PAGE_SIZE
        pages = _rule_text_pages(str(selected.get("content") or "(No rule text.)"), 3800)
        self.text_page = min(max(0, self.text_page), len(pages) - 1)
        title = _rule_clip(f"Rule {selected['number']} — {selected.get('title') or 'Untitled Rule'}", 250)
        self.content = header
        self.embed = nextcord.Embed(title=title, description=pages[self.text_page])
        footer = f"Rule {pos + 1} of {len(active)}"
        if len(pages) > 1:
            footer += f" • Text page {self.text_page + 1} of {len(pages)}"
        self.embed.set_footer(text=footer)

        # Capture this rule's immutable identifier in the button callbacks.
        async def edit_selected(interaction):
            current = _load_rules_data()
            rule = _rule_by_id(current, rid)
            if rule is None:
                await interaction.response.send_message("❌ That rule is no longer available. Refresh the rule manager.")
                return
            if _rule_snapshot(rule) != displayed_snapshot:
                await interaction.response.send_message("⚠️ This rule changed since you viewed it. Review the refreshed wording and click Edit Rule again.")
                await self.refresh_after_change(rule_id=rid)
                return
            if not _rule_edit_form_fits(rule):
                await interaction.response.send_message(_RULE_EDIT_TOO_LONG)
                return
            await interaction.response.send_modal(RuleEditModal(self.user_id, rule, manager=self))

        async def archive_selected(interaction):
            current = _load_rules_data()
            rule = _rule_by_id(current, rid)
            if rule is None:
                await interaction.response.send_message("❌ That rule is no longer available. Refresh the rule manager.")
                return
            if _rule_snapshot(rule) != displayed_snapshot:
                await interaction.response.send_message("⚠️ This rule changed since you viewed it. Review the refreshed wording before archiving.")
                await self.refresh_after_change(rule_id=rid)
                return
            await interaction.response.send_message(
                _rule_archive_prompt(rule),
                view=RuleDeleteConfirmView(self.user_id, rid, rule=rule, manager=self),
                allowed_mentions=AllowedMentions.none(),
            )

        async def insert_after_selected(interaction):
            current = _load_rules_data()
            rule = _rule_by_id(current, rid)
            if rule is None:
                await interaction.response.send_message("❌ That rule is no longer active. Refresh the rule manager.")
                return
            if _rule_snapshot(rule) != displayed_snapshot:
                await interaction.response.send_message("⚠️ This rule changed since you viewed it. Review the refreshed rule and click Insert Rule After This again.")
                await self.refresh_after_change(rule_id=rid)
                return
            await interaction.response.send_modal(RuleAddModal(self.user_id, manager=self, after_rule=rule))

        if not _rule_edit_form_fits(selected):
            self.content += "\n⚠️ " + _RULE_EDIT_TOO_LONG
        self._button("Edit Rule", edit_selected, row=0, style=nextcord.ButtonStyle.blurple,
                     disabled=not _rule_edit_form_fits(selected))
        self._button("Delete/Archive Rule", archive_selected, row=0, style=nextcord.ButtonStyle.red)
        self._button("Insert Rule After This", insert_after_selected, row=0, style=nextcord.ButtonStyle.green)
        self._button("Previous Rule", self._previous_rule, row=1, disabled=pos == 0)
        self._button("Next Rule", self._next_rule, row=1, disabled=pos == len(active) - 1)
        self._button("Back to Rules", self._back, row=1)
        self._button("Refresh", self._refresh, row=1)
        if len(pages) > 1:
            self._button("Previous Text Page", self._previous_text, row=2, disabled=self.text_page == 0)
            self._button("Next Text Page", self._next_text, row=2, disabled=self.text_page == len(pages) - 1)

    async def _show(self, interaction):
        self._render(_load_rules_data())
        await interaction.response.defer()
        try:
            await interaction.message.edit(
                content=self.content, embed=self.embed, view=self, allowed_mentions=AllowedMentions.none()
            )
        except Exception as exc:
            logger.warning("Could not update WURD rule manager: %s", exc)
            await interaction.followup.send("❌ Could not update the menu. DM !rules manage to reopen it.",
                                            allowed_mentions=AllowedMentions.none())

    async def _previous_page(self, interaction):
        self.page -= 1
        await self._show(interaction)

    async def _next_page(self, interaction):
        self.page += 1
        await self._show(interaction)

    async def _browse_all(self, interaction):
        data = _load_rules_data()
        active = _active_rules(data)
        self._select_rule(active[0]["id"] if active else None)
        await self._show(interaction)

    async def _move_rule(self, interaction, step: int):
        data = _load_rules_data()
        active = _active_rules(data)
        ids = [str(rule["id"]) for rule in active]
        if self.selected_id in ids:
            pos = ids.index(self.selected_id)
            self._select_rule(ids[min(max(0, pos + step), len(ids) - 1)])
        # If deleted concurrently, _render shows the latest list instead.
        await self._show(interaction)

    async def _previous_rule(self, interaction):
        await self._move_rule(interaction, -1)

    async def _next_rule(self, interaction):
        await self._move_rule(interaction, 1)

    async def _back(self, interaction):
        self._select_rule(None)
        await self._show(interaction)

    async def _refresh(self, interaction):
        await self._show(interaction)

    async def _previous_text(self, interaction):
        self.text_page -= 1
        await self._show(interaction)

    async def _next_text(self, interaction):
        self.text_page += 1
        await self._show(interaction)

    async def _add(self, interaction):
        if _load_rules_data().get("_load_error"):
            await interaction.response.send_message("❌ Rules data is unavailable. Nothing was changed.")
            return
        await interaction.response.send_modal(RuleAddModal(self.user_id, manager=self))

    async def _publish(self, interaction):
        data = _load_rules_data()
        if data.get("_load_error") or data.get("sync_enabled", False):
            await self._show(interaction)
            return
        await interaction.response.send_message(
            _RULE_PUBLISH_PROMPT,
            view=RulePublishConfirmView(self.user_id, manager=self),
            allowed_mentions=AllowedMentions.none(),
        )

    async def _sync(self, interaction):
        await interaction.response.defer()
        async with RULES_LOCK:
            data = _load_rules_data()
            if data.get("_load_error"):
                ok, detail = False, "Rules data is unavailable. Nothing was changed."
            elif not data.get("sync_enabled", False):
                ok, detail = False, "Publish the rulebook first."
            else:
                ok, detail = await _sync_rules_channel(data)
        await interaction.followup.send(("✅ " if ok else "❌ ") + detail, allowed_mentions=AllowedMentions.none())
        await self.refresh_after_change()

    async def refresh_after_change(self, *, rule_id=None, show_list=False):
        """Keep the same DM message current after a successful form/confirmation."""
        if not self.message or self.is_finished() or not await _rules_admin_user(self.user_id):
            return
        try:
            if show_list:
                self._select_rule(None)
            elif rule_id is not None:
                self._select_rule(rule_id)
            self._render(_load_rules_data())
            await self.message.edit(
                content=self.content, embed=self.embed, view=self, allowed_mentions=AllowedMentions.none()
            )
        except Exception as exc:
            logger.warning("Could not refresh WURD rule manager: %s", exc)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except Exception:
                pass


async def _open_rule_manager(target, user_id: int, data: dict):
    view = RuleManagerView(user_id, data)
    view.message = await target.send(
        view.content, embed=view.embed, view=view, allowed_mentions=AllowedMentions.none()
    )


class RuleManagerLauncher(nextcord.ui.View):
    """Direct shortcut on the private !admin / !help message."""

    def __init__(self, user_id: int):
        super().__init__(timeout=900)
        self.user_id = int(user_id)

    @nextcord.ui.button(label="Open Rule Manager", emoji="📘", style=nextcord.ButtonStyle.blurple)
    async def open_rules(self, button: nextcord.ui.Button, interaction: nextcord.Interaction):
        if not await _rules_private_interaction(interaction, self.user_id):
            await interaction.response.send_message("⛔ This private rule manager is not available to you.")
            return
        await interaction.response.defer()
        await _open_rule_manager(interaction.user, self.user_id, _load_rules_data())


@bot.command(name="rules")
async def rules_command(ctx, *, query: str = ""):
    query = (query or "").strip()
    data = _load_rules_data()
    if data.get("_load_error"):
        await ctx.send("❌ WURD rules data is not available right now.", allowed_mentions=AllowedMentions.none())
        return

    is_rules_admin = await _rules_admin_user(ctx.author.id)
    parts = query.split(maxsplit=1)
    action = parts[0].casefold() if parts else ""
    argument = parts[1].strip() if len(parts) > 1 else ""
    management_actions = {"manage", "add", "edit", "delete", "publish", "sync"}

    # The public rulebook stays read-only. Admin DMs open the interactive rule list.
    if not query:
        if ctx.guild is None and is_rules_admin:
            await _open_rule_manager(ctx, ctx.author.id, data)
        else:
            await _send_rules_chunks(ctx, _rules_index_text(data, include_admin=False))
        return

    if action in management_actions:
        if not is_rules_admin:
            await ctx.send(
                "I couldn't find that rule. Type `!rules` to see the rule list.",
                allowed_mentions=AllowedMentions.none(),
            )
            return

        # Commissioner management is private. If typed publicly, say nothing in
        # the channel and DM the reminder the user requested.
        if ctx.guild is not None:
            try:
                await ctx.author.send(
                    f"🔒 Rule management is private. DM me `!rules {query}`.",
                    allowed_mentions=AllowedMentions.none(),
                )
            except Exception as e:
                logger.warning("Could not DM private rules-management reminder to %s: %s", ctx.author.id, e)
            return

        if action == "manage":
            await _open_rule_manager(ctx, ctx.author.id, data)
            return

        if action == "add":
            await ctx.send(
                "➕ **Add a WURD rule**\nClick the button below to open the private rule form.",
                view=RuleAddView(ctx.author.id),
                allowed_mentions=AllowedMentions.none(),
            )
            return

        if action == "edit":
            if not argument:
                await ctx.send("Usage: `!rules edit <number or topic>`\nExample: `!rules edit 6`")
                return
            rule, matches = _resolve_rule(data, argument)
            if rule is None:
                if matches:
                    choices = ", ".join(f"{r['number']}. {r['title']}" for r in matches)
                    await ctx.send(f"I found multiple possible rules: {choices}\nTry the rule number.")
                else:
                    await ctx.send("❌ I couldn't find that active rule. Type `!rules` to see the list.")
                return
            await ctx.send(
                f"✏️ **Edit Rule {rule['number']} — {rule['title']}**\n"
                "Click below to open the current rule in a private form.",
                view=RuleEditView(ctx.author.id, rule["id"], rule["number"], rule["title"]),
                allowed_mentions=AllowedMentions.none(),
            )
            return

        if action == "delete":
            if not argument:
                await ctx.send("Usage: `!rules delete <number or topic>`\nExample: `!rules delete 6`")
                return
            rule, matches = _resolve_rule(data, argument)
            if rule is None:
                if matches:
                    choices = ", ".join(f"{r['number']}. {r['title']}" for r in matches)
                    await ctx.send(f"I found multiple possible rules: {choices}\nTry the rule number.")
                else:
                    await ctx.send("❌ I couldn't find that active rule. Type `!rules` to see the list.")
                return
            await ctx.send(
                _rule_archive_prompt(rule),
                view=RuleDeleteConfirmView(ctx.author.id, rule["id"], rule=rule),
                allowed_mentions=AllowedMentions.none(),
            )
            return

        if action == "publish":
            if data.get("sync_enabled", False):
                await ctx.send(
                    "✅ Bot-managed #league-rules syncing is already enabled. Use `!rules sync` to force a refresh."
                )
                return
            await ctx.send(
                _RULE_PUBLISH_PROMPT,
                view=RulePublishConfirmView(ctx.author.id),
                allowed_mentions=AllowedMentions.none(),
            )
            return

        if action == "sync":
            async with RULES_LOCK:
                data = _load_rules_data()
                if data.get("_load_error"):
                    await ctx.send("Rules data is unavailable. Nothing was synced.")
                    return
                if not data.get("sync_enabled", False):
                    await ctx.send("Sync is not enabled yet. Use `!rules publish` first.")
                    return
                ok, detail = await _sync_rules_channel(data)
            await ctx.send(("✅ " if ok else "❌ ") + detail, allowed_mentions=AllowedMentions.none())
            return

    # Normal public/DM rule lookup.
    rule, matches = _resolve_rule(data, query)
    if rule:
        await _send_rules_chunks(ctx, _rule_lookup_text(rule))
        return

    if matches:
        suggestions = "\n".join(f"• `{r['number']}` — {r['title']}" for r in matches)
        await ctx.send(
            "I found more than one possible rule. Try one of these:\n" + suggestions,
            allowed_mentions=AllowedMentions.none(),
        )
    else:
        await ctx.send(
            "❌ I couldn't find that rule. Type `!rules` to see the numbered rule list.",
            allowed_mentions=AllowedMentions.none(),
        )


def nicknames_to_users_file():
    """
    Scan the whole guild and write wurd24users.csv with user-controlled teams.
    Exact "starts-with" match against NFL_Teams.csv entries (title case kept).
    Writes to the project directory (next to this .py).
    """
    guild = bot.get_guild(GUILD_ID)
    if guild is None:
        logger.error(f"Guild {GUILD_ID} not found. Not writing wurd24users.csv.")
        return

    # resolve output to project directory
    base_dir = Path(__file__).resolve().parent
    out_path = base_dir / "wurd24users.csv"

    # load canonical team names exactly as in NFL_Teams.csv (title case preserved)
    try:
        with open(base_dir / 'NFL_Teams.csv', 'r', encoding='utf-8') as f:
            teams_exact = [ln.strip() for ln in f if ln.strip()]
    except FileNotFoundError:
        logger.error(f"NFL_Teams.csv not found at {base_dir}.")
        return

    # precompute (UPPER, ORIGINAL) for quick startswith checks
    lookup = [(t.upper(), t) for t in teams_exact]

    taken_original_case = set()

    for m in guild.members:
        if getattr(m, "bot", False):
            continue
        disp = (m.display_name or m.name or "").strip()
        disp_up = disp.upper()
        for up, original in lookup:
            # exact “starts with team name”
            if disp_up.startswith(up):
                taken_original_case.add(original)
                break

    # write result
    try:
        with open(out_path, 'w', encoding='utf-8', newline='') as f:
            for t in sorted(taken_original_case):
                f.write(t + '\n')
        logger.info(f"wurd24users.csv updated with {len(taken_original_case)} team(s) at {out_path}")
    except Exception as e:
        logger.error(f"Failed writing {out_path}: {e}")



@bot.command(name='bot_permissions')
@_maintainer_only(server_only=True)
async def bot_permissions(ctx):
    bot_member = ctx.guild.get_member(bot.user.id)  # Get the bot's member object
    permissions = bot_member.guild_permissions  # Get the bot's permissions in the guild

    # Format and display permissions as a list
    permissions_list = [perm for perm, value in permissions if value]
    await ctx.send(f"Bot's Guild Permissions: {', '.join(permissions_list)}")

@bot.command(name='bot_channel_permissions')
@_maintainer_only(server_only=True)
async def bot_channel_permissions(ctx):
    permissions = ctx.channel.permissions_for(ctx.guild.me)  # Get bot's permissions in the current channel

    # Format and display permissions as a list
    permissions_list = [perm for perm, value in permissions if value]
    await ctx.send(f"Bot's Permissions in #{ctx.channel.name}: {', '.join(permissions_list)}")
    logger.info(f"bot_permissions command invoked by {ctx.author} (ID: {ctx.author.id}).")

async def get_available_teams_output():
    try:
        with open('wurd24users.csv', 'r') as f:
            listed_teams = {line.strip() for line in f if line.strip()}
    except FileNotFoundError:
        return "wurd24users.csv file not found. Please update teams first."

    missing_teams = set(nfl_teams.keys()) - listed_teams
    if not missing_teams:
        return "No available teams. All teams are taken!"

    # Group ALL available teams by division.
    division_groups = {}
    for team in missing_teams:
        division = nfl_teams[team]
        division_groups.setdefault(division, []).append(team)

    # Show every division that has at least one available team.
    output_lines = [
        f"🏈 **Available Teams ({len(missing_teams)})**",
        ""
    ]

    for division in sorted(division_groups.keys()):
        output_lines.append(f"**{division}**")
        for team in sorted(division_groups[division]):
            output_lines.append(f"- {team}")
        output_lines.append("")

    return "\n".join(output_lines).rstrip()


@bot.command(name='available_teams', aliases=['teams_available'])
async def available_teams(ctx):
    nicknames_to_users_file()  # Call function to save users with matching team names.
    teams_message = await get_available_teams_output()
    # Use split_message to avoid hitting Discord's 2000 character limit
    for chunk in split_message(teams_message):
        await ctx.send(chunk)

@bot.command(name="playtime")
async def playtime_cmd(ctx, *, availability: str = ""):
    """
    Usage (anywhere or in DM):
      !playtime I work M-F 9AM - 5PM and weekends I'm available anytime

    - Strips mentions automatically.
    - Saves your text.
    - Updates the matchup forum(s) you’re in to show both players’ availability.
    """
    try:
        clean = sanitize_playtime_text(availability)
        if not clean:
            await ctx.reply("Please include a short note after `!playtime` (e.g., `!playtime Weeknights after 7pm, weekends open`).")
            return

        # persist
        set_playtime(ctx.author.id, clean)

        # acknowledge privately unless they said it in a matchup channel
        ack = f"Saved your playtime:\n> {clean}"
        try:
            await ctx.author.send(ack)
            # If they invoked in-guild, give a tiny heads-up
            if ctx.guild:
                await ctx.reply("Got it — I DM’d you a confirmation and updated your matchup forum(s).", mention_author=False)
        except Exception:
            # fallback to replying in place if we can’t DM
            await ctx.reply(ack, allowed_mentions=AllowedMentions.none())

        # update any relevant matchup channels for this user
        updated = await _update_user_matchup_boards(ctx.author)
        if updated == 0 and ctx.guild:
            # If invoked in a specific matchup channel, try to update that one at least.
            try:
                if ctx.channel and isinstance(ctx.channel, nextcord.TextChannel):
                    await _ensure_or_update_availability_board(ctx.channel)
            except Exception:
                pass

    except Exception as e:
        logger.error(f"!playtime failed: {e}")
        try:
            await ctx.reply("Sorry — couldn’t save your playtime just now.")
        except Exception:
            pass

@bot.command()
@_maintainer_only()
async def test_gotw(ctx):
    print("[CMD] Running GOTW test...")
    await select_games_of_the_week()
    await ctx.send("GOTW test complete (check logs)")

@bot.command(name="send")
async def send_lobby_command(ctx, *, message: str = ""):
    """DM relay for WURD commissioners/admins and previously authorized users."""
    if ctx.guild is not None:
        return
    member = await _wurd_member(ctx.author.id)
    roles = {role.name for role in getattr(member, "roles", [])}
    if ctx.author.id not in AUTHORIZED_USERS and not roles.intersection(
        {ADMIN_ROLE_NAME, COMMISSIONER_ROLE_NAME}
    ):
        return
    message = message.strip()
    if not message:
        await ctx.send("❌ Please include a message after !send.")
        return
    guild = bot.get_guild(GUILD_ID)
    lobby_channel = get_lobby_talk_channel(guild) if guild else None
    if not lobby_channel:
        await ctx.send("❌ Lobby channel not found.")
        return
    try:
        await lobby_channel.send(message, allowed_mentions=AllowedMentions.none())
        await ctx.send("✅ Sent to #lobby-talk.")
    except Exception as exc:
        logger.warning("!send relay failed: %s", exc)
        await ctx.send("❌ Could not relay the message.")


def commissioner_admin_or_authorized():
    async def predicate(ctx: commands.Context) -> bool:
        try:
            if int(ctx.author.id) in AUTHORIZED_USERS:
                return True
        except Exception:
            pass

        if ctx.guild is None:
            guild = bot.get_guild(GUILD_ID)
            member = guild.get_member(ctx.author.id) if guild else None
        else:
            member = ctx.author

        if member is None:
            return False
        return any(r.name in {ADMIN_ROLE_NAME, COMMISSIONER_ROLE_NAME} for r in member.roles)
    return commands.check(predicate)


# ===============================
# COMMISSIONER NEW-MEMBER WELCOME
# ===============================
WELCOME_RECORDS_FILE = "data/wurd_member_join_records.json"
_welcome_lock = asyncio.Lock()


def _load_welcome_records() -> dict:
    try:
        with open(WELCOME_RECORDS_FILE, "r", encoding="utf-8") as f:
            records = json.load(f)
            if not isinstance(records, dict):
                raise ValueError("Welcome records must be a JSON object")
            return records
    except FileNotFoundError:
        return {}


def _save_welcome_records(records: dict) -> None:
    os.makedirs(os.path.dirname(WELCOME_RECORDS_FILE), exist_ok=True)
    temp_path = WELCOME_RECORDS_FILE + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
    os.replace(temp_path, WELCOME_RECORDS_FILE)


@bot.command(name="welcome")
@commissioner_admin_or_authorized()
async def welcome_member(ctx, member: nextcord.Member = None):
    """Welcome one tagged owner from #lobby-talk and record their joining week."""
    if ctx.guild is None or ctx.guild.id != GUILD_ID or ctx.channel.name != "lobby-talk":
        await ctx.send("Use `!welcome @member` in WURD's **#lobby-talk** channel.")
        return

    if member is None or member.bot or member.id == ctx.author.id:
        await ctx.send("Please mention one new league member: `!welcome @member`.")
        return

    team = extract_team_from_nick(member.display_name)
    if not team:
        await ctx.send(
            f"I couldn't identify a team from {member.mention}'s nickname. "
            "Assign their WURD team nickname first, then retry.",
            allowed_mentions=AllowedMentions.none(),
        )
        return

    week = _load_week_state().get("week")
    try:
        week = int(week)
    except (TypeError, ValueError):
        week = 0
    if week not in {*range(1, 24), -4, -3, -2, -1} or week == 22:
        await ctx.send("I can't verify the current Madden week. No announcement was posted.")
        return

    recruits = nextcord.utils.get(ctx.guild.text_channels, name="new-recruits")
    if recruits is None:
        await ctx.send("I couldn't find #new-recruits. No announcement was posted.")
        return

    # Persist each step so retries after temporary Discord failures don't repost a record.
    async with _welcome_lock:
        try:
            records = _load_welcome_records()
        except Exception as exc:
            logger.error("!welcome could not load member records: %s", exc)
            await ctx.send("I couldn't read the joining records. No announcement was posted.")
            return

        key = str(member.id)
        existing = records.get(key)
        if existing and existing.get("completed"):
            await ctx.send(
                f"{member.display_name} already has a joining record "
                f"({_advance_week_label(existing.get('week'))}). No duplicate posted."
            )
            return

        if existing:
            # Preserve the original joining date/week on retries.
            record = existing
        else:
            now_az = datetime.now(pytz.timezone("US/Arizona"))
            record = {
                "user_id": member.id,
                "nickname_at_join": member.display_name,
                "team": team,
                "week": week,
                "joined_at_az": now_az.isoformat(),
                "commissioner_id": ctx.author.id,
                "recruits_message_id": None,
                "lobby_message_id": None,
                "completed": False,
            }

        record_team = str(record["team"]).title()
        record_week = _advance_week_label(record["week"])
        joined_date = datetime.fromisoformat(record["joined_at_az"]).strftime("%B %d, %Y")
        record_text = (
            "📋 **NEW MEMBER JOINING RECORD**\n\n"
            f"👤 **Member:** {member.mention}\n"
            f"🏈 **Team:** {record_team}\n"
            f"📅 **Joined:** {joined_date}\n"
            f"🏆 **Joined League:** {record_week}\n"
            f"✅ **Welcomed by:** <@{record['commissioner_id']}>\n\n"
            "*Official WURD recruitment record.*"
        )
        welcome_text = (
            "🏈 **WELCOME TO WURD CHAMPIONSHIP!** 🏆\n\n"
            "@everyone\n\n"
            f"Everybody welcome {member.mention}, our newest **{record_team}** owner!\n\n"
            f"Glad to have you joining us in **{record_week}**!\n\n"
            "👋 WURD family, show our newest member some love and say what's up!\n\n"
            "🎮 Good luck this season, and let's have some fun!"
        )

        try:
            if not record.get("recruits_message_id"):
                msg = await recruits.send(
                    record_text,
                    allowed_mentions=AllowedMentions(users=True, roles=False, everyone=False),
                )
                record["recruits_message_id"] = msg.id
                records[key] = record
                _save_welcome_records(records)

            if not record.get("lobby_message_id"):
                msg = await ctx.channel.send(
                    welcome_text,
                    allowed_mentions=AllowedMentions(users=True, roles=False, everyone=True),
                )
                record["lobby_message_id"] = msg.id
                records[key] = record
                _save_welcome_records(records)

            record["completed"] = True
            records[key] = record
            _save_welcome_records(records)

        except (nextcord.Forbidden, nextcord.HTTPException, OSError) as exc:
            logger.exception("!welcome failed for %s: %s", member.id, exc)
            await ctx.send(
                "⚠️ The welcome didn't fully finish. Check bot permissions and "
                "retry the same command; completed steps won't be reposted."
            )
            return

        try:
            await ctx.message.delete()  # Requires Manage Messages; don't fail the welcome if denied.
        except (nextcord.Forbidden, nextcord.HTTPException):
            logger.info("!welcome command message could not be deleted in #%s", ctx.channel.name)


@bot.command(name="nocomm", aliases=["nocommunication", "no_comm"])
@commissioner_admin_or_authorized()
async def no_communication_command(ctx, *, search: str = ""):
    """Commissioner/admin current-season no-communication history."""
    data = _load_no_comm_history()
    incidents = [x for x in data.get("incidents", []) if isinstance(x, dict)]

    term = (search or "").strip().lower()
    if term:
        incidents = [
            x for x in incidents
            if term in str(x.get("display_name", "")).lower()
            or term in str(x.get("team", "")).lower()
            or term in str(x.get("opponent_team", "")).lower()
        ]

    if not incidents:
        suffix = f" matching **{search.strip()}**" if term else ""
        return await ctx.send(
            f"✅ No no-communication incidents recorded this season{suffix}."
        )

    # Group by user so repeat problems stand out while retaining week/opponent details.
    grouped = defaultdict(list)
    for item in incidents:
        grouped[(int(item.get("user_id", 0)), str(item.get("display_name", "Unknown")), str(item.get("team", "UNKNOWN")))].append(item)

    lines = ["📋 **WURD NO-COMMUNICATION HISTORY — CURRENT SEASON**", ""]
    for (uid, display, team), rows in sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0][1].lower())):
        rows.sort(key=lambda x: int(x.get("week", 999)))
        lines.append(f"**{display} — {team}** — {len(rows)} time{'s' if len(rows) != 1 else ''}")
        for item in rows:
            lines.append(
                f"• {_no_comm_week_label(int(item.get('week', 0)))} vs **{item.get('opponent_team', 'UNKNOWN')}**"
            )
        lines.append("")

    lines.append("*CPU games are not counted. AP matchups are skipped. History resets for the next season.*")

    for chunk in split_message("\n".join(lines)):
        await ctx.send(chunk, allowed_mentions=AllowedMentions.none())


@bot.command(name="seed_week")
@_maintainer_only()
async def seed_week(ctx, week: int):
    global _current_week, _current_pairs, _current_matchups
    _current_week = week
    _current_pairs = []
    _current_matchups = {}
    _save_week_state(
        week,
        [],
        pre_sent=False,
        advance_time=None
    )
    await ctx.reply(f"Seeded week_state.json → WEEK {week} (no matchups).")

# Guided playoff setup is staged separately from the live week until advance.
PLAYOFF_COUNTS = {19: 6, 20: 4, 21: 2, 23: 1}
PLAYOFF_PENDING_FILE = "data/playoff_pending.json"
_playoff_advance_lock = asyncio.Lock()


def _playoff_conference(team):
    return str(nfl_teams.get(team.title(), "")).upper()[:3]


def _validate_playoff_pairs(week, pairs):
    if len(pairs) != PLAYOFF_COUNTS[week]:
        raise ValueError(f"Expected {PLAYOFF_COUNTS[week]} matchups.")
    used = set()
    counts = {"AFC": 0, "NFC": 0}
    for a, b in pairs:
        ca, cb = _playoff_conference(a), _playoff_conference(b)
        if ca not in counts or cb not in counts:
            raise ValueError(f"Unknown team: {a} or {b}.")
        if a == b or a in used or b in used:
            raise ValueError("A team cannot appear twice.")
        if (week == 23 and ca == cb) or (week != 23 and ca != cb):
            raise ValueError("Incorrect conference matchup.")
        used.update((a, b))
        counts[ca] += 1
    if week != 23 and any(n != PLAYOFF_COUNTS[week] // 2 for n in counts.values()):
        raise ValueError("Enter an equal number of AFC and NFC games.")


def _load_playoff_pending():
    try:
        with open(PLAYOFF_PENDING_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _stage_playoffs(week, pairs):
    _validate_playoff_pairs(week, pairs)
    tmp = PLAYOFF_PENDING_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"week": week, "pairs": pairs, "base_week": _current_week}, f, indent=2)
    os.replace(tmp, PLAYOFF_PENDING_FILE)


def _playoff_admin(uid):
    guild = bot.get_guild(GUILD_ID)
    member = guild.get_member(uid) if guild else None
    return uid in AUTHORIZED_USERS or bool(member and any(r.name == ADMIN_ROLE_NAME for r in member.roles))


def _playoff_instructions(week):
    return (f"✅ {_advance_week_label(week)} matchups saved. No live channels changed.\n"
            f"After advancing in Madden, DM the bot: **`week {week}`**")


class PlayoffSeedView(nextcord.ui.View):
    def __init__(self, uid):
        super().__init__(timeout=900)
        self.uid = uid
        self.week = None
        self.pairs = []
        self.selected = [None, None]
        self.message = None
        self.base_week = _current_week
        self.pending_at_start = _load_playoff_pending()
        self.render()

    async def interaction_check(self, interaction):
        if interaction.user.id == self.uid and _playoff_admin(self.uid):
            return True
        await interaction.response.send_message("This setup belongs to another admin.", ephemeral=True)
        return False

    def content(self):
        if self.week is None:
            return "🏈 **WURD Playoff Setup** — Select the round."
        lines = [f"🏈 **{_advance_week_label(self.week)} — Week {self.week}**"]
        lines.extend(f"{i+1}. {a.title()} vs {b.title()}" for i, (a,b) in enumerate(self.pairs))
        if len(self.pairs) < PLAYOFF_COUNTS[self.week]:
            conf = "AFC" if len(self.pairs) < PLAYOFF_COUNTS[self.week] / 2 else "NFC"
            lines.append(f"\nGame {len(self.pairs)+1}/{PLAYOFF_COUNTS[self.week]} — " + ("AFC vs NFC" if self.week == 23 else conf))
        else:
            lines.append("\nReview all matchups, then confirm. Use Back to correct a game.")
        return "\n".join(lines)

    def render(self):
        self.clear_items()
        if self.week is None:
            menu = nextcord.ui.Select(placeholder="Choose playoff round", options=[nextcord.SelectOption(label=f"Week {w} — {_advance_week_label(w)}", value=str(w)) for w in PLAYOFF_COUNTS])
            async def choose(interaction):
                self.week = int(menu.values[0]); self.render()
                await interaction.response.edit_message(content=self.content(), view=self)
            menu.callback = choose
            self.add_item(menu)
        elif len(self.pairs) < PLAYOFF_COUNTS[self.week]:
            used = {t for pair in self.pairs for t in pair}
            conf = "AFC" if len(self.pairs) < PLAYOFF_COUNTS[self.week] / 2 else "NFC"
            for side in range(2):
                conference = ("AFC" if side == 0 else "NFC") if self.week == 23 else conf
                options = [nextcord.SelectOption(label=t.title(), value=t.upper(), default=t.upper()==self.selected[side]) for t in sorted(nfl_teams) if _playoff_conference(t) == conference and t.upper() not in used and t.upper() != self.selected[1-side]]
                menu = nextcord.ui.Select(placeholder="Away team" if side == 0 else "Home team", options=options, row=side)
                async def choose(interaction, side=side, menu=menu):
                    self.selected[side] = menu.values[0]; self.render()
                    await interaction.response.edit_message(content=self.content(), view=self)
                menu.callback = choose
                self.add_item(menu)
            self.button("Add matchup", self.add_game, disabled=not all(self.selected), row=2)
        else:
            self.button("Confirm matchups", self.confirm, row=2)
        if self.week is not None:
            self.button("Back", self.back, row=2)
        self.button("Cancel", self.cancel, row=2)

    def button(self, label, callback, disabled=False, row=2):
        btn = nextcord.ui.Button(label=label, disabled=disabled, row=row, style=nextcord.ButtonStyle.green if label.startswith(("Add", "Confirm")) else nextcord.ButtonStyle.secondary)
        btn.callback = callback
        self.add_item(btn)

    async def add_game(self, interaction):
        if all(self.selected) and self.selected[0] != self.selected[1]:
            self.pairs.append(tuple(self.selected)); self.selected = [None, None]
        self.render()
        await interaction.response.edit_message(content=self.content(), view=self)

    async def back(self, interaction):
        if self.pairs:
            self.pairs.pop()
        else:
            self.week = None
        self.selected = [None, None]; self.render()
        await interaction.response.edit_message(content=self.content(), view=self)

    async def confirm(self, interaction):
        try:
            if _playoff_advance_lock.locked() or _current_week != self.base_week or _load_playoff_pending() != self.pending_at_start:
                raise ValueError("League or pending setup changed. Start !seed_advance again.")
            _stage_playoffs(self.week, self.pairs)
        except (ValueError, OSError) as e:
            await interaction.response.send_message(f"❌ {e}", ephemeral=True)
            return
        self.stop()
        await interaction.response.edit_message(content=self.content()+"\n\n"+_playoff_instructions(self.week), view=None)

    async def cancel(self, interaction):
        self.stop()
        await interaction.response.edit_message(content="Setup cancelled. No changes saved.", view=None)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(content="Playoff setup expired. Type !seed_advance to restart.", view=None)
            except nextcord.HTTPException:
                pass


@bot.command(name="seed_advance")
async def seed_advance(ctx, *, block: str = ""):
    if not _playoff_admin(ctx.author.id):
        return await ctx.reply("Admin access required.")
    if not block.strip():
        view = PlayoffSeedView(ctx.author.id)
        view.message = await ctx.send(view.content(), view=view)
        return
    wk, pairs, mapping = _parse_advance_block(block)
    if not wk or not pairs:
        return await ctx.reply("Couldn’t parse a week + matchups. Type !seed_advance for guided setup.")
    if wk in PLAYOFF_COUNTS:
        try:
            if _playoff_advance_lock.locked():
                raise ValueError("A playoff advance is in progress.")
            _stage_playoffs(wk, pairs)
        except (ValueError, OSError) as e:
            return await ctx.reply(f"❌ {e}")
        return await ctx.reply(_playoff_instructions(wk))
    # Legacy non-playoff seeding directly changes live state (maintenance only).
    # Guided playoff staging above remains a regular commissioner/admin duty.
    if not _is_bot_maintainer(ctx.author.id) or (
        ctx.guild is not None and ctx.guild.id != GUILD_ID
    ):
        return await ctx.reply("Manual non-playoff seeding is restricted to the bot maintainer.")
    global _current_week, _current_pairs, _current_matchups
    _current_week, _current_pairs, _current_matchups = wk, pairs, mapping
    _save_week_state(wk, pairs, pre_sent=False, advance_time=datetime.now(pytz.utc).isoformat())
    build_week_cache_from_current_state()
    await ctx.reply(f"Seeded WEEK {wk} with {len(pairs)} matchups. No messages posted.")


def is_exact_word(msg_text, word):
    """
    Checks if msg_text exactly matches the specified word.

    Parameters:
    - msg_text (str): The input string to be checked.
    - word (str): The target word to match exactly.

    Returns:
    - bool: True if msg_text is exactly word (case-insensitive), False otherwise.
    """
    # Validate inputs
    if not isinstance(msg_text, str):
        raise TypeError("msg_text must be a string.")
    if not isinstance(word, str):
        raise TypeError("word must be a string.")
    if not word:
        raise ValueError("word must not be an empty string.")

    # Define the regex pattern for exact match
    # Using re.escape to handle any special regex characters in word
    pattern = r'^' + re.escape(word) + r'$'

    # Perform the match using re.fullmatch for exact matching
    match = re.fullmatch(pattern, msg_text, re.IGNORECASE)

    return bool(match)


# ===== BOT.LOG READER =====

LOG_BACKUP_GLOB = "bot.log*"       # we'll read bot.log, bot.log.1, ... (in modified-time order)

# Gate: only Admin role or AUTHORIZED_USERS can use the log reader
def _is_authorized(member) -> bool:
    if any(r.name == ADMIN_ROLE_NAME for r in getattr(member, "roles", [])):
        return True
    try:
        return int(member.id) in AUTHORIZED_USERS
    except Exception:
        return False

# Parse one cohesive entry that looks like:
# Phoenix Time: 09-23-25 06:52 PM
# Channel: lobby-talk (or "Direct Message")
# Username: Foo | ID: 123
# User Message: text...
#
# We detect entries by the "Phoenix Time:" line and collect the following 3 lines.
PT_LINE = "Phoenix Time:"
CH_LINE = "Channel:"
UN_LINE = "Username:"
UM_LINE = "User Message:"

def _iter_log_entries(lines: list[str]):
    """Yield dicts with datetime, forum, username, user_id, message. Tolerant to missing parts."""
    entry = {}
    expect_block = False
    tz_az = pytz.timezone('US/Arizona')

    for raw in lines:
        line = raw.rstrip("\n")
        if line.startswith(PT_LINE):
            # Start new entry
            # Example: "Phoenix Time: 09-23-25 06:52 PM"
            entry = {}
            expect_block = True
            try:
                stamp = line.split(":", 1)[1].strip()
                dt = datetime.strptime(stamp, "%m-%d-%y %I:%M %p")
                entry["dt"] = tz_az.localize(dt)
            except Exception:
                entry["dt"] = None

        elif expect_block and line.startswith(CH_LINE):
            entry["forum"] = line.split(":", 1)[1].strip()

        elif expect_block and line.startswith(UN_LINE):
            # "Username: Name | ID: 123"
            try:
                payload = line.split(":", 1)[1].strip()
                if " | ID:" in payload:
                    uname, uid = payload.split(" | ID:", 1)
                    entry["username"] = uname.strip()
                    entry["user_id"] = uid.strip()
                else:
                    entry["username"] = payload
                    entry["user_id"] = ""
            except Exception:
                entry["username"] = ""
                entry["user_id"] = ""

        elif expect_block and line.startswith(UM_LINE):
            entry["message"] = line.split(":", 1)[1].strip()
            # Emit on message line (our block ends here in your logger)
            yield entry
            entry = {}
            expect_block = False

    # no trailing yield; block closes only when we see User Message

def _read_recent_log_lines(days_back: int) -> list[str]:
    """Read bot.log and its backups newest->oldest; return lines within days_back window."""
    files = sorted(
        glob.glob(LOG_BACKUP_GLOB),
        key=lambda p: os.path.getmtime(p),
        reverse=True
    )

    lines_kept = []
    # Read newest first; we’ll still filter by date after parsing
    for path in files:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines_kept.extend(f.readlines())
        except Exception:
            continue
    # We return raw lines; time filtering happens after parsing so we don’t miss multi-line blocks
    return lines_kept

def _group_entries(entries):
    """Group into OrderedDict[date_str][forum] -> list[entry]. date_str in AZ local."""
    tz_az = pytz.timezone('US/Arizona')
    by_date = defaultdict(lambda: defaultdict(list))
    for e in entries:
        dt = e.get("dt")
        if not dt:
            continue
        d = dt.astimezone(tz_az).date()
        date_key = d.strftime("%Y-%m-%d (%a)")
        forum = e.get("forum") or "Unknown"
        by_date[date_key][forum].append(e)
    # Sorted by date ascending
    ordered = OrderedDict(sorted(by_date.items(), key=lambda kv: kv[0]))
    # Sort each forum’s entries by time
    for date_key in ordered:
        for forum in ordered[date_key]:
            ordered[date_key][forum].sort(key=lambda e: e["dt"])
    return ordered

def _sanitize_message(msg: str) -> str:
    """
    Remove Discord embeds by breaking URLs.
    Example: 'https://twitch.tv/foo' -> '<https://twitch.tv/foo>'
    (wrapped in angle brackets disables embedding)
    """
    if not msg:
        return msg
    # Wrap all http/https URLs in < >
    return re.sub(r'(https?://\S+)', r'<\1>', msg)

def _render_day_all_forums(grouped, the_date: str):
    """
    Render ALL forums for a specific date (YYYY-MM-DD), excluding 'Direct Message'.
    Sections:
      # Date header
      ## Forum name — N messages
         - HH:MM AM/PM — user: message
    """
    tz_az = pytz.timezone('US/Arizona')
    date_key_prefix = the_date.strip()  # our grouped keys look like "YYYY-MM-DD (Dow)"

    # Find the matching date key
    day_forums = None
    for date_key, forum_map in grouped.items():
        if date_key.startswith(date_key_prefix):
            day_forums = forum_map
            break

    if day_forums is None:
        return f"No messages found on {the_date}."

    # Build output: sort forums by message count desc, then name asc
    forums = []
    for forum, items in day_forums.items():
        if forum.lower() == "direct message":
            continue
        forums.append((forum, items))
    if not forums:
        return f"No server-channel messages on {the_date}."

    forums.sort(key=lambda x: (-len(x[1]), x[0]))

    lines = [f"__**{the_date}**__"]
    for forum, items in forums:
        # items should already be time-sorted by _group_entries
        lines.append(f"**{forum}** — {len(items)} message(s)")
        for e in items:
            t = e["dt"].astimezone(tz_az).strftime("%I:%M %p").lstrip("0")
            user = e.get("username", "")
            msg = _sanitize_message((e.get("message") or "").strip()) or "(no content)"
            lines.append(f"- **{t}** — {user}: {msg}")
        lines.append("")  # blank line between forums

    return "\n".join(lines).rstrip()

# ---- Forum filtering / rendering helpers ----

DEFAULT_LOG_LOOKBACK_DAYS = int(os.getenv("LOG_LOOKBACK_DAYS", "14"))
DEFAULT_FORUM_LIMIT = int(os.getenv("LOGS_FORUM_DEFAULT_LIMIT", "100"))

def _normalize_forum_name(s: str) -> str:
    if not s:
        return ""
    s = s.strip().lower()
    s = s.replace("_", "-").replace(" ", "-")
    # collapse duplicate hyphens
    s = re.sub(r"-{2,}", "-", s)
    return s

def _entries_for_forum(entries: list, forum_query: str):
    """
    Return (filtered_entries, canonical_forum_name or forum_query)
    Matches exact normalized name first; otherwise substring match on normalized names.
    """
    qn = _normalize_forum_name(forum_query)
    if not qn:
        return [], forum_query

    # Build map: forum_name -> [entries...]
    by_forum = {}
    for e in entries:
        f = e.get("forum") or ""
        by_forum.setdefault(f, []).append(e)

    # Score forums for best match
    scored = []  # (score, forum_name)
    for forum_name in by_forum.keys():
        fn = _normalize_forum_name(forum_name)
        score = 0
        if fn == qn:
            score = 3
        elif fn.startswith(qn):
            score = 2
        elif qn in fn:
            score = 1
        if score:
            scored.append((score, forum_name))

    if not scored:
        return [], forum_query

    # Pick best score, tie-break by shorter name
    best_score = max(s for s, _ in scored)
    candidates = [name for s, name in scored if s == best_score]
    candidates.sort(key=len)
    chosen = candidates[0]

    return by_forum.get(chosen, []), chosen

def _render_forum(entries: list, forum_query: str, limit: int = DEFAULT_FORUM_LIMIT, only_date: str | None = None) -> str:
    """
    entries: list from _iter_log_entries (each has dt, forum, username, message)
    forum_query: name or partial (e.g., 'bills-panthers')
    limit: last N messages across the lookback window
    only_date: optional 'YYYY-MM-DD' to restrict to that day (AZ time)
    """
    tz_az = pytz.timezone('US/Arizona')

    # Filter to forum
    f_entries, canonical = _entries_for_forum(entries, forum_query)
    if not f_entries:
        return f"No messages found for forum '{forum_query}' in the last {DEFAULT_LOG_LOOKBACK_DAYS} day(s)."

    # Optional date filter
    if only_date:
        def same_day(e):
            if not e.get("dt"): return False
            return e["dt"].astimezone(tz_az).strftime("%Y-%m-%d") == only_date
        f_entries = [e for e in f_entries if same_day(e)]

        if not f_entries:
            return f"No messages found for **{canonical}** on {only_date}."

    # Sort by time, take the last `limit`
    f_entries.sort(key=lambda e: e.get("dt") or datetime.min.replace(tzinfo=tz_az))
    if limit and limit > 0:
        f_entries = f_entries[-limit:]

    # Group by date for nice headings
    by_date = defaultdict(list)
    for e in f_entries:
        dkey = e["dt"].astimezone(tz_az).date().strftime("%Y-%m-%d (%a)") if e.get("dt") else "Unknown Date"
        by_date[dkey].append(e)

    # Build output
    lines = [f"__**Forum:**__ **{canonical}** — {len(f_entries)} message(s)"]
    if only_date:
        lines[0] += f" on {only_date}"
    lines.append("")  # blank

    for dkey in sorted(by_date.keys()):
        lines.append(f"**{dkey}**")
        for e in by_date[dkey]:
            t = e["dt"].astimezone(tz_az).strftime("%I:%M %p").lstrip("0") if e.get("dt") else "??:??"
            user = e.get("username", "")
            msg = _sanitize_message((e.get("message") or "").strip()) or "(no content)"
            lines.append(f"- **{t}** — {user}: {msg}")
        lines.append("")

    return "\n".join(lines).rstrip()

def _render_user(
    entries: list,
    user_query: str,
    limit: int = DEFAULT_FORUM_LIMIT,
    only_date: str | None = None
) -> str:
    """
    Render log lines filtered by username / ID fragment across ALL forums.

    - user_query can be part of the username (e.g., 'panthers') or a full ID.
    - Looks only within DEFAULT_LOG_LOOKBACK_DAYS worth of log files.
    """
    tz_az = pytz.timezone('US/Arizona')
    q = (user_query or "").strip().lower()
    if not q:
        return "No user query provided."

    filtered = []

    for e in entries:
        dt = e.get("dt")

        # Optional date filter (YYYY-MM-DD in AZ time)
        if only_date:
            if not dt:
                continue
            if dt.astimezone(tz_az).strftime("%Y-%m-%d") != only_date:
                continue

        uname = (e.get("username") or "").strip()
        uid_raw = str(e.get("user_id") or "").strip()

        # Match if query is in username or equals the numeric ID
        if q in uname.lower() or q == uid_raw.lower():
            filtered.append(e)

    if not filtered:
        msg = f"No messages found for user '{user_query}'"
        if only_date:
            msg += f" on {only_date}"
        msg += f" in the last {DEFAULT_LOG_LOOKBACK_DAYS} day(s)."
        return msg

    # Sort by time and limit to last N
    filtered.sort(key=lambda e: e.get("dt") or datetime.min.replace(tzinfo=tz_az))
    if limit and limit > 0:
        filtered = filtered[-limit:]

    # Group by date for neat output
    by_date = defaultdict(list)
    for e in filtered:
        if e.get("dt"):
            dkey = e["dt"].astimezone(tz_az).date().strftime("%Y-%m-%d (%a)")
        else:
            dkey = "Unknown Date"
        by_date[dkey].append(e)

    lines = [f"__**User filter:**__ `{user_query}` — {len(filtered)} message(s)"]
    if only_date:
        lines[0] += f" on {only_date}"
    lines.append("")

    for dkey in sorted(by_date.keys()):
        lines.append(f"**{dkey}**")
        for e in by_date[dkey]:
            dt = e.get("dt")
            t = dt.astimezone(tz_az).strftime("%I:%M %p").lstrip("0") if dt else "??:??"
            forum = e.get("forum") or "Unknown"
            uname = (e.get("username") or "").strip()
            msg = _sanitize_message((e.get("message") or "").strip()) or "(no content)"
            lines.append(f"- **{t}** — #{forum} — {uname}: {msg}")
        lines.append("")

    return "\n".join(lines).rstrip()

def get_lobby_talk_channel(guild):
    return nextcord.utils.get(guild.text_channels, name="lobby-talk")

@bot.command(name="logs")
async def logs_cmd(ctx, *, rest: str = ""):
    """
    View logs by date, forum, or user.

    Usage:
      • !logs date=YYYY-MM-DD [here]
      • !logs forum=bills-panthers [limit=100] [date=YYYY-MM-DD] [here]
      • !logs bills-panthers            # shorthand for forum=
      • !logs bills-panthers here
      • !logs forum="bills panthers"    # spaces ok if quoted
      • !logs user=panthers [limit=50] [date=YYYY-MM-DD] [here]

    Notes:
      - Replies by DM unless you add 'here'.
      - Looks back DEFAULT_LOG_LOOKBACK_DAYS across bot.log files.
      - Limit defaults to DEFAULT_FORUM_LIMIT (env overridable).
    """

    author = ctx.author
    text = (rest or "").strip()

    # detect and strip the 'here' flag (so it doesn't pollute forum/user names)
    want_here = bool(re.search(r'\bhere\b', text, flags=re.IGNORECASE))
    if want_here:
        text = re.sub(r'\bhere\b', '', text, flags=re.IGNORECASE).strip()

    # --- parse args ---
    m_date = re.search(r'date\s*=\s*(\d{4}-\d{2}-\d{2})', text, flags=re.IGNORECASE)
    m_forum = re.search(r'forum\s*=\s*("?)(.+?)\1($|\s)', text, flags=re.IGNORECASE)  # supports forum="bills panthers"
    m_limit = re.search(r'limit\s*=\s*(\d{1,4})', text, flags=re.IGNORECASE)
    m_user = re.search(r'user\s*=\s*("?)(.+?)\1($|\s)', text, flags=re.IGNORECASE)

    only_date = m_date.group(1) if m_date else None
    limit = int(m_limit.group(1)) if m_limit else DEFAULT_FORUM_LIMIT

    forum_query = None
    user_query = None

    if m_forum:
        forum_query = m_forum.group(2).strip()
    elif m_user:
        user_query = m_user.group(2).strip()
    else:
        # if user typed a bare token and NOT a pure date usage, treat it as forum shorthand
        # (e.g., "!logs bills-panthers")
        if text and not re.search(r'\bdate\s*=', text, flags=re.IGNORECASE):
            forum_query = text.strip()

    # --- auth check for all logs ---
    if not _is_authorized(author):
        try:
            await author.send("Sorry, you’re not authorized to use the log reader.")
        except:
            if ctx.guild:
                await ctx.reply("Sorry, you’re not authorized to use the log reader.")
        return

    # --- acknowledge if in-guild and not forcing 'here' ---
    if ctx.guild and not want_here:
        try:
            await ctx.reply("I’m sending the log info to your DMs…")
        except:
            pass

    # --- read logs once ---
    raw_lines = _read_recent_log_lines(DEFAULT_LOG_LOOKBACK_DAYS)
    entries = list(_iter_log_entries(raw_lines))

    chunks = []

    if forum_query:
        # Forum mode
        header = f"**bot.log — forum: {forum_query}**"
        if only_date:
            header += f" — {only_date}"
        body = _render_forum(entries, forum_query=forum_query, limit=limit, only_date=only_date)
        chunks = [header] + split_message(body)

    elif user_query:
        # User mode
        header = f"**bot.log — user: {user_query}**"
        if only_date:
            header += f" — {only_date}"
        body = _render_user(entries, user_query=user_query, limit=limit, only_date=only_date)
        chunks = [header] + split_message(body)

    else:
        # Date mode (original behavior)
        if not only_date:
            usage = (
                "Usage:\n"
                "  `!logs date=YYYY-MM-DD`\n"
                "OR\n"
                "  `!logs forum=NAME [limit=N] [date=YYYY-MM-DD]`\n"
                "OR\n"
                "  `!logs user=NAME [limit=N] [date=YYYY-MM-DD]`"
            )
            try:
                if ctx.guild and not want_here:
                    await author.send(usage)
                else:
                    await ctx.reply(usage)
            except:
                pass
            return

        grouped = _group_entries([e for e in entries if e.get("dt")])
        header = f"**bot.log — {only_date} — all forums**"
        body = _render_day_all_forums(grouped, the_date=only_date)
        chunks = [header] + split_message(body)

    # --- deliver (DM first unless 'here') ---
    delivered = False
    if not want_here:
        try:
            for c in chunks:
                await author.send(c)
            delivered = True
        except Exception as dm_err:
            logger.warning(f"!logs DM failed; falling back to channel: {dm_err}")

    if not delivered:
        try:
            for c in chunks:
                await ctx.reply(c)
            if not want_here:
                await ctx.reply("*(Heads-up: I couldn’t DM you. Check Privacy Settings → Allow DMs from server members.)*")
        except Exception as ch_err:
            logger.error(f"!logs delivery failed in channel as well: {ch_err}")

# ===== END BOT.LOG READER =====


MADDEN_UPLOADS_DIR = os.getenv(
    "MADDEN_UPLOADS_DIR",
    "/home/pi/projects/madden_flask_app/uploads"
)


def get_latest_league_id():
    latest_path = os.path.join(MADDEN_UPLOADS_DIR, "_latest.json")

    try:
        with open(latest_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        league = str(data.get("league") or "").strip()
        if league:
            return league

    except Exception as e:
        logger.warning(f"Could not read latest league from {latest_path}: {e}")

    return DEFAULT_LEAGUE_ID


def get_power_rankings_file():
    league_id = get_latest_league_id()
    return os.path.join(
        MADDEN_UPLOADS_DIR,
        league_id,
        "power_rankings.json"
    )


def load_power_rankings():
    path = get_power_rankings_file()

    if not os.path.exists(path):
        logger.warning(f"Power rankings file not found: {path}")
        return None

    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.warning(f"Failed to load power rankings from {path}: {e}")
        return None


def format_power_rankings_message(data):
    rankings = data.get("rankings", [])
    if not rankings:
        return None

    week = data.get("week") or "Unknown Week"
    week_label = week.replace("week_", "Week ").replace("pre_", "Preseason Week ")

    lines = [
        f"🏈 **WURD Power Rankings — {week_label} Top 10**",
        "",
        "*For fun only. Official Madden standings still control playoff position.*",
        ""
    ]

    for r in rankings[:10]:
        rank = r.get("rank")
        team = r.get("team", "Unknown")
        user = r.get("user", "Unknown")
        record = r.get("record", "0-0")
        ovr = r.get("ovr", "—")
        to_diff = r.get("to_diff_pretty", "0")
        pf_rank = r.get("pf_rank", "—")
        pa_rank = r.get("pa_rank", "—")
        off_rank = r.get("off_total_rank", "—")
        def_rank = r.get("def_total_rank", "—")

        lines.append(
            f"**{rank}. {team}** ({user}) — {record} | "
            f"OVR {ovr} | TO {to_diff} | PF #{pf_rank} | PA #{pa_rank} | "
            f"OFF #{off_rank} | DEF #{def_rank}"
        )

    lines.append("")
    lines.append("Keep winning and you’ll move up.")

    return "\n".join(lines)


async def post_power_rankings(channel):
    data = load_power_rankings()
    if not data:
        await channel.send("⚠️ Power rankings file not found yet.")
        return

    message = format_power_rankings_message(data)
    if not message:
        await channel.send("⚠️ Power rankings are empty right now.")
        return

    await channel.send(message)


DISCORD_MEMBERS_FILE = "/home/pi/projects/discord_members.json"

async def sync_discord_members_to_json(bot):
    guild = bot.get_guild(GUILD_ID)

    if guild is None:
        print("⚠️ Could not find WURD guild. Discord members not synced.")
        return

    members = {
        str(m.id): {
            "nickname": m.display_name,
            "username": str(m),
            "bot": m.bot,
            "roles": [role.name for role in m.roles if role.name != "@everyone"],
            "joined_at": m.joined_at.isoformat() if m.joined_at else None,
            "avatar_url": str(m.display_avatar.url) if m.display_avatar else None,
        }
        for m in guild.members
        if not m.bot
    }

    with open(DISCORD_MEMBERS_FILE, "w", encoding="utf-8") as f:
        json.dump(members, f, indent=2)

    print(f"✅ Synced {len(members)} Discord members to {DISCORD_MEMBERS_FILE}")

# Separate champion-only archive: do not add departed users to the live member file.
CHAMPION_HISTORY_DIR = os.getenv("CHAMPION_HISTORY_DIR", "/home/pi/projects/madden_flask_app")
CHAMPION_NAMES_FILE = os.path.join(CHAMPION_HISTORY_DIR, "wurd_champion_names.json")
_champion_names_lock = asyncio.Lock()


def _champion_identity_name(value):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or value.isdecimal() or re.fullmatch(r"<@!?\d+>", value):
        return ""
    if value.casefold().startswith(("deleted user", "deleted_user", "unknown user")):
        return ""
    return value


def _champion_history_ids():
    ids = {}
    for path in sorted(glob.glob(os.path.join(CHAMPION_HISTORY_DIR, "wurd_champions_m*.json"))):
        if not re.fullmatch(r"wurd_champions_m\d+\.json", os.path.basename(path)):
            continue
        with open(path, encoding="utf-8") as file:
            rows = json.load(file)
        if not isinstance(rows, list):
            raise ValueError(f"Invalid champion history: {path}")
        for row in rows:
            uid = str(row.get("id") or row.get("discord_id") or "").strip()
            if re.fullmatch(r"\d{16,22}", uid):
                name = next((_champion_identity_name(row.get(k)) for k in
                             ("historical_name", "name", "alias", "handle")
                             if _champion_identity_name(row.get(k))), "")
                if uid not in ids or not ids[uid]:
                    ids[uid] = name
    return ids


def _read_champion_archive():
    try:
        with open(CHAMPION_NAMES_FILE, encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Champion archive must be a JSON object")
    return data


def _champion_entry(archive, uid):
    entry = archive.get(uid, {})
    if isinstance(entry, str):
        return {"historical_name": entry}
    if not isinstance(entry, dict):
        raise ValueError(f"Malformed archive entry for {uid}")
    return dict(entry)


def _write_champion_archive(data):
    # Atomic replacement avoids partial JSON on the website.
    path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=CHAMPION_HISTORY_DIR,
                                         prefix=".champion_names_", delete=False) as file:
            path = file.name
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        # Allow Flask running under its normal service account to read the archive.
        os.chmod(path, 0o644)
        os.replace(path, CHAMPION_NAMES_FILE)
    finally:
        if path and os.path.exists(path):
            os.unlink(path)


async def refresh_champion_names():
    async with _champion_names_lock:
        ids = _champion_history_ids()
        if not ids:
            return [], [], 0
        archive = _read_champion_archive()
        original = dict(archive)
        guild = bot.get_guild(GUILD_ID)
        resolved, unresolved = [], []
        for uid, record_name in ids.items():
            entry = _champion_entry(archive, uid)
            user = guild.get_member(int(uid)) if guild else None
            if user is None:
                try:
                    user = await bot.fetch_user(int(uid))
                except (nextcord.NotFound, nextcord.Forbidden, nextcord.HTTPException) as exc:
                    logger.info("Champion lookup %s unavailable (%s)", uid, type(exc).__name__)
                except Exception as exc:
                    logger.warning("Champion lookup %s failed (%s)", uid, type(exc).__name__)
            username = _champion_identity_name(getattr(user, "name", None))
            display = _champion_identity_name(getattr(user, "display_name", None))
            if not getattr(user, "bot", False) and username:
                entry["username"] = username
                if display:
                    entry["display_name"] = display
            if not _champion_identity_name(entry.get("historical_name")):
                initial_name = record_name or _champion_identity_name(entry.get("username"))
                if initial_name:
                    entry["historical_name"] = initial_name
            known = (_champion_identity_name(entry.get("manual_name"))
                     or _champion_identity_name(entry.get("historical_name"))
                     or _champion_identity_name(entry.get("username")))
            if known:
                archive[uid] = entry
                resolved.append((uid, known))
            else:
                unresolved.append(uid)
        if archive != original:
            if _read_champion_archive() != original:
                raise RuntimeError("Champion archive changed during refresh; retry")
            _write_champion_archive(archive)
        logger.info("Champion archive: %s known, %s unresolved", len(resolved), len(unresolved))
        return resolved, unresolved, len(ids)


async def champion_names_loop():
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            await refresh_champion_names()
        except Exception:
            logger.exception("Champion name archive refresh failed; previous archive retained")
        await asyncio.sleep(21600)  # Refresh every six hours.


@bot.command(name="champion_sync")
@_maintainer_only(dm_only=True)
async def champion_sync_command(ctx):
    try:
        known, missing, total = await refresh_champion_names()
    except Exception:
        logger.exception("Manual champion sync failed")
        await ctx.send("Champion sync failed. Check the bot log; existing names were retained.")
        return
    lines = [f"Champion identities: {len(known)}/{total} known."]
    lines.extend(f"{uid}: {name}" for uid, name in known)
    lines.extend(f"{uid}: not yet recovered" for uid in missing)
    for chunk in split_message("\n".join(lines)):
        await ctx.send(chunk, allowed_mentions=AllowedMentions.none())


@bot.command(name="champion_name")
@_maintainer_only(dm_only=True)
async def champion_name_command(ctx, uid: str, *, name: str):
    name = _champion_identity_name(name)
    if not name or len(name) > 100:
        await ctx.send("Provide a recognizable name, up to 100 characters.")
        return
    try:
        async with _champion_names_lock:
            if uid not in _champion_history_ids():
                await ctx.send("This Discord ID is not listed in the WURD championship history.")
                return
            archive = _read_champion_archive()
            entry = _champion_entry(archive, uid)
            entry["manual_name"] = name
            archive[uid] = entry
            _write_champion_archive(archive)
    except Exception:
        logger.exception("Champion name correction failed")
        await ctx.send("Name correction failed; check the bot log.")
        return
    await ctx.send(f"Saved champion name: {name}", allowed_mentions=AllowedMentions.none())


def detect_stream_platform(url: str) -> str:
    u = (url or "").lower()

    if "twitch.tv" in u:
        return "twitch"

    if "youtube.com" in u or "youtu.be" in u:
        return "youtube"

    return "unknown"


def extract_streamer_name_from_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    last = url.split("/")[-1]
    return last.replace("@", "").lower()


def load_streamers_json() -> list:
    try:
        if not os.path.exists(STREAMERS_JSON_PATH):
            return []

        with open(STREAMERS_JSON_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)

        return data if isinstance(data, list) else []

    except Exception as e:
        logger.warning(f"[STREAMERS] Failed to load streamers.json: {e}")
        return []


def save_streamers_json(streamers: list) -> None:
    try:
        os.makedirs(os.path.dirname(STREAMERS_JSON_PATH), exist_ok=True)

        tmp = STREAMERS_JSON_PATH + ".tmp"

        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(streamers, f, indent=2)

        os.replace(tmp, STREAMERS_JSON_PATH)

    except Exception as e:
        logger.warning(f"[STREAMERS] Failed to save streamers.json: {e}")


def update_streamers_json_from_message(msg, url: str) -> bool:
    platform = detect_stream_platform(url)

    if platform == "unknown":
        return False

    streamer_name = extract_streamer_name_from_url(url)
    team = extract_team_from_nick(getattr(msg.author, "display_name", "") or "")

    if not team:
        logger.warning(
            f"[STREAMERS] Could not detect team for {msg.author.display_name}"
        )
        return False

    streamers = load_streamers_json()

    new_entry = {
        "discord_id": str(msg.author.id),
        "name": streamer_name,
        "team": team,
        "platform": platform,
        "url": url
    }

    for existing in streamers:
        same_discord_user = str(existing.get("discord_id", "")) == str(msg.author.id)
        same_url = existing.get("url", "").rstrip("/").lower() == url.rstrip("/").lower()
        same_name_platform = (
            existing.get("name", "").lower() == streamer_name.lower()
            and existing.get("platform", "").lower() == platform.lower()
        )

        if same_discord_user or same_url or same_name_platform:
            existing.update(new_entry)
            save_streamers_json(streamers)
            logger.info(f"[STREAMERS] Updated {streamer_name} → {team}")
            return True

    streamers.append(new_entry)
    save_streamers_json(streamers)

    logger.info(f"[STREAMERS] Added {streamer_name} → {team}")
    return True


# ===============================
# PUBLIC WURD LEAGUE COMMANDS
# ===============================

# Friendly personality lines are intentionally selected from fixed text.
# League facts always come from the real WURD/Madden data files.
WURD_COMMAND_PERSONALITY = {
    "advance": [
        "If the games finish early, you know the deal — WURD might keep it moving. 🏈",
        "Handle business before the clock does. 😏",
        "The advance waits for nobody... well, almost nobody. 😂",
    ],
    "coin_heads": [
        "The coin has spoken. Don't blame me. 😂",
        "That's a YES. WURD has ruled. 😎",
        "Heads it is. Make it happen. 🏈",
    ],
    "coin_tails": [
        "That's a NO. Take it up with the coin. 😏",
        "Tails says nope. I just work here. 😂",
        "The WURD coin shut that down. ❌",
    ],
    "power": [
        "Don't like your ranking? Win. 😎",
        "Keep winning and the numbers will take care of themselves. 🏈",
        "Rankings are for fun. Bragging rights are very real. 😏",
    ],
    "leaders": [
        "Somebody better slow these dudes down. 😏",
        "The stat sheet doesn't lie. 🏆",
        "These are the names everybody is chasing right now. 🔥",
    ],
    "stream": [
        "Lights. Camera. Madden. 🎥",
        "If you're going live, give the league something to watch. 🍿",
        "Broadcast it. Let everybody see what happened. 😏",
    ],
    "time": [
        "No timezone excuses now. 😂",
        "WURD time check complete. ⏰",
        "Arizona still refuses to play the daylight-saving game. 😎",
    ],
}


def _wurd_line(category: str) -> str:
    choices = WURD_COMMAND_PERSONALITY.get(category) or []
    return random.choice(choices) if choices else ""


def _safe_int(value, default=None):
    try:
        if value is None or str(value).strip() == "":
            return default
        return int(float(value))
    except Exception:
        return default


def _safe_float(value, default=None):
    try:
        if value is None or str(value).strip() == "":
            return default
        return float(value)
    except Exception:
        return default


def _first_value(mapping: dict | None, *keys, default=None):
    if not isinstance(mapping, dict):
        return default
    for key in keys:
        if key in mapping and mapping.get(key) not in (None, ""):
            return mapping.get(key)
    return default


def _load_json_quiet(path: str, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _extract_rows(data, *keys) -> list:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if isinstance(value, list):
                return value
    return []


def _latest_upload_context() -> dict:
    """Return latest {league, season, week} from the shared Madden uploads."""
    latest_path = os.path.join(MADDEN_UPLOADS_DIR, "_latest.json")
    latest = _load_json_quiet(latest_path, {}) or {}

    league = str(latest.get("league") or get_latest_league_id() or DEFAULT_LEAGUE_ID)
    season = str(latest.get("season") or "")
    week = str(latest.get("week") or "")

    # Fallback: the current bot state is enough to derive a period name.
    if not week:
        st = _load_week_state()
        try:
            wk = int(st.get("week", 0))
        except Exception:
            wk = 0

        if wk in (-3, -2, -1):
            week = f"pre_{wk + 4}"
        elif wk == -4:
            week = "pre_4"
        elif wk > 0:
            week = f"week_{wk}"

    return {"league": league, "season": season, "week": week}


def get_rookie_stats_season(league_id: str) -> str | None:
    """Find latest uploaded season for this league; avoid a hardcoded season."""
    candidates = []
    latest = _load_json_quiet(os.path.join(MADDEN_UPLOADS_DIR, "_latest.json"), {}) or {}
    if str(latest.get("league", "")) == str(league_id):
        value = str(latest.get("season") or "")
        if re.fullmatch(r"season_\d+", value):
            candidates.append(int(value.split("_")[1]))

    league_path = os.path.join(MADDEN_UPLOADS_DIR, str(league_id))
    try:
        for entry in os.scandir(league_path):
            if entry.is_dir() and re.fullmatch(r"season_\d+", entry.name):
                candidates.append(int(entry.name.split("_")[1]))
    except OSError as exc:
        logger.warning("Unable to inspect rookie season directories: %s", exc)

    return f"season_{max(candidates)}" if candidates else None


def _madden_global_dir(league_id: str) -> str:
    return os.path.join(
        MADDEN_UPLOADS_DIR,
        str(league_id),
        "season_global",
        "week_global",
    )


def _team_query_normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").casefold())


# User-friendly aliases so city names and common abbreviations work even if the
# Companion team_map only stores the franchise nickname.
NFL_TEAM_QUERY_ALIASES = {
    "ari": "cardinals", "arizona": "cardinals", "arizonacardinals": "cardinals",
    "atl": "falcons", "atlanta": "falcons", "atlantafalcons": "falcons",
    "bal": "ravens", "baltimore": "ravens", "baltimoreravens": "ravens",
    "buf": "bills", "buffalo": "bills", "buffalobills": "bills",
    "car": "panthers", "carolina": "panthers", "carolinapanthers": "panthers",
    "chi": "bears", "chicago": "bears", "chicagobears": "bears",
    "cin": "bengals", "cincinnati": "bengals", "cincinnatibengals": "bengals",
    "cle": "browns", "cleveland": "browns", "clevelandbrowns": "browns",
    "dal": "cowboys", "dallas": "cowboys", "dallascowboys": "cowboys",
    "den": "broncos", "denver": "broncos", "denverbroncos": "broncos",
    "det": "lions", "detroit": "lions", "detroitlions": "lions",
    "gb": "packers", "gnb": "packers", "greenbay": "packers", "greenbaypackers": "packers",
    "hou": "texans", "houston": "texans", "houstontexans": "texans",
    "ind": "colts", "indianapolis": "colts", "indianapoliscolts": "colts",
    "jax": "jaguars", "jac": "jaguars", "jacksonville": "jaguars", "jacksonvillejaguars": "jaguars",
    "kc": "chiefs", "kan": "chiefs", "kansascity": "chiefs", "kansascitychiefs": "chiefs",
    "lv": "raiders", "lvr": "raiders", "lasvegas": "raiders", "lasvegasraiders": "raiders",
    "lac": "chargers", "losangeleschargers": "chargers",
    "lar": "rams", "losangelesrams": "rams",
    "mia": "dolphins", "miami": "dolphins", "miamidolphins": "dolphins",
    "min": "vikings", "minnesota": "vikings", "minnesotavikings": "vikings",
    "ne": "patriots", "nwe": "patriots", "newengland": "patriots", "newenglandpatriots": "patriots",
    "no": "saints", "nor": "saints", "neworleans": "saints", "neworleanssaints": "saints",
    "nyg": "giants", "newyorkgiants": "giants",
    "nyj": "jets", "newyorkjets": "jets",
    "phi": "eagles", "philadelphia": "eagles", "philadelphiaeagles": "eagles",
    "pit": "steelers", "pittsburgh": "steelers", "pittsburghsteelers": "steelers",
    "sf": "49ers", "sfo": "49ers", "sanfrancisco": "49ers", "sanfrancisco49ers": "49ers", "niners": "49ers",
    "sea": "seahawks", "seattle": "seahawks", "seattleseahawks": "seahawks",
    "tb": "buccaneers", "tam": "buccaneers", "tampabay": "buccaneers", "tampabaybuccaneers": "buccaneers", "bucs": "buccaneers",
    "ten": "titans", "tennessee": "titans", "tennesseetitans": "titans",
    "was": "commanders", "wsh": "commanders", "washington": "commanders", "washingtoncommanders": "commanders",
}


def _load_team_map_for_league(league_id: str) -> dict:
    path = os.path.join(MADDEN_UPLOADS_DIR, str(league_id), "team_map.json")
    data = _load_json_quiet(path, {}) or {}
    return data if isinstance(data, dict) else {}


def _resolve_team_query(query: str, league_id: str):
    """
    Return (team_id, team_info, display_name) from team_map.json.
    Supports franchise name, city, full name, and common abbreviation.
    """
    raw_key = _team_query_normalize(query)
    if not raw_key:
        return None, None, None

    wanted = NFL_TEAM_QUERY_ALIASES.get(raw_key, raw_key)
    team_map = _load_team_map_for_league(league_id)

    # First pass: exact match against likely team-map fields.
    for team_id, info in team_map.items():
        info = info if isinstance(info, dict) else {}
        candidates = {
            _team_query_normalize(str(_first_value(
                info, "name", "teamName", "nickName", "nickname", default=""
            ))),
            _team_query_normalize(str(_first_value(
                info, "abbr", "teamAbbr", "teamAbbrev", "abbreviation", default=""
            ))),
            _team_query_normalize(str(_first_value(
                info, "city", "cityName", "location", default=""
            ))),
            _team_query_normalize(str(_first_value(
                info, "displayName", "fullName", default=""
            ))),
        }
        candidates.discard("")
        normalized_candidates = {NFL_TEAM_QUERY_ALIASES.get(c, c) for c in candidates}
        if raw_key in candidates or wanted in normalized_candidates or wanted in candidates:
            display = _first_value(info, "name", "teamName", "nickName", "displayName", default=str(query).title())
            return str(team_id), info, str(display)

    # Fallback to /api/teams if team_map is unavailable or incomplete.
    try:
        response = requests.get(f"{API_BASE_URL}/teams", timeout=5)
        response.raise_for_status()
        teams_data = response.json()
        if isinstance(teams_data, list):
            for team in teams_data:
                if not isinstance(team, dict):
                    continue
                fields = [
                    _first_value(team, "name", "teamName", "displayName", default=""),
                    _first_value(team, "abbr", "teamAbbr", "teamAbbrev", default=""),
                ]
                candidate_keys = {_team_query_normalize(str(v)) for v in fields if v}
                normalized_candidates = {NFL_TEAM_QUERY_ALIASES.get(c, c) for c in candidate_keys}
                if raw_key in candidate_keys or wanted in normalized_candidates or wanted in candidate_keys:
                    tid = str(_first_value(team, "teamId", "id", default=""))
                    display = str(_first_value(team, "name", "teamName", "displayName", default=query.title()))
                    return tid or None, team, display
    except Exception as e:
        logger.warning("!team fallback /api/teams lookup failed: %s", e)

    return None, None, None


def _team_owner_name(team_id: str, team_name: str, info: dict, guild) -> str:
    owner = _first_value(
        info,
        "userName", "ownerName", "displayName", "user",
        default=None,
    )
    if owner and str(owner).strip().casefold() not in {"cpu", "none", "unknown"}:
        return str(owner)

    # Discord nicknames are the live source for which WURD member controls a team.
    if guild:
        wanted = _team_query_normalize(team_name)
        for member in guild.members:
            if getattr(member, "bot", False):
                continue
            member_team = extract_team_from_nick(member.display_name or "")
            if member_team and _team_query_normalize(member_team) == wanted:
                return member.display_name

    return "CPU"


def _load_team_standing_row(league_id: str, team_id: str) -> dict:
    base = _madden_global_dir(league_id)

    raw_data = _load_json_quiet(os.path.join(base, "standings.json"), {})
    parsed_data = _load_json_quiet(os.path.join(base, "parsed_standings.json"), {})

    raw_rows = _extract_rows(
        raw_data,
        "teamStandingInfoList", "standings", "teams", "items",
    )
    parsed_rows = _extract_rows(
        parsed_data,
        "standings", "teamStandingInfoList", "teams", "items",
    )

    def match(rows):
        for row in rows:
            if not isinstance(row, dict):
                continue
            tid = str(_first_value(row, "teamId", "id", default=""))
            if tid == str(team_id):
                return row
        return {}

    raw = match(raw_rows)
    parsed = match(parsed_rows)

    # Raw contains the deeper yardage/rank fields; parsed often has cleaner W/L.
    return {**raw, **parsed}


def _load_team_ovr(league_id: str, team_id: str):
    path = os.path.join(_madden_global_dir(league_id), "parsed_league_info.json")
    data = _load_json_quiet(path, {}) or {}
    teams = _extract_rows(data, "leagueTeamInfoList", "teamInfoList", "teams")

    for team in teams:
        if not isinstance(team, dict):
            continue
        tid = str(_first_value(team, "teamId", "id", default=""))
        if tid == str(team_id):
            return _first_value(team, "teamOvr", "teamOverall", "ovr", "overall", default=None)
    return None


def _player_name(row: dict) -> str:
    name = _first_value(row, "playerName", "fullName", "name", default=None)
    if name:
        return str(name)
    first = str(_first_value(row, "firstName", "first_name", default="") or "").strip()
    last = str(_first_value(row, "lastName", "last_name", default="") or "").strip()
    return f"{first} {last}".strip() or "Unknown"


def _load_top_players_for_team(league_id: str, team_id: str, limit: int = 3) -> list[dict]:
    base = _madden_global_dir(league_id)
    roster_path = None
    for name in ("parsed_rosters.json", "rosters.json"):
        candidate = os.path.join(base, name)
        if os.path.exists(candidate):
            roster_path = candidate
            break

    if not roster_path:
        return []

    data = _load_json_quiet(roster_path, [])
    players = _extract_rows(data, "rosterInfoList", "players", "items")

    output = []
    for player in players:
        if not isinstance(player, dict):
            continue
        raw = player.get("_raw") if isinstance(player.get("_raw"), dict) else {}
        pid_team = str(
            _first_value(player, "teamId", "teamID", "team", default="")
            or _first_value(raw, "teamId", "teamID", "team", default="")
        )
        if pid_team != str(team_id):
            continue

        ovr = _first_value(
            player,
            "overallRating", "ovr", "overall", "playerBestOvr", "playerSchemeOvr",
            default=None,
        )
        if ovr is None:
            ovr = _first_value(
                raw,
                "overallRating", "ovr", "overall", "playerBestOvr", "playerSchemeOvr",
                default=0,
            )

        pos = _first_value(player, "position", "pos", default=None)
        if pos is None:
            pos = _first_value(raw, "position", "pos", default="")

        name = _player_name(player)
        if name == "Unknown" and raw:
            name = _player_name(raw)

        output.append({
            "name": name,
            "pos": str(pos or ""),
            "ovr": _safe_int(ovr, 0) or 0,
        })

    output.sort(key=lambda p: p["ovr"], reverse=True)
    return output[:limit]


def _find_power_ranking_for_team(team_id: str, team_name: str):
    data = load_power_rankings()
    if not data:
        return None, False

    rankings = data.get("rankings", []) if isinstance(data, dict) else []
    target_name = _team_query_normalize(team_name)

    for row in rankings:
        if not isinstance(row, dict):
            continue
        if str(row.get("team_id") or "") == str(team_id):
            return row, True
        if _team_query_normalize(str(row.get("team") or "")) == target_name:
            return row, True

    return None, True


def _format_record(row: dict) -> str:
    wins = _safe_int(_first_value(row, "wins", "overallWins", "totalWins", default=0), 0)
    losses = _safe_int(_first_value(row, "losses", "overallLosses", "totalLosses", default=0), 0)
    ties = _safe_int(_first_value(row, "ties", "overallTies", "totalTies", default=0), 0)
    return f"{wins}-{losses}" if not ties else f"{wins}-{losses}-{ties}"


def _rank_text(value) -> str:
    rank = _safe_int(value, None)
    return f"#{rank}" if rank and rank > 0 else "—"


def _team_personality(off_rank, def_rank) -> str:
    off_rank = _safe_int(off_rank, None)
    def_rank = _safe_int(def_rank, None)

    if off_rank and def_rank and off_rank <= 5 and def_rank <= 5:
        return "WURD Bot: *Top-5 on both sides? That's a problem. 😏*"
    if off_rank and def_rank and off_rank <= 5 and def_rank >= 20:
        return "WURD Bot: *They can score. You might want to bring points. 😂*"
    if off_rank and def_rank and def_rank <= 5 and off_rank >= 20:
        return "WURD Bot: *That defense is doing some heavy lifting. 🧱*"
    return random.choice([
        "WURD Bot: *Numbers are nice. Now go prove it on the field. 🏈*",
        "WURD Bot: *Scout them now. Complain later. 😎*",
        "WURD Bot: *There's your scouting report. What you do with it is on you. 😏*",
    ])


def _period_label(period: str) -> str:
    p = str(period or "").strip().lower()
    if p.startswith("pre_"):
        return f"Preseason Week {p.split('_', 1)[1]}"
    if p.startswith("week_"):
        num = _safe_int(p.split("_", 1)[1], None)
        if num == 19:
            return "Wild Card"
        if num == 20:
            return "Divisional Round"
        if num == 21:
            return "Conference Championships"
        if num == 23:
            return "WURD Bowl"
        return f"Week {num}" if num is not None else period
    return period or "Current"


def _load_latest_stat_rows(filename: str, *keys) -> tuple[list, dict]:
    ctx = _latest_upload_context()
    league = ctx.get("league")
    season = ctx.get("season")
    week = ctx.get("week")
    if not all([league, season, week]):
        return [], ctx

    path = os.path.join(MADDEN_UPLOADS_DIR, league, season, week, filename)
    data = _load_json_quiet(path, None)
    return _extract_rows(data, *keys), ctx


def _team_name_from_id(team_id, team_map: dict) -> str:
    info = team_map.get(str(team_id), {}) if isinstance(team_map, dict) else {}
    return str(_first_value(info, "name", "teamName", "displayName", default="Unknown"))


def _leader_entry(rows: list, stat_keys: tuple[str, ...], team_map: dict, label: str):
    best = None
    best_value = None

    for row in rows:
        if not isinstance(row, dict):
            continue
        value = _first_value(row, *stat_keys, default=None)
        number = _safe_float(value, None)
        if number is None:
            continue
        if best is None or number > best_value:
            best = row
            best_value = number

    if best is None:
        return None

    team = _team_name_from_id(_first_value(best, "teamId", "teamID", default=""), team_map)
    name = _player_name(best)

    if isinstance(best_value, float) and not best_value.is_integer():
        pretty_value = f"{best_value:g}"
    else:
        pretty_value = f"{int(best_value):,}"

    return {
        "label": label,
        "name": name,
        "team": team,
        "value": pretty_value,
    }


@bot.command(name="time")
async def time_command(ctx):
    pt_time, az_time, mtn_time, central_time, eastern_time = get_time_zones()

    def fmt(dt, suffix):
        return f"{dt.strftime('%I:%M %p').lstrip('0')} {suffix}"

    message = (
        "🕐 **WURD Time Check**\n\n"
        f"**PT:** {fmt(pt_time, 'PT')}\n"
        f"**AZ:** {fmt(az_time, 'AZ')} ← WURD server time\n"
        f"**MT:** {fmt(mtn_time, 'MT')}\n"
        f"**CT:** {fmt(central_time, 'CT')}\n"
        f"**ET:** {fmt(eastern_time, 'ET')}\n\n"
        f"{_wurd_line('time')}"
    )
    await ctx.send(message, allowed_mentions=AllowedMentions.none())


@bot.command(name="advance")
async def advance_command(ctx):
    info = _load_scheduled_advance_info()
    state = _load_week_state()

    if state.get("week") in PLAYOFF_WEEKS:
        current_week = state["week"]
        deadline = _playoff_deadline(current_week, state)
        lines_out = [
            "🏈 **WURD Advance**",
            f"**Current:** {_advance_week_label(current_week)}",
            f"**Next:** {_advance_week_label(_next_advance_week(current_week))}",
            f"**Game completion deadline:** {_format_advance_date(deadline) if deadline else 'Ask a Commissioner to confirm the round start time'}",
            "Playoff games must be completed within 72 hours. No Force Wins.",
            "**Next advance:** Commissioner-managed.",
        ]
    elif info:
        current_week = info.get("current_week", info.get("week"))
        advance_to = info.get("advance_to_week", _next_advance_week(current_week))
        try:
            advance_dt = _parse_scheduled_advance(info["advance_time_iso"])
            scheduled = _format_advance_date(advance_dt)
        except Exception:
            scheduled = info.get("advance_display") or info.get("status_text") or "Not scheduled yet"

        lines_out = [
            "⏰ **WURD Advance**",
            "",
            f"**Current:** {_advance_week_label(current_week)}",
            f"**Next:** {_advance_week_label(advance_to)}",
            f"**Scheduled:** {scheduled}",
            "",
            _wurd_line("advance"),
        ]
    else:
        current_week = state.get("week", 0)
        lines_out = [
            "⏰ **WURD Advance**",
            "",
            f"**Current:** {_advance_week_label(current_week) if current_week else 'Not loaded yet'}",
            "**Next advance:** I don't have a scheduled advance time yet.",
            "",
            "WURD Bot: *As soon as the commissioners set it, I'll know. 🏈*",
        ]

    await ctx.send("\n".join(lines_out), allowed_mentions=AllowedMentions.none())


@bot.command(name="coinflip")
async def coinflip_command(ctx):
    result = random.choice(("HEADS", "TAILS"))
    if result == "HEADS":
        answer = "YES ✅"
        personality = _wurd_line("coin_heads")
    else:
        answer = "NO ❌"
        personality = _wurd_line("coin_tails")

    await ctx.send(
        "🪙 *WURD Bot flips the coin...*\n\n"
        f"## **{result} — {answer}**\n\n"
        f"{personality}",
        allowed_mentions=AllowedMentions.none(),
    )


@bot.command(name="powerrankings", aliases=["power_rankings", "power"])
async def power_rankings_command(ctx):
    data = load_power_rankings()

    if not data or not data.get("rankings"):
        await ctx.send(
            "🏈 **WURD Power Rankings**\n\n"
            "Not yet. We need some games on the books first. 😏\n"
            "Check back after the season gets rolling.",
            allowed_mentions=AllowedMentions.none(),
        )
        return

    message = format_power_rankings_message(data)
    if not message:
        await ctx.send(
            "🏈 **WURD Power Rankings**\n\n"
            "I don't have enough ranking data yet. Check back after more games are played.",
            allowed_mentions=AllowedMentions.none(),
        )
        return

    await ctx.send(
        f"{message}\n\n*WURD Bot:* {_wurd_line('power')}",
        allowed_mentions=AllowedMentions.none(),
    )


@bot.command(name="team")
async def team_command(ctx, *, team_query: str = ""):
    team_query = (team_query or "").strip()
    if not team_query:
        await ctx.send(
            "🏈 Tell me which team to scout.\n"
            "Example: `!team Bills`, `!team BUF`, or `!team Buffalo`.",
            allowed_mentions=AllowedMentions.none(),
        )
        return

    latest = _latest_upload_context()
    league_id = latest.get("league") or get_latest_league_id()

    team_id, team_info, team_name = _resolve_team_query(team_query, league_id)
    if not team_id:
        await ctx.send(
            f"🤔 I couldn't find a WURD team matching **{team_query}**.\n"
            "Try the team nickname, city, or abbreviation — for example `!team Bills`, `!team Buffalo`, or `!team BUF`.",
            allowed_mentions=AllowedMentions.none(),
        )
        return

    standing = _load_team_standing_row(league_id, team_id)
    ranking_row, rankings_exist = _find_power_ranking_for_team(team_id, team_name)
    top_players = _load_top_players_for_team(league_id, team_id, limit=3)
    guild = ctx.guild or bot.get_guild(GUILD_ID)

    owner = _team_owner_name(team_id, team_name, team_info or {}, guild)
    record = _format_record(standing)

    ovr = _load_team_ovr(league_id, team_id)
    if ovr in (None, "") and ranking_row:
        ovr = ranking_row.get("ovr")
    ovr_text = str(ovr) if ovr not in (None, "") else "—"

    off_rank = _first_value(
        standing,
        "offTotalYdsRank", "offTotalRank", "off_total_rank",
        default=(ranking_row or {}).get("off_total_rank"),
    )
    def_rank = _first_value(
        standing,
        "defTotalYdsRank", "defTotalRank", "def_total_rank",
        default=(ranking_row or {}).get("def_total_rank"),
    )
    pf_rank = _first_value(
        standing,
        "ptsForRank", "pointsForRank", "pfRank", "pf_rank",
        default=(ranking_row or {}).get("pf_rank"),
    )
    pa_rank = _first_value(
        standing,
        "ptsAgainstRank", "pointsAgainstRank", "paRank", "pa_rank",
        default=(ranking_row or {}).get("pa_rank"),
    )
    to_diff = _first_value(
        standing,
        "tODiff", "toDiff", "turnoverDiff", "to_diff",
        default=(ranking_row or {}).get("to_diff"),
    )
    to_num = _safe_int(to_diff, None)
    if to_num is None:
        to_text = "—"
    elif to_num > 0:
        to_text = f"+{to_num}"
    else:
        to_text = str(to_num)

    if ranking_row:
        power_text = f"#{ranking_row.get('rank')}"
    elif rankings_exist:
        power_text = "Outside Top 10"
    else:
        power_text = "Not available yet"

    current_week, matchups = get_current_week_and_matchups()
    opponent = opponent_for_team(team_name, matchups)
    opponent_text = opponent.title() if opponent else "No matchup found"

    out = [
        f"🏈 **{team_name.upper()} — WURD SCOUTING REPORT**",
        "",
        f"**Owner:** {owner}",
        f"**Record:** {record}",
        f"**Team OVR:** {ovr_text}",
        "",
        f"⚔️ **Offense Rank:** {_rank_text(off_rank)}",
        f"🛡️ **Defense Rank:** {_rank_text(def_rank)}",
        f"📈 **Power Ranking:** {power_text}",
        f"🔥 **Points For Rank:** {_rank_text(pf_rank)}",
        f"🧱 **Points Against Rank:** {_rank_text(pa_rank)}",
        f"🔄 **Turnover Differential:** {to_text}",
        "",
        f"**Current Opponent:** {opponent_text}",
    ]

    if top_players:
        out.extend(["", "⭐ **Top Players**"])
        for player in top_players:
            pos = f" {player['pos']}" if player.get("pos") else ""
            out.append(f"• **{player['name']}** —{pos} {player['ovr']} OVR")

    out.extend(["", _team_personality(off_rank, def_rank)])

    await ctx.send("\n".join(out), allowed_mentions=AllowedMentions.none())


@bot.command(name="stream")
async def stream_command(ctx, *, team_query: str = ""):
    streamers = load_streamers_json()

    target = None
    target_team = None

    if team_query.strip():
        latest = _latest_upload_context()
        league_id = latest.get("league") or get_latest_league_id()
        _, _, resolved_name = _resolve_team_query(team_query, league_id)
        target_team = resolved_name

        if resolved_name:
            target_norm = _team_query_normalize(resolved_name)
            for row in streamers:
                if _team_query_normalize(str(row.get("team") or "")) == target_norm:
                    target = row
                    break
    else:
        # First choice: exact Discord user.
        for row in streamers:
            if str(row.get("discord_id") or "") == str(ctx.author.id):
                target = row
                break

        # Fallback: identify the user's current team from their nickname.
        if target is None:
            detected = extract_team_from_nick(getattr(ctx.author, "display_name", "") or "")
            target_team = detected.title() if detected else None
            if detected:
                target_norm = _team_query_normalize(detected)
                for row in streamers:
                    if _team_query_normalize(str(row.get("team") or "")) == target_norm:
                        target = row
                        break

    game_streams_label = f"<#{GAME_STREAMS_CHANNEL_ID}>" if GAME_STREAMS_CHANNEL_ID else "#game-streams"

    if target:
        team = str(target.get("team") or target_team or "WURD").title()
        platform = str(target.get("platform") or "stream").title()
        url = str(target.get("url") or "").strip()
        await ctx.send(
            f"📺 **{team} WURD Stream**\n\n"
            f"**{platform}:** <{url}>\n\n"
            f"Going live? Post your stream in {game_streams_label} so everybody can find the game.\n\n"
            f"*WURD Bot:* {_wurd_line('stream')}",
            allowed_mentions=AllowedMentions.none(),
        )
        return

    who = f"**{target_team}**" if target_team else "you"
    await ctx.send(
        f"📺 I don't have a saved stream for {who} yet.\n\n"
        f"Post a Twitch or YouTube stream link in {game_streams_label} and I'll learn it.",
        allowed_mentions=AllowedMentions.none(),
    )


@bot.command(name="leaders")
async def leaders_command(ctx):
    latest = _latest_upload_context()
    league = latest.get("league")
    team_map = _load_team_map_for_league(league) if league else {}

    passing, pass_ctx = _load_latest_stat_rows("passing.json", "playerPassingStatInfoList", "players", "items")
    rushing, rush_ctx = _load_latest_stat_rows("parsed_rushing.json", "playerRushingStatInfoList", "players", "items")
    receiving, rec_ctx = _load_latest_stat_rows("receiving.json", "playerReceivingStatInfoList", "players", "items")
    defense, def_ctx = _load_latest_stat_rows("parsed_defense.json", "playerDefensiveStatInfoList", "players", "items")

    # Some leagues may only have the raw defensive export.
    if not defense and all([latest.get("league"), latest.get("season"), latest.get("week")]):
        raw_path = os.path.join(
            MADDEN_UPLOADS_DIR,
            latest["league"],
            latest["season"],
            latest["week"],
            "defense.json",
        )
        raw_def = _load_json_quiet(raw_path, {})
        defense = _extract_rows(raw_def, "playerDefensiveStatInfoList", "players", "items")

    entries = [
        _leader_entry(passing, ("passYds", "passingYds", "yards"), team_map, "🏈 Passing Yards"),
        _leader_entry(rushing, ("rushYds", "rushingYds", "yards", "yds"), team_map, "🏃 Rushing Yards"),
        _leader_entry(receiving, ("recYds", "receivingYds", "yards", "yds"), team_map, "👐 Receiving Yards"),
        _leader_entry(defense, ("sacks", "defSacks", "sack"), team_map, "💥 Sacks"),
        _leader_entry(defense, ("ints", "interceptions", "defInts", "int"), team_map, "🛡️ Interceptions"),
    ]
    entries = [entry for entry in entries if entry]

    if not entries:
        await ctx.send(
            "🏆 **WURD League Leaders**\n\n"
            "I don't have player stat leaders yet. We need some Madden stats on the books first. 🏈",
            allowed_mentions=AllowedMentions.none(),
        )
        return

    label = _period_label(latest.get("week"))
    out = [f"🏆 **WURD League Leaders — {label}**", ""]

    for entry in entries:
        out.append(f"**{entry['label']}**")
        out.append(f"• **{entry['name']}** — {entry['team']} — {entry['value']}")
        out.append("")

    out.append(f"*WURD Bot:* {_wurd_line('leaders')}")
    await ctx.send("\n".join(out), allowed_mentions=AllowedMentions.none())



### THIS IS A DEBUGGING COMMAND TEMP
@bot.command(name="debug_advance")
@_maintainer_only(server_only=True)
async def debug_advance(ctx):
    await ctx.send(f"Current week: {_current_week}")
    await ctx.send(f"Current pairs: {_current_pairs}")
    await ctx.send(f"Current matchups: {_current_matchups}")


async def _repair_playoff_deadline(guild, week, pairs):
    """Refresh the active playoff deadline without recreating channels or pinging users."""
    if week not in PLAYOFF_WEEKS:
        return
    write_advance_file(None, week)
    announcement = bot.get_channel(1149401984466681856)
    header = f"WEEK {week} — {_advance_week_label(week)}"
    if announcement:
        try:
            async for message in announcement.history(limit=100):
                content = message.content or ""
                if message.author.id != bot.user.id or not content.startswith("@everyone\n" + header + "\n"):
                    continue
                cleaned = re.sub(r"\n\nNext advance: \*\*[^\n]+\*\*$", "", content)
                cleaned = cleaned.split("\n\n⏰ **Playoff game deadline:**", 1)[0]
                updated = cleaned + "\n\n" + _playoff_deadline_notice(week)
                if updated != content:
                    await message.edit(content=updated, allowed_mentions=AllowedMentions.none())
                break
        except Exception as e:
            logger.warning("Could not repair playoff announcement: %s", e)
    category = guild.get_channel(CATEGORY_ID)
    names = {f"{a.lower()}-{b.lower()}" for pair in pairs for a,b in (pair, pair[::-1])}
    if isinstance(category, nextcord.CategoryChannel):
        for channel in category.text_channels:
            if channel.name not in names:
                continue
            try:
                # Deadline is posted near the beginning of the matchup channel.
                async for message in channel.history(limit=30, oldest_first=True):
                    if message.author.id == bot.user.id and re.fullmatch(r"🕐 \*\*ADVANCE: [^\n]+\*\*", message.content or ""):
                        deadline_line = _format_matchup_advance_line([])
                        if deadline_line and "PLAYOFF GAME DEADLINE:" in deadline_line:
                            await message.edit(content=deadline_line, allowed_mentions=AllowedMentions.none())
                        else:
                            await message.delete()
            except Exception as e:
                logger.warning("Could not refresh playoff deadline in %s: %s", channel.name, e)
    logger.info("Playoff deadline repair checked for week %s", week)


# Event handler for bot login and startup details
@bot.event
async def on_ready():
    global personality_loop_started
    global startup_loops_started
    global game_scheduler_view_registered
    global members_synced_on_startup
    global _current_week, _current_pairs, _current_matchups

    # First-run rules bootstrap: the tracked seed creates data/rules.json only
    # when the live file does not already exist. It never overwrites live rules.
    _ensure_rules_live_file()

    load_team_id_mapping()

    try:
        guild = bot.get_guild(GUILD_ID)
        if not guild:
            print(f"Guild with ID {GUILD_ID} not found.")
            return

        logger.info(f"Logged in as {bot.user.name}")
        if WURD_BOT_MAINTAINER_ID is None:
            logger.warning("WURD_BOT_MAINTAINER_ID missing or invalid; technical commands are disabled.")
        load_ap_users(force=True)

    except Exception as e:
        logger.error(f"Error during bot startup: {e}")
        return

    # Refresh existing playoff deadline notices before starting reminder loops.
    try:
        saved = _load_week_state()
        await _repair_playoff_deadline(guild, int(saved.get("week", 0)), saved.get("matchups", []))
    except Exception as e:
        logger.warning("Playoff deadline startup repair failed: %s", e)

    # Register persistent scheduling buttons on every startup/reconnect.
    if not game_scheduler_view_registered:
        game_scheduler.setup(bot, _load_scheduled_advance_info, lambda uid: is_on_ap(uid, load_ap_users()))
        game_scheduler_view_registered = True

    # Rebuild channel activity
    try:
        await rebuild_channel_activity()
    except Exception as e:
        logger.warning(f"Could not rebuild channel activity: {e}")

    # Sync Discord members once per bot startup
    if not members_synced_on_startup:
        try:
            await sync_discord_members_to_json(bot)
            members_synced_on_startup = True
        except Exception as e:
            logger.warning(f"Discord member sync failed: {e}")

    # Start background loops only once
    if not startup_loops_started:
        bot.loop.create_task(champion_names_loop())
        bot.loop.create_task(pre_advance_reminder_loop())
        bot.loop.create_task(commissioner_advance_reminder_loop())
        bot.loop.create_task(no_communication_pre_advance_loop())
        bot.loop.create_task(ap_return_reminder_loop())
        bot.loop.create_task(ap_trigger_watcher())
        bot.loop.create_task(_ap_access_role_watcher())
        bot.loop.create_task(game_ai_day2_watcher_loop())
        bot.loop.create_task(game_scheduler.reminder_loop(bot))
        bot.loop.create_task(pregame_broadcaster.pregame_loop(bot, lambda: _current_gotw_pairs))

        # start inactivity loop
        # bot.loop.create_task(check_inactivity())  # This is turned off for now

        startup_loops_started = True
        print("✅ Startup loops started")

    # Start AI personality loop only once
    if not personality_loop_started:
        bot.loop.create_task(
            lobby_personality_loop(
                bot,
                logger,
                ADVANCE_INFO_FILE,
                get_lobby_talk_channel
            )
        )
        personality_loop_started = True
        print("✅ AI personality loop started")

    # Restore last learned advance
    try:
        st = _load_week_state()
        wk = int(st.get("week", 0))
        pairs = [tuple(x) for x in st.get("matchups", [])]

        mapping = {}
        for a, b in pairs:
            mapping[a] = b
            mapping[b] = a

        _current_week = wk if wk != 0 else None
        _current_pairs = pairs
        _current_matchups = mapping

        logger.info(f"Restored advance from file: WEEK={_current_week}, games={len(_current_pairs)}")

        if os.path.exists("data/week_cache.json"):
            logger.info("Week cache found on disk — flyer system ready")
        else:
            logger.warning("No week cache found — AI flyers will require seeding")

        # Restore GOTW pairs on startup
        try:
            state = load_gotw_state()
            if state and state.get("last_week_posted") == _current_week:
                _current_gotw_pairs.clear()
                saved_pairs = state.get("pairs", [])
                for p in saved_pairs:
                    _current_gotw_pairs.add(tuple(sorted(p)))
                logger.info(f"[GOTW] Restored {len(_current_gotw_pairs)} GOTW pairs on startup.")
        except Exception as e:
            logger.warning(f"GOTW restore on startup failed: {e}")

    except Exception as e:
        logger.warning(f"Could not restore advance state: {e}")

    logger.info(f"User ID: {bot.user.id}")

    channels = bot.get_all_channels()
    for channel in channels:
        logger.info(f"Channel Name: {channel.name}, ID: {channel.id}, Category: {channel.category}")

# Event to welcome new members to the server
RECRUIT_AREA_CHANNEL_ID = 1506802048916652032
RECRUIT_ROLE_NAME = "New Recruit"

@bot.event
async def on_member_join(member):
    nicknames_to_users_file()  # make sure available teams is up-to-date

    # Give the new user the Recruit role
    recruit_role = nextcord.utils.get(member.guild.roles, name=RECRUIT_ROLE_NAME)
    if recruit_role:
        try:
            await member.add_roles(recruit_role, reason="New member joined WURD recruit process")
        except Exception as e:
            print(f"Could not add Recruit role to {member}: {e}")

    # Send welcome message to recruit-area
    channel = member.guild.get_channel(RECRUIT_AREA_CHANNEL_ID)

    if channel is not None:
        welcome_message = (
            f"Welcome {member.mention} to WURD!!! :football::fire:\n\n"
            "You are currently in the **Recruit Area** while we get you through the WURD recruit process.\n\n"
            "Please start by reviewing the league rules here:\n"
            "https://discord.com/channels/1144688789248282804/1144692100697423972\n\n"
            "Next step: Complete the WURD application :point_right: https://wurd-madden.com/recruits/new\n\n"
            "Important: Communication matters here.\n"
            "Make sure notifications are enabled for **WURD :trophy: CHAMPIONSHIP** "
            "(All Messages or @mentions).\n\n"
            "Recruit Process:\n"
            "New users start in the Recruit Area while commissioners evaluate communication, "
            "availability, and readiness.\n"
            "Approved recruits may be moved into the Queue when ready.\n\n"
            "Coaches:\n"
            "Real-life coaches are not allowed. Choose Offensive, Defensive, or Development coaches only.\n\n"
            "Please let us know:\n"
            "Which teams you are interested in :smiley:\n\n"
        )

        teams_message = await get_available_teams_output()
        full_message = welcome_message + teams_message

        for chunk in split_message(full_message):
            await channel.send(chunk)
    else:
        print("Recruit-area channel not found.")

# ---------------------------------------


def write_week_cache_if_changed(new_cache):
    def _hash(x):
        return hashlib.sha256(json.dumps(x, sort_keys=True).encode()).hexdigest()

    if os.path.exists(WEEK_CACHE_PATH):
        old = json.load(open(WEEK_CACHE_PATH))
        if _hash(old) == _hash(new_cache):
            logger.info("Week cache unchanged — not rewriting")
            return

    tmp = WEEK_CACHE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(new_cache, f, indent=2)
    os.replace(tmp, WEEK_CACHE_PATH)

    logger.info(f"Week cache written: WEEK {_current_week}")


WEEK_CACHE_PATH = "data/week_cache.json"

def build_week_cache_from_current_state():
    if not _current_week or not _current_pairs:
        logger.warning("Cannot build week cache — no advance loaded")
        return

    guild = bot.get_guild(GUILD_ID)
    if not guild:
        return

    games = {}

    for a, b in _current_pairs:
        user_a = None
        user_b = None

        for m in guild.members:
            team = extract_team_from_nick(m.display_name or "")
            if team == a:
                user_a = m
            elif team == b:
                user_b = m

        if not user_a or not user_b:
            logger.info(f"Week cache: skipping CPU matchup {a} vs {b}")
            continue

        game_id = f"{_current_week}_{a}_{b}"

        games[a] = {
            "team": a,
            "discord_id": str(user_a.id),
            "display": user_a.display_name,
            "opponent": b,
            "game_id": game_id
        }
        games[b] = {
            "team": b,
            "discord_id": str(user_b.id),
            "display": user_b.display_name,
            "opponent": a,
            "game_id": game_id
        }

    cache = {
        "season": datetime.now().year,
        "week": _current_week,
        "games": games
    }

    write_week_cache_if_changed(cache)


async def safe_async_sleep(sec: float):
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            await asyncio.sleep(sec)
        else:
            time.sleep(sec)
    except RuntimeError:
        # no loop or loop closed
        time.sleep(sec)

# ---------------------------------------------------------------
async def trigger_companion_export():
    # Preserve the existing 5-minute wait after the Discord advance.
    await asyncio.sleep(300)
    trigger_macrodroid_advance(kind="advance")

# ---------------------------------------------------------------

def get_stats_hash():
    try:
        r = requests.get("http://127.0.0.1:5000/stats-hash", timeout=5)
        if r.status_code == 200:
            return r.json().get("hash")
    except Exception as e:
        logger.warning(f"Could not get stats hash: {e}")
    return None

async def retry_export_until_changed():
    global EXPORT_RETRY_IN_PROGRESS

    if EXPORT_RETRY_IN_PROGRESS:
        logger.info("Export retry already in progress. Skipping new loop.")
        return

    EXPORT_RETRY_IN_PROGRESS = True
    logger.info("Starting export retry loop.")

    try:
        previous_hash = get_stats_hash()

        for attempt in range(EXPORT_MAX_ATTEMPTS):
            trigger_macrodroid_advance(kind="gg")
            logger.info(f"GG export attempt {attempt + 1} sent.")

            await asyncio.sleep(EXPORT_RETRY_DELAY)

            new_hash = get_stats_hash()

            if new_hash and (previous_hash is None or new_hash != previous_hash):
                logger.info("New stats detected. Stopping retry loop.")
                return

            logger.info("Stats unchanged. Retrying...")

        logger.warning("Max export attempts reached. No stat change detected.")

    except Exception as e:
        logger.error(f"Retry export error: {e}")

    finally:
        EXPORT_RETRY_IN_PROGRESS = False
        logger.info("Export retry loop finished.")

# ---------------------------------------------------------------


# First commissioner to react with 👍 claims the scheduled advance.
@bot.event
async def on_raw_reaction_add(payload: nextcord.RawReactionActionEvent):
    if not bot.user or payload.user_id == bot.user.id:
        return
    if str(payload.emoji) != "👍":
        return

    state = _load_commissioner_advance_state()
    if (
        int(state.get("reminder_message_id") or 0) != payload.message_id
        or int(state.get("channel_id") or 0) != payload.channel_id
    ):
        return

    guild = bot.get_guild(payload.guild_id) if payload.guild_id else None
    if not guild:
        return

    member = payload.member or guild.get_member(payload.user_id)
    if member is None:
        try:
            member = await guild.fetch_member(payload.user_id)
        except Exception:
            return

    async with _commissioner_claim_lock:
        # Reload inside the lock so two nearly simultaneous reactions cannot both win.
        state = _load_commissioner_advance_state()
        if int(state.get("reminder_message_id") or 0) != payload.message_id:
            return

        reminder = await _fetch_commissioner_reminder_message(state)

        if not _is_commissioner(member):
            if reminder:
                try:
                    await reminder.remove_reaction(payload.emoji, member)
                except Exception:
                    pass
            return

        existing_claim = state.get("claimed_by")
        if existing_claim:
            # Keep the first commissioner as the only human claim reaction.
            if int(existing_claim) != member.id and reminder:
                try:
                    await reminder.remove_reaction(payload.emoji, member)
                except Exception:
                    pass
            return

        state["claimed_by"] = member.id
        state["claimed_at"] = datetime.now(pytz.utc).isoformat()
        _save_commissioner_advance_state(state)

        try:
            advance_dt = _parse_scheduled_advance(state["advance_time_iso"])
            content = _build_commissioner_advance_message(
                guild,
                state.get("advance_to_week", _next_advance_week(state.get("week"))),
                advance_dt,
                claimed_by=member.id
            )
            if reminder:
                await reminder.edit(
                    content=content,
                    allowed_mentions=AllowedMentions.none()
                )
            logger.info("Advance claimed by %s (%s)", member.display_name, member.id)
        except Exception as e:
            logger.warning(f"Could not edit claimed advance reminder: {e}")


# Event handler for processing incoming messages
@bot.event
async def on_message(msg):
    global _last_gg_alert_ts, _current_week, _current_pairs, _current_matchups

    # ignore all bot messages except *our own DM*
    if msg.author == bot.user and msg.guild is None:
        # this is the bot's own DM going out
        _last_gg_alert_ts = time.monotonic()
        logger.info("Cooldown started because bot sent a GG DM.")
        return

    msg_text = str(msg.content).lower()
    username = msg.author.display_name
    userid = msg.author.id
    user_message = str(msg.content)
    channel = "Direct Message" if msg.guild is None else str(msg.channel)  # Distinguish DM from server messages

    # log the time the message was sent
    phoenix_time = datetime.now(pytz.timezone('US/Arizona'))
    logger.info(f"Phoenix Time: {phoenix_time.strftime('%m-%d-%y %I:%M %p')}")

    # Log message metadata
    logger.info(f"Channel: {channel}")
    logger.info(f"Username: {username} | ID: {userid}")
    logger.info(f"User Message: {user_message}\n")

    # Process command if itâ€™s not from the bot itself
    if msg.author != bot.user:
        # Update to track member responses
        if msg.guild and msg.channel.id in channel_activity_tracker:
            tracker = channel_activity_tracker[msg.channel.id]
            if msg.author.id in tracker["member_ids"]:
                tracker["responses"].add(msg.author.id)  # Mark the member as having responded
        await bot.process_commands(msg)  # Ensure bot commands in on_message are handled
        if msg.guild is None and re.match(r"^!send(?:\s|$)", msg_text):
            return  # The registered DM relay has handled this; never enter advance handling.

    # ========================================
    # 🤖 AI GAME-CHANNEL SCHEDULING ASSISTANT
    # ========================================
    # Quiet by default: this function evaluates participant messages but posts
    # only when the AI returns an explicit, valid should_respond=true decision.
    try:
        await maybe_send_game_scheduling_ai(msg)
    except Exception as e:
        logger.warning(f"Game scheduling AI failed: {e}")

    # =============================
    # 🤖 AI LOBBY BOT (SAFE INSERT)
    # =============================
    try:
        if msg.guild:
            lobby_channel = get_lobby_talk_channel(msg.guild)

            if lobby_channel and msg.channel.id == lobby_channel.id:
                if msg.author != bot.user:
                    update_last_message_time()

                if msg.author != bot.user and is_bot_mentioned(msg, bot.user):
                    if should_bot_stay_quiet(msg.content):
                        return

                    await asyncio.sleep(random.randint(2, 4))  # thinking time
                    async with msg.channel.typing():
                        await asyncio.sleep(random.randint(4, 7))

                        context = load_ai_advance_info(logger, ADVANCE_INFO_FILE)
                        reply = generate_ai_reply(msg.content, context)

                        if reply and reply.strip():
                            reply = reply.strip().strip('"').strip("'").strip("“").strip("”")  # strip quotation marks add mention in front
                            await msg.channel.send(f"{msg.author.mention} {reply}")

    except Exception as e:
        logger.warning(f"AI handler failed: {e}")

    # --- Advance channel watcher: cache WEEK + matchups -------------------------
    try:
        if msg.guild and ADVANCE_CHANNEL_ID and msg.channel.id == ADVANCE_CHANNEL_ID:
            wk, pairs, mapping = _parse_advance_block(msg.content or "")
            if wk and pairs:
                previous_week = _load_week_state().get("week")
                _current_week = wk
                _current_pairs = pairs
                _current_matchups = mapping
                _maybe_reset_no_comm_for_new_season(wk, previous_week)

                # ⬇️ persist to disk so it survives restarts
                _save_week_state(
                    wk,
                    [[L, R] for (L, R) in pairs],
                    pre_sent=False,
                    advance_time=datetime.now(pytz.utc).isoformat()
                )
                logger.info(f"Advance learned & saved: WEEK={wk}, games={len(pairs)}")

                # 🔥 ONLY POST AP IF IT CHANGED
                if ap_state_changed():
                    logger.info("AP state changed — posting update.")
                    await post_ap_bulletin(bot)
                else:
                    logger.info("AP state unchanged — no post.")

    except Exception as e:
        logger.warning(f"advance parse failed: {e}")

    # ---------------------------------------------------------------------------

    # --- Text-channel flyer trigger for game-streams ----------------------------
    if msg.guild and GAME_STREAMS_CHANNEL_ID and msg.channel.id == GAME_STREAMS_CHANNEL_ID:
        link = find_stream_link(msg.content or "")

        if link:
            updated_streamer = update_streamers_json_from_message(msg, link)

            if updated_streamer:
                try:
                    await msg.add_reaction("📺")
                except Exception:
                    pass

        await handle_game_stream_post(bot, msg)
    # --- end text-channel flyer trigger -----------------------------------------

    # PUT ONE WORD COMMANDS AFTER THIS STATEMENT THAT EVERYONE CAN USE

    # ===== GG DETECTOR (category + text channels) =====
    try:
        if msg.guild and _is_in_target_game_channel(msg.channel):
            if GG_WORD_RE.search(msg.content or ""):
                now = time.monotonic()
                if now - _last_gg_alert_ts >= GG_COOLDOWN_SEC:
                    # Build a nice alert with a jump link
                    alert_text = (
                        f"GG detected in #{msg.channel.name} by {msg.author.display_name}\n"
                        f"Jump: {msg.jump_url}"
                    )

                    sent_ok = False

                    # 1) Prefer posting to a specific server channel (so phones get push immediately)
                    if GG_ALERT_CHANNEL_ID:
                        ch = bot.get_channel(GG_ALERT_CHANNEL_ID)
                        if ch:
                            mention = f"<@{GG_ALERT_MENTION_USER_ID}>" if GG_ALERT_MENTION_USER_ID else ""
                            try:
                                await ch.send(f"{mention} {alert_text}".strip())
                                sent_ok = True
                                logger.info("GG alert sent to GG_ALERT_CHANNEL_ID.")
                            except Exception as e:
                                logger.warning(f"GG alert channel send failed: {e}")

                    if sent_ok:
                        _last_gg_alert_ts = now

                        # 🚀 Schedule GG-based export in 60 seconds
                        asyncio.create_task(retry_export_until_changed())
                    else:
                        logger.warning("GG alert not sent (no channel/DM path worked).")
                else:
                    logger.info("GG detected but still in cooldown, skipping alert.")
    except Exception as e:
        logger.warning(f"GG detector error: {e}")
    # ===== END GG DETECTOR =====


    # Check for messages in Direct Messages or containing specific keywords
    if 'Direct Message' in channel:

        # ONLY AUTHORIZED_USERS CAN GO PASS HERE
        if msg.author.id not in AUTHORIZED_USERS:
            if not (_playoff_admin(msg.author.id) and re.fullmatch(r"week (19|20|21|23)", msg_text)):
                return

        nicknames_to_users_file()  # Call function to save users with matching team names.  This updates discord teams to wurd24users.csv

        # checking 'week' plus one or two numbers or 'all'
        pattern_week = r"^week \d{1,2}$"
        pattern_pre = r"^pre\s*[1234]$"  # NEW: pre 1, pre 2, pre 3, pre 4
        pattern_all = r"^all$"
        pattern_playoffs = r"^week\s+(wild\s*card|divisional|conference|super\s*bowl)$"

        if (
                re.fullmatch(pattern_week, msg_text) or
                re.fullmatch(pattern_pre, msg_text) or
                re.fullmatch(pattern_playoffs, msg_text) or
                re.fullmatch(pattern_all, msg_text)
        ):

            if _playoff_advance_lock.locked():
                return await msg.channel.send("A playoff advance is already running.")

            # Normalize what we pass into the scheduler
            norm = msg_text.upper()
            if re.fullmatch(pattern_pre, msg_text):
                # If your Wurd24Scheduler expects uppercase "PRE 1" tokens:
                norm = msg_text.replace("pre", "PRE").upper()  # -> "PRE 1"
                # If instead your scheduler expects negative "week -3/-2/-1",
                # you can convert here instead (uncomment if needed):
                # n = int(re.search(r"\d", msg_text).group(0))   # 1..3
                # week_map = {1: -3, 2: -2, 3: -1}
                # norm = f"week {week_map[n]}"

            # Convert playoff tokens to numeric weeks for the scheduler
            playoff_map = {
                "WEEK WILD CARD": "week 19",
                "WEEK DIVISIONAL": "week 20",
                "WEEK CONFERENCE": "week 21",
                "WEEK SUPER BOWL": "week 23"
            }

            norm_sched = playoff_map.get(norm.upper(), norm)

            playoff_weeks = {"week 19", "week 20", "week 21", "week 23"}

            # Parse week early so PRE 4 can bypass Wurd24Scheduler
            parsed_week = parse_week_token(msg_text)

            if parsed_week in PLAYOFF_COUNTS:
                if TEST:
                    return await msg.channel.send("TEST mode: no playoff advance performed.")
                if _playoff_advance_lock.locked():
                    return await msg.channel.send("A playoff advance is already running.")
                async with _playoff_advance_lock:
                    try:
                        pending = _load_playoff_pending()
                        if not pending or pending.get("week") != parsed_week:
                            raise ValueError("No matching playoff setup. Run !seed_advance first.")
                        if pending.get("base_week") != _current_week:
                            raise ValueError("Current week changed since setup. Run !seed_advance again.")
                        pairs = [tuple(p) for p in pending["pairs"]]
                        _validate_playoff_pairs(parsed_week, pairs)
                        guild = bot.get_guild(GUILD_ID)
                        channel = bot.get_channel(1149401984466681856)
                        if not guild or not channel or not isinstance(guild.get_channel(CATEGORY_ID), nextcord.CategoryChannel):
                            raise ValueError("Required Discord channels are unavailable.")
                        if not nextcord.utils.get(guild.roles, name=ADMIN_ROLE_NAME):
                            raise ValueError("Admin role missing; no channels changed.")
                        if _current_week != {19:18,20:19,21:20,23:21}[parsed_week]:
                            raise ValueError("Requested round is not the next playoff round according to the bot’s current week.")
                    except (ValueError, OSError, KeyError, TypeError) as e:
                        return await msg.channel.send(f"❌ {e}")
                    previous_week = {19:18,20:19,21:20,23:21}[parsed_week]
                    await _record_no_communication_for_week(guild, previous_week, notify_channel=bot.get_channel(COMMISSIONER_ADVANCE_CHANNEL_ID), finalize_week=True)
                    await delete_category_channels(guild)
                    if guild.get_channel(CATEGORY_ID).text_channels:
                        return await msg.channel.send("❌ Some old channels could not be deleted. Check bot permissions and retry.")
                    channel_activity_tracker.clear()
                    _maybe_reset_no_comm_for_new_season(parsed_week, previous_week)
                    _current_week = parsed_week
                    _current_pairs = pairs
                    _current_matchups = {a:b for pair in pairs for a,b in (pair, pair[::-1])}
                    _save_week_state(parsed_week, pairs, pre_sent=False, advance_time=datetime.now(pytz.utc).isoformat())
                    write_advance_file(None, parsed_week)
                    owners = {extract_team_from_nick(m.display_name or ""): m.id for m in guild.members if not m.bot}
                    lines = [f"WEEK {parsed_week} — {_advance_week_label(parsed_week)}"]
                    failed_channels = []
                    for a,b in pairs:
                        lines.append(f"{a.title()}({'U' if a in owners else 'C'}) vs {b.title()}({'U' if b in owners else 'C'})")
                        members = [owners[t] for t in (a,b) if t in owners]
                        if members:
                            await create_channel_helper(guild, team_name=f"{a.lower()}-{b.lower()}", member_ids=members, message_content=f"Welcome to the {a} vs {b} playoff matchup!")
                            await asyncio.sleep(0.8)
                            if not nextcord.utils.get(guild.get_channel(CATEGORY_ID).text_channels, name=f"{a.lower()}-{b.lower()}"):
                                failed_channels.append(f"{a} vs {b}")
                    await channel.send(
                        "@everyone\n" + "\n".join(lines) + "\n\n" + _playoff_deadline_notice(parsed_week),
                        allowed_mentions=EVERYONE_MENTIONS,
                    )
                    build_week_cache_from_current_state()
                    os.remove(PLAYOFF_PENDING_FILE)
                    asyncio.create_task(trigger_companion_export())
                    if failed_channels:
                        await msg.channel.send("⚠️ Week advanced, but these channels could not be created: " + ", ".join(failed_channels) + ". Check permissions and create them manually.")
                    else:
                        await msg.channel.send(f"✅ {_advance_week_label(parsed_week)} Discord advance complete.")
                    return

            # PRE 4 is cut week / no games.
            # Do not call Wurd24Scheduler because it has no PRE 4 schedule block.
            if parsed_week == -4:
                week_schedule = ""
            elif norm_sched.lower() in playoff_weeks:
                week_schedule = ""  # playoffs handled by seed_advance
            else:
                week_schedule = wrd.wurd_sched_main(norm_sched)

            # IF TEST IS TRUE THEN WE PRINT SCHEDULE WITHOUT POSTING IT
            if TEST:
                logger.info("--------TEST PRINT--------------\n%s\n------------TEST PRINT---------", format_schedule_for_discord(week_schedule, parsed_week, all_schedule=(msg_text == "all")))
                return  # Prevent it from posting to Discord
            else:
                # schedule forum ID (for 'all')  vs  advance forum ID (for a single week/pre)
                channel_id = 1290487933131952138 if 'all' in msg_text else 1149401984466681856
                channel = bot.get_channel(channel_id)

                week_schedule = format_schedule_for_discord(week_schedule, parsed_week, all_schedule=(msg_text == "all"))

                # ✅ PRE 4 / CUT WEEK: no games, no new matchup channels
                if parsed_week == -4:
                    guild = bot.get_guild(GUILD_ID)

                    # Final safety snapshot before old matchup channels disappear.
                    # Use the previous tracked week if it is a regular/playoff week.
                    previous_week = _load_no_comm_history().get("last_week_seen")
                    try:
                        previous_week = int(previous_week) if previous_week is not None else None
                    except (TypeError, ValueError):
                        previous_week = None
                    if previous_week and previous_week >= 1:
                        await _record_no_communication_for_week(
                            guild, previous_week, notify_channel=bot.get_channel(COMMISSIONER_ADVANCE_CHANNEL_ID), finalize_week=True
                        )

                    # Clear old matchup channels
                    await delete_category_channels(guild)
                    channel_activity_tracker.clear()

                    # Update learned/current state to cut week with no matchups
                    _current_week = parsed_week
                    _current_pairs = []
                    _current_matchups = {}

                    now_az = datetime.now(pytz.timezone("US/Arizona"))
                    advance = _timed_advance_target(now_az, days=1)

                    write_advance_file(advance, parsed_week)

                    _save_week_state(
                        parsed_week,
                        [],
                        pre_sent=False,
                        advance_time=datetime.now(pytz.utc).isoformat()
                    )

                    rookie_season = get_rookie_stats_season(DEFAULT_LEAGUE_ID)
                    rookie_url = f"https://wurd-madden.com/rookies?league={DEFAULT_LEAGUE_ID}"
                    if rookie_season:
                        rookie_url += f"&season={rookie_season}"
                    else:
                        logger.warning("No season found for rookie URL; website must select default season")

                    advance_block = (
                        "🏈 **PRESEASON WEEK 4 — CUT WEEK**\n"
                        "There are **no User-vs-User games** this week.\n"
                        "Game scheduling channels have been cleared.\n\n"
                        "🌟 **Top Rookie Preseason Stats** are now available on the WURD website.\n"
                        f"{rookie_url}\n\n"
                        "⏰ **Advance Time**\n"
                        "The league is scheduled to advance on\n"
                        f"**{advance.strftime('%A, %b %d @ ~%I:%M %p')} AZ**\n"
                        "This is the preseason cut-week 24-hour target time.\n"
                    )

                    await channel.send(
                        f"@everyone\n{advance_block}",
                        allowed_mentions=EVERYONE_MENTIONS
                    )

                    build_week_cache_from_current_state()

                    logger.info("Preseason Week 4 cut week complete — scheduling Companion export in 5 minutes")
                    asyncio.create_task(trigger_companion_export())

                    return

                # Regular season only (weeks 1–18)
                is_playoffs = parsed_week in (19, 20, 21, 23)

                first = True
                for chunk in split_message(week_schedule):

                    # Prevent Discord empty message crash
                    if not chunk or not chunk.strip():
                        continue

                    if first and ('all' not in msg_text) and not is_playoffs:

                        now_az = datetime.now(pytz.timezone("US/Arizona"))

                        # Preseason weeks are negative: -3, -2, -1
                        is_preseason = parsed_week is not None and parsed_week < 0

                        advance = _timed_advance_target(now_az, days=1 if is_preseason else 2)
                        target_clock = advance.strftime("%I %p").lstrip("0")
                        if is_preseason:
                            timing_note = f"This is the preseason 24-hour target time (around {target_clock} Arizona)."
                        else:
                            timing_note = f"This is the normal 48-hour target time (around {target_clock} Arizona)."

                        write_advance_file(advance, parsed_week)

                        advance_block = (
                            "\n\n⏰ **Advance Time**\n"
                            "Next week is scheduled to advance on\n"
                            f"**{advance.strftime('%A, %b %d @ ~%I:%M %p')} AZ**\n"
                            f"{timing_note}\n"
                            "If all User-vs-User games finish early, the advance may happen sooner.\n"
                            "If games are still being played, commissioners will notify everyone of any delay.\n.\n"
                        )

                        await channel.send(
                            f"@everyone\n{chunk}{advance_block}",
                            allowed_mentions=EVERYONE_MENTIONS
                        )
                        first = False
                        await safe_async_sleep(1.1)

                    else:
                        await channel.send(chunk, allowed_mentions=AllowedMentions.none())
                        await safe_async_sleep(1.1)

                # v19: Power Rankings are no longer auto-posted in the advance channel.
                # The !powerrankings command remains available anywhere the bot can respond.

                # For both 'week N' *and* 'pre N', build the game forums
                if any(k in msg_text for k in ("week", "pre")):
                    guild = bot.get_guild(GUILD_ID)

                    # Final safety snapshot before deleting the OLD matchup channels.
                    # This catches early advances that happen before the scheduled pre-advance watcher.
                    previous_stage_map = {1: -4, 19: 18, 20: 19, 21: 20, 23: 21}
                    previous_week = previous_stage_map.get(parsed_week)
                    if previous_week is None and parsed_week is not None and 2 <= parsed_week <= 18:
                        previous_week = parsed_week - 1
                    if previous_week is not None and previous_week >= 1:
                        await _record_no_communication_for_week(
                            guild,
                            previous_week,
                            notify_channel=bot.get_channel(COMMISSIONER_ADVANCE_CHANNEL_ID),
                            finalize_week=True,
                        )

                    _maybe_reset_no_comm_for_new_season(parsed_week, previous_week)
                    await delete_category_channels(guild)
                    channel_activity_tracker.clear()

                    if parsed_week in (19, 20, 21, 23):  # playoffs
                        for team1, team2 in _current_pairs:
                            channel_name = f"{team1.lower()}-{team2.lower()}"

                            members = []
                            for m in guild.members:
                                team = extract_team_from_nick(m.display_name or "")
                                if team in (team1, team2):
                                    members.append(m.id)

                            logger.info(f"Creating playoff channel: {team1}-{team2}")

                            await create_channel_helper(
                                guild,
                                team_name=channel_name,
                                member_ids=members,
                                message_content=f"Welcome to the {team1} vs {team2} playoff matchup!"
                            )
                            await asyncio.sleep(0.8)

                    else:
                        await create_user_user_channels(guild)

                    build_week_cache_from_current_state()

                    asyncio.create_task(schedule_games_of_the_week())

                    # 🚀 Start 5-minute delayed Companion App export
                    logger.info("Week advance complete — scheduling Companion export in 5 minutes")
                    asyncio.create_task(trigger_companion_export())

    # Regex search for time patterns in the message
    # player_msg_time = re.search(r'\d{1,2}:\d{2}', msg.content)

    # # Respond with time if a valid time pattern is found in the message
    # if player_msg_time:
    #     await msg.channel.send(f'[testing]The time is {player_msg_time.group()}\n')




def format_schedule_for_discord(raw_text: str, week_token: int | None, *, all_schedule: bool = False) -> str:
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]

    # Detect playoffs
    is_playoffs = week_token in (19, 20, 21, 23)

    if not is_playoffs:
        formatted_lines = []
        active_week = week_token
        for line in lines:
            if line.upper().startswith(("PRE", "WEEK")):
                active_week = parse_week_token(line)
                formatted_lines.append(f"\n🏈  **{line.upper()}**\n────────────────────")
                continue

            line = strip_division_game_label(line)
            matchup = ADVANCE_LINE_RE.fullmatch(line)
            if all_schedule and matchup:
                line = re.sub(r"\s*\([UC]\)", "", line, flags=re.IGNORECASE)
            if matchup and active_week is not None and 1 <= active_week <= 18:
                t1 = canonical_team(matchup.group(1))
                t2 = canonical_team(matchup.group(2))
                if same_division_check(t1, t2):
                    line += DIVISION_GAME_LABEL
            formatted_lines.append(f" {line}")
        return "\n".join(formatted_lines)

    # ---- PLAYOFF BEHAVIOR: SPLIT BY AFC / NFC ----
    header = None
    games = []

    for line in lines:
        if line.upper().startswith(
                ("PRE", "WEEK", "WURD", "WILD", "DIVISIONAL", "CONFERENCE", "SUPER")):
            header = line.upper()
        else:
            games.append(line)

    afc_games = []
    nfc_games = []

    for g in games:
        # Expect: "Broncos(U) vs Raiders(U)" or similar
        m = re.match(r"^\s*([A-Za-z0-9 .’'-]+)\s*\([^)]*\)\s*vs\s*([A-Za-z0-9 .’'-]+)", g,
                     re.IGNORECASE)
        if not m:
            continue

        t1 = canonical_team(m.group(1).upper())
        t2 = canonical_team(m.group(2).upper())

        # Look up conference from nfl_teams mapping
        div1 = nfl_teams.get(t1)
        div2 = nfl_teams.get(t2)

        # Default to AFC if unknown (safe fallback)
        if div1 and div2 and div1.startswith("NFC") and div2.startswith("NFC"):
            nfc_games.append(g)
        elif div1 and div2 and div1.startswith("AFC") and div2.startswith("AFC"):
            afc_games.append(g)
        else:
            # Fallback (should never happen in playoffs)
            afc_games.append(g)

    out = []

    if header:
        out.append(f"\n🏈  **{header}**\n────────────────────")

    if afc_games:
        out.append("\n**AFC**")
        for g in afc_games:
            out.append(f" {g}")

    if nfc_games:
        out.append("\n**NFC**")
        for g in nfc_games:
            out.append(f" {g}")

    return "\n".join(out)


if __name__ == "__main__":
    logger.info("Starting Discord bot...")
    bot.run(token)
