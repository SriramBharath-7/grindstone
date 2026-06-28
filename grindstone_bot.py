"""Grindstone Discord bot.

This bot tracks how long users spend in voice channels, stores their total
study time locally in JSON, levels them up based on total minutes, and provides
basic commands for status and audio cues.

Required environment variables in .env:
- DISCORD_TOKEN: your bot token

Optional environment variables:
- DEFAULT_LEVELUP_CHANNEL_ID: a channel ID where level-up announcements should be
  sent in addition to the console log.
- LEADERBOARD_URL: override the external leaderboard URL.

Local files expected beside this script:
- grind_data.json: created automatically if missing
- focus_chime.mp3: played by the !focus command
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import discord
from discord.ext import commands
from dotenv import load_dotenv


# Load values from .env before reading environment variables.
load_dotenv()

# Prevent token from being logged accidentally
logging.getLogger('discord.http').setLevel(logging.WARNING)


# ----------------------------------------------------------------------------
# Paths and configuration
# ----------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
DATA_FILE = BASE_DIR / "grind_data.json"
AUDIO_FILE = BASE_DIR / "focus_chime.mp3"
WAV_FALLBACK_FILE = BASE_DIR / "focus_chime.wav"
LEADERBOARD_URL = os.getenv(
    "LEADERBOARD_URL",
    "https://your-github-username.github.io/grindstone-leaderboard/",
)
_LEVELUP_CHANNEL_ID_STR = os.getenv("DEFAULT_LEVELUP_CHANNEL_ID")
DEFAULT_LEVELUP_CHANNEL_ID: Optional[int] = None


# ----------------------------------------------------------------------------
# Logging
# ----------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("grindstone")


# ----------------------------------------------------------------------------
# Security and validation helpers
# ----------------------------------------------------------------------------

def validate_discord_id(value: Optional[str]) -> Optional[int]:
    """Safely parse a Discord snowflake ID from a string.
    
    Discord IDs are 64-bit integers. Returns None if invalid.
    """
    if value is None:
        return None
    try:
        channel_id = int(value)
        if 0 < channel_id < 2 ** 63:
            return channel_id
    except (ValueError, TypeError):
        pass
    return None


def is_valid_url(url: str) -> bool:
    """Check if a string is a valid HTTP(S) URL."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        result = urlparse(url)
        return result.scheme in ('http', 'https') and result.netloc
    except Exception:
        return False


def validate_ffmpeg_executable(path: str) -> bool:
    """Verify that the path points to a legitimate FFmpeg executable.
    
    Checks:
    - File exists and is executable
    - Running it with --version succeeds
    - Output contains 'ffmpeg' (case insensitive)
    """
    try:
        path_obj = Path(path)
        if not path_obj.is_file() or not os.access(path, os.X_OK):
            return False

        result = subprocess.run(
            [path, "-version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=5,
            text=True,
        )
        return result.returncode == 0 and "ffmpeg" in result.stdout.lower()
    except Exception:
        return False


# ----------------------------------------------------------------------------
# Discord bot setup
# ----------------------------------------------------------------------------

intents = discord.Intents.default()
intents.voice_states = True
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)


# ----------------------------------------------------------------------------
# In-memory runtime state
# ----------------------------------------------------------------------------

# Tracks when a member joined a voice channel during this bot session.
# Key: Discord user ID, Value: monotonic timestamp in seconds.
voice_session_starts: Dict[int, float] = {}

# JSON data cache. The file is still the source of truth; this just avoids
# repeatedly reading from disk on every command.
data_cache: Dict[str, Any] = {"users": {}, "config": {"listen_channel_ids": []}}

# Use an asyncio lock to keep file writes serialized.
data_lock = asyncio.Lock()


# ----------------------------------------------------------------------------
# Data helpers
# ----------------------------------------------------------------------------

def calculate_level(total_minutes: float) -> int:
    """Convert total voice-study time into a level.
    
    Supports up to 10,000+ hours with meaningful progression:
    Formula: Level = floor(sqrt(total_minutes / 60)) + 1
    
    Level thresholds:
    - Level 1: 0 mins
    - Level 10: ~5,400 mins (90 hours)
    - Level 20: ~21,600 mins (360 hours)
    - Level 50: ~150,000 mins (2,500 hours)
    - Level 100: ~600,000 mins (10,000 hours)
    """
    return math.floor(math.sqrt(max(total_minutes, 0.0) / 60.0)) + 1


def get_level_name(level: int) -> str:
    """Get the tier name for a level.
    
    Levels are grouped into tiers with epic names.
    """
    if level <= 10:
        return "🥉 Bronze Grinder"
    elif level <= 20:
        return "🥈 Silver Grinder"
    elif level <= 30:
        return "🥇 Gold Grinder"
    elif level <= 40:
        return "💎 Platinum Grinder"
    elif level <= 50:
        return "💠 Diamond Grinder"
    elif level <= 60:
        return "👑 Royal Grinder"
    elif level <= 70:
        return "⚡ Elite Grinder"
    elif level <= 80:
        return "🌟 Legendary Grinder"
    elif level <= 90:
        return "🔥 Mythic Grinder"
    elif level <= 100:
        return "👹 Demigod Grinder"
    else:
        return "🎆 Eternal Grinder"


def _default_data() -> Dict[str, Any]:
    return {"users": {}, "config": {"listen_channel_ids": []}}


def ensure_data_shape(data: Dict[str, Any]) -> Dict[str, Any]:
    """Repair obviously malformed structures so downstream code can rely on them.
    
    Validates all fields to prevent injection or overflow attacks.
    """
    if not isinstance(data, dict):
        return _default_data()

    users = data.get("users")
    if not isinstance(users, dict):
        data["users"] = {}

    # Ensure config section exists and is valid
    config = data.get("config")
    if not isinstance(config, dict):
        data["config"] = {"listen_channel_ids": [], "levelup_channel_id": None}
    else:
        listen_channel_ids = config.get("listen_channel_ids")
        if not isinstance(listen_channel_ids, list):
            config["listen_channel_ids"] = []
        else:
            # Validate each channel ID
            valid_ids = []
            for channel_id in listen_channel_ids:
                if isinstance(channel_id, int) and 0 < channel_id < 2 ** 63:
                    valid_ids.append(channel_id)
            config["listen_channel_ids"] = valid_ids

        # Validate levelup_channel_id
        levelup_cid = config.get("levelup_channel_id")
        if levelup_cid is not None:
            if not (isinstance(levelup_cid, int) and 0 < levelup_cid < 2 ** 63):
                config["levelup_channel_id"] = None

    for user_id, record in list(data["users"].items()):
        # Validate user_id is a string representation of an integer
        if not isinstance(user_id, str):
            del data["users"][user_id]
            continue

        try:
            int(user_id)  # Ensure it's a valid Discord snowflake
        except ValueError:
            del data["users"][user_id]
            continue

        if not isinstance(record, dict):
            data["users"][user_id] = {
                "name": "Unknown",
                "total_minutes": 0.0,
                "level": 1,
            }
            continue

        # Validate and sanitize name
        name = record.get("name", "Unknown")
        if not isinstance(name, str):
            name = "Unknown"
        record["name"] = name[:50].strip()  # Limit to 50 chars

        # Validate total_minutes is a non-negative number
        try:
            total_minutes = float(record.get("total_minutes", 0.0))
            total_minutes = max(0.0, total_minutes)  # Ensure non-negative
            total_minutes = min(total_minutes, 1_000_000.0)  # Cap at 1M minutes (~2 years)
            record["total_minutes"] = total_minutes
        except (TypeError, ValueError):
            record["total_minutes"] = 0.0

        # Level is always derived from total_minutes; never trust the stored value
        record["level"] = calculate_level(record["total_minutes"])

    return data


def load_data_sync() -> Dict[str, Any]:
    """Load the JSON database from disk, creating it if needed.
    
    Never allow the file to be outside BASE_DIR to prevent directory traversal.
    """
    # Verify the file path is within the expected directory
    try:
        DATA_FILE.resolve().relative_to(BASE_DIR.resolve())
    except ValueError:
        logger.error("Data file path is outside the application directory.")
        return _default_data()

    if not DATA_FILE.exists():
        logger.info("Data file missing; creating it")
        default = _default_data()
        DATA_FILE.write_text(json.dumps(default, indent=2), encoding="utf-8")
        return default

    try:
        raw = DATA_FILE.read_text(encoding="utf-8")
        if not raw.strip():
            logger.warning("Data file was empty; resetting to a fresh database.")
            default = _default_data()
            DATA_FILE.write_text(json.dumps(default, indent=2), encoding="utf-8")
            return default

        loaded = json.loads(raw)
        return ensure_data_shape(loaded)
    except json.JSONDecodeError:
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        backup_path = DATA_FILE.with_suffix(f".corrupt-{timestamp}.json")
        logger.exception(
            "Data file is corrupted; creating a backup and starting fresh."
        )
        try:
            DATA_FILE.replace(backup_path)
        except OSError:
            logger.exception("Failed to move corrupted data file; overwriting it instead.")
        default = _default_data()
        DATA_FILE.write_text(json.dumps(default, indent=2), encoding="utf-8")
        return default
    except OSError:
        logger.exception("Failed to read the data file; using an empty in-memory database.")
        return _default_data()


def save_data_sync(data: Dict[str, Any]) -> None:
    """Write the JSON database atomically to disk."""
    data = ensure_data_shape(data)
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)

    payload = json.dumps(data, indent=2, ensure_ascii=False)
    with tempfile.NamedTemporaryFile(
        "w",
        delete=False,
        encoding="utf-8",
        dir=str(DATA_FILE.parent),
        prefix="grind_data_",
        suffix=".tmp",
    ) as tmp_file:
        tmp_file.write(payload)
        temp_name = tmp_file.name

    os.replace(temp_name, DATA_FILE)


async def load_data() -> Dict[str, Any]:
    async with data_lock:
        global data_cache
        if not data_cache:
            data_cache = await asyncio.to_thread(load_data_sync)
        return data_cache


async def save_data() -> None:
    async with data_lock:
        await asyncio.to_thread(save_data_sync, data_cache)


async def update_user_progress(member: discord.Member, minutes: float) -> tuple[int, int, float]:
    """Add minutes to a user's total, persist the result, and return level info.

    Validates all inputs before update to prevent injection.

    Returns:
        previous_level, new_level, new_total_minutes
    """
    # Validate input
    if not isinstance(minutes, (int, float)) or minutes < 0.0 or minutes > 600.0:
        # Clamp session time to reasonable bounds (0 to 10 hours)
        minutes = max(0.0, min(float(minutes), 600.0)) if isinstance(minutes, (int, float)) else 0.0

    data = await load_data()
    users = data.setdefault("users", {})
    user_id = str(member.id)

    record = users.get(user_id)
    if record is None:
        record = {
            "name": member.display_name[:50].strip(),
            "total_minutes": 0.0,
            "level": 1,
        }
        users[user_id] = record

    previous_total = float(record.get("total_minutes", 0.0))
    previous_level = calculate_level(previous_total)

    updated_total = min(previous_total + minutes, 1_000_000.0)  # Cap total
    updated_level = calculate_level(updated_total)

    record["name"] = member.display_name[:50].strip()
    record["total_minutes"] = round(updated_total, 4)
    record["level"] = updated_level

    await save_data()
    return previous_level, updated_level, record["total_minutes"]


def get_user_record(user_id: int) -> Optional[Dict[str, Any]]:
    """Return a user's stored record from the in-memory cache if it exists."""
    users = data_cache.get("users", {})
    record = users.get(str(user_id))
    if not isinstance(record, dict):
        return None
    return record


async def get_listen_channel_ids() -> list[int]:
    """Get the list of voice channels the bot is configured to track."""
    data = await load_data()
    config = data.get("config", {})
    listen_channel_ids = config.get("listen_channel_ids", [])
    return listen_channel_ids if isinstance(listen_channel_ids, list) else []


async def set_listen_channel_ids(channel_ids: list[int]) -> None:
    """Update the list of voice channels to track."""
    data = await load_data()
    config = data.setdefault("config", {})
    # Validate and sanitize
    valid_ids = [cid for cid in channel_ids if isinstance(cid, int) and 0 < cid < 2 ** 63]
    config["listen_channel_ids"] = valid_ids
    await save_data()


async def add_listen_channel(channel_id: int) -> bool:
    """Add a channel to the listen list. Returns True if added, False if already present."""
    channel_ids = await get_listen_channel_ids()
    if channel_id not in channel_ids:
        channel_ids.append(channel_id)
        await set_listen_channel_ids(channel_ids)
        return True
    return False


async def remove_listen_channel(channel_id: int) -> bool:
    """Remove a channel from the listen list. Returns True if removed, False if not found."""
    channel_ids = await get_listen_channel_ids()
    if channel_id in channel_ids:
        channel_ids.remove(channel_id)
        await set_listen_channel_ids(channel_ids)
        return True
    return False


async def is_tracked_channel(channel_id: Optional[int]) -> bool:
    """Check if a channel is in the listen list. If list is empty, track all channels."""
    if channel_id is None:
        return False
    listen_channel_ids = await get_listen_channel_ids()
    # If no channels configured, track all; if configured, only track those
    return len(listen_channel_ids) == 0 or channel_id in listen_channel_ids


async def get_levelup_channel_id() -> Optional[int]:
    """Get the configured level-up announcement channel ID."""
    data = await load_data()
    config = data.get("config", {})
    levelup_cid = config.get("levelup_channel_id")
    return levelup_cid if isinstance(levelup_cid, int) and 0 < levelup_cid < 2 ** 63 else None


async def set_levelup_channel_id(channel_id: Optional[int]) -> None:
    """Set the level-up announcement channel. Pass None to disable."""
    data = await load_data()
    config = data.setdefault("config", {})
    if channel_id is None:
        config["levelup_channel_id"] = None
    elif isinstance(channel_id, int) and 0 < channel_id < 2 ** 63:
        config["levelup_channel_id"] = channel_id
    await save_data()


def resolve_ffmpeg_executable() -> Optional[str]:
    """Find FFmpeg even if Windows has not refreshed PATH in the current shell.
    
    Only checks well-known installation paths and validates the executable.
    Avoids arbitrary recursive searches for security.
    """
    # Try PATH first
    executable = shutil.which("ffmpeg")
    if executable and validate_ffmpeg_executable(executable):
        return executable

    # Check only specific, well-known locations
    candidates = [
        Path(os.environ.get("ProgramFiles", "")) / "ffmpeg" / "bin" / "ffmpeg.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Gyan.FFmpeg" / "bin" / "ffmpeg.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "ffmpeg" / "bin" / "ffmpeg.exe",
    ]

    for candidate in candidates:
        if candidate.is_file() and validate_ffmpeg_executable(str(candidate)):
            return str(candidate)

    return None


# ----------------------------------------------------------------------------
# Discord events
# ----------------------------------------------------------------------------

@bot.event
async def on_ready() -> None:
    """Run once the bot connects successfully."""
    global data_cache
    if not data_cache:
        data_cache = await asyncio.to_thread(load_data_sync)
    logger.info("Logged in as %s (ID: %s)", bot.user, bot.user.id if bot.user else "unknown")


@bot.event
async def on_message(message: discord.Message) -> None:
    """Ignore bot messages, then let the command processor handle valid text."""
    if message.author.bot:
        return
    await bot.process_commands(message)


@bot.event
async def on_voice_state_update(
    member: discord.Member,
    before: discord.VoiceState,
    after: discord.VoiceState,
) -> None:
    """Track voice joins/leaves and convert session time into persistent minutes."""
    if member.bot:
        return

    before_channel = before.channel
    after_channel = after.channel

    # If the member moved within voice channels, close the previous session and
    # immediately start a new one in the destination channel (if it's tracked).
    if before_channel is not None and after_channel is not None and before_channel.id != after_channel.id:
        started_at = voice_session_starts.pop(member.id, None)
        if started_at is not None:
            elapsed_minutes = (time.monotonic() - started_at) / 60.0
            previous_level, new_level, total_minutes = await update_user_progress(member, elapsed_minutes)
            if new_level > previous_level:
                await announce_level_up(member, previous_level, new_level, total_minutes)
        # Only track the destination channel if it's in the listen list
        if await is_tracked_channel(after_channel.id):
            voice_session_starts[member.id] = time.monotonic()
        return

    # User joined a voice channel.
    if before_channel is None and after_channel is not None:
        # Only track if this channel is in the listen list
        if await is_tracked_channel(after_channel.id):
            voice_session_starts[member.id] = time.monotonic()
        return

    # User left a voice channel.
    if before_channel is not None and after_channel is None:
        started_at = voice_session_starts.pop(member.id, None)
        if started_at is None:
            logger.debug("Leave event for %s had no matching join timestamp.", member)
            return

        elapsed_minutes = (time.monotonic() - started_at) / 60.0
        previous_level, new_level, total_minutes = await update_user_progress(member, elapsed_minutes)

        if new_level > previous_level:
            await announce_level_up(member, previous_level, new_level, total_minutes)


async def announce_level_up(
    member: discord.Member,
    previous_level: int,
    new_level: int,
    total_minutes: float,
) -> None:
    """Log level-ups and optionally post them to a configured channel.
    
    Sends a fancy announcement with level names and progress info.
    """
    hours = total_minutes / 60.0
    previous_name = get_level_name(previous_level)
    new_name = get_level_name(new_level)

    message = (
        f"🎉 **LEVEL UP** 🎉\n"
        f"{member.mention} advanced from **{previous_name}** (Lvl {previous_level}) "
        f"to **{new_name}** (Lvl {new_level})!\n"
        f"📚 Total study time: **{hours:.1f} hours** ({total_minutes:.0f} minutes)"
    )
    logger.info("LEVEL UP: %s from Level %d to Level %d at %.1f hours", member.display_name, previous_level, new_level, hours)

    # Check database config first, fall back to .env default
    levelup_channel_id = await get_levelup_channel_id()
    if levelup_channel_id is None:
        levelup_channel_id = DEFAULT_LEVELUP_CHANNEL_ID

    if levelup_channel_id is None:
        return

    channel = bot.get_channel(levelup_channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(levelup_channel_id)
        except (discord.Forbidden, discord.HTTPException, discord.NotFound):
            logger.debug("Could not fetch level-up channel; skipping announcement.")
            return

    if isinstance(channel, discord.TextChannel):
        try:
            await channel.send(message)
        except (discord.Forbidden, discord.HTTPException):
            logger.debug("Could not send level-up message to channel.")


# ----------------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------------

@bot.command(name="progress")
async def progress_command(ctx: commands.Context) -> None:
    """Show your progress toward the next level."""
    data = await load_data()
    record = data.get("users", {}).get(str(ctx.author.id))

    if not isinstance(record, dict):
        await ctx.send("You are not in the database yet. Join a voice channel to start the radar.")
        return

    total_minutes = float(record.get("total_minutes", 0.0))
    current_level = calculate_level(total_minutes)
    display_name = record.get("name") or ctx.author.display_name
    level_name = get_level_name(current_level)

    # Calculate minutes needed for current and next level
    # Level = floor(sqrt(minutes / 60)) + 1
    # So minutes = (level - 1)^2 * 60
    current_level_threshold = ((current_level - 1) ** 2) * 60.0
    next_level_threshold = (current_level ** 2) * 60.0

    minutes_in_current_level = total_minutes - current_level_threshold
    minutes_needed_for_next = next_level_threshold - total_minutes

    hours = total_minutes / 60.0
    hours_current = minutes_in_current_level / 60.0
    hours_needed = minutes_needed_for_next / 60.0

    # Create progress bar
    progress_bar_length = 20
    filled = int((minutes_in_current_level / (next_level_threshold - current_level_threshold)) * progress_bar_length)
    progress_bar = "█" * filled + "░" * (progress_bar_length - filled)

    embed = discord.Embed(
        title="📈 Level Progress",
        description=f"**{display_name}**",
        color=discord.Color.blue(),
    )
    embed.add_field(name="Current Rank", value=f"{level_name} (Level {current_level})", inline=False)
    embed.add_field(name="Total Study Time", value=f"**{hours:.1f} hours**", inline=False)
    embed.add_field(
        name=f"Progress to Level {current_level + 1}",
        value=f"`{progress_bar}`\n**{hours_current:.1f}h** / **{hours_current + hours_needed:.1f}h** ({minutes_in_current_level:.0f} / {next_level_threshold - current_level_threshold:.0f} mins)",
        inline=False,
    )
    embed.add_field(name="Time Until Next Level", value=f"**{hours_needed:.1f} hours** ({minutes_needed_for_next:.0f} minutes) needed", inline=False)
    embed.set_footer(text="Keep grinding! 💪")

    await ctx.send(embed=embed)


@bot.command(name="serverstats")
async def serverstats_command(ctx: commands.Context) -> None:
    """Display server-wide grindstone statistics."""
    data = await load_data()
    users = data.get("users", {})

    if not users:
        await ctx.send("📊 No grindstone data yet. Join a voice channel to start!")
        return

    # Calculate stats
    total_combined_minutes = 0.0
    total_users = len(users)
    highest_level = 0
    highest_level_name = ""
    highest_level_user = ""

    for user_id, record in users.items():
        if isinstance(record, dict):
            total_minutes = float(record.get("total_minutes", 0.0))
            total_combined_minutes += total_minutes
            level = calculate_level(total_minutes)
            if level > highest_level:
                highest_level = level
                highest_level_name = get_level_name(level)
                highest_level_user = record.get("name", "Unknown")

    total_combined_hours = total_combined_minutes / 60.0
    average_hours_per_user = total_combined_hours / total_users if total_users > 0 else 0.0

    embed = discord.Embed(
        title="📊 Server Grindstone Statistics",
        description=f"Study stats for {ctx.guild.name if ctx.guild else 'this server'}",
        color=discord.Color.purple(),
    )
    embed.add_field(name="Total Active Grinders", value=f"**{total_users}** students", inline=True)
    embed.add_field(name="Combined Study Time", value=f"**{total_combined_hours:.1f} hours**", inline=True)
    embed.add_field(name="Average per Student", value=f"**{average_hours_per_user:.1f} hours**", inline=True)
    embed.add_field(name="Highest Rank", value=f"{highest_level_name} (Lvl {highest_level})\n*{highest_level_user}*", inline=False)
    embed.set_footer(text="Your server is grinding hard! 🔥")

    await ctx.send(embed=embed)


@bot.command(name="help")
async def help_command(ctx: commands.Context) -> None:
    """Display all available Grindstone commands."""
    embed = discord.Embed(
        title="📚 Grindstone Bot Help",
        description="Complete command reference",
        color=discord.Color.green(),
    )

    embed.add_field(
        name="👤 User Commands",
        value=(
            "`!stats` — Your level, rank, and total study hours\n"
            "`!progress` — Progress toward your next level with a visual bar\n"
            "`!leaderboard` — Top 10 grinders on the server\n"
            "`!serverstats` — Server-wide stats and records\n"
            "`!focus` — Play a focus chime (must be in voice)"
        ),
        inline=False,
    )

    embed.add_field(
        name="👨‍💼 Admin Commands (Voice Channel Tracking)",
        value=(
            "`!setlistenroom #channel` — Track only that voice channel\n"
            "`!setlistenroom` — Track all voice channels (default)\n"
            "`!listrooms` — Show tracked voice channels\n"
            "`!unlistenroom #channel` — Stop tracking a channel"
        ),
        inline=False,
    )

    embed.add_field(
        name="👨‍💼 Admin Commands (Level-Up Announcements)",
        value=(
            "`!setlevelupchannel #channel` — Post level-ups to that channel\n"
            "`!setlevelupchannel` — Disable level-up announcements\n"
            "`!getlevelupchannel` — Show where level-ups are posted"
        ),
        inline=False,
    )

    embed.add_field(
        name="💡 Tips",
        value=(
            "• Study time is tracked in voice channels (if configured)\n"
            "• Level up by accumulating study hours\n"
            "• Level formula: `Level = floor(√(minutes / 60)) + 1`\n"
            "• Join the #study-room to get on the leaderboard!"
        ),
        inline=False,
    )

    embed.set_footer(text="For questions, contact a server admin.")

    await ctx.send(embed=embed)


@bot.command(name="leaderboard")
async def leaderboard_command(ctx: commands.Context) -> None:
    """Display the top 10 grinders on the server as a stylized leaderboard."""
    data = await load_data()
    users = data.get("users", {})

    if not users:
        await ctx.send("📊 No grindstone data yet. Join a voice channel to appear on the leaderboard!")
        return

    # Build leaderboard: convert to list, sort by total_minutes descending
    leaderboard = []
    for user_id, record in users.items():
        if isinstance(record, dict):
            total_minutes = float(record.get("total_minutes", 0.0))
            name = record.get("name", "Unknown")
            level = calculate_level(total_minutes)
            leaderboard.append({
                "user_id": int(user_id),
                "name": name,
                "total_minutes": total_minutes,
                "level": level,
            })

    # Sort by total_minutes descending
    leaderboard.sort(key=lambda x: x["total_minutes"], reverse=True)

    # Take top 10
    top_10 = leaderboard[:10]

    if not top_10:
        await ctx.send("📊 No grindstone data yet. Join a voice channel to appear on the leaderboard!")
        return

    # Medal emojis for top 3
    medals = ["🥇", "🥈", "🥉"]

    # Build the leaderboard message
    leaderboard_lines = []
    for i, entry in enumerate(top_10):
        rank = i + 1
        medal = medals[i] if i < 3 else f"#{rank}"
        hours = entry["total_minutes"] / 60.0
        level_name = get_level_name(entry["level"])
        rank_str = f"**{entry['name']}**"
        hours_str = f"**{hours:.1f}h**"
        level_str = f"{level_name} (Lvl {entry['level']})"

        line = f"{medal} {rank_str:<20} {hours_str:<10} {level_str}"
        leaderboard_lines.append(line)

    leaderboard_text = "\n".join(leaderboard_lines)

    embed = discord.Embed(
        title="🏆 Grindstone Leaderboard 🏆",
        description="Top 10 grinders by total study time",
        color=discord.Color.gold(),
    )
    embed.add_field(
        name="Rank",
        value="```\n" + leaderboard_text + "\n```",
        inline=False,
    )
    embed.set_footer(text=f"Total students grinding: {len(leaderboard)} | Keep studying to climb the ranks!")

    await ctx.send(embed=embed)


@bot.command(name="setlistenroom")
async def set_listen_room_command(ctx: commands.Context, channel: Optional[discord.VoiceChannel] = None) -> None:
    """[ADMIN] Set which voice channel(s) the bot tracks for study time.
    
    Usage:
        !setlistenroom #study-room  - Track only that room
        !setlistenroom              - Track all voice channels (default)
    """
    # Check if user has admin permissions
    if not ctx.author.guild_permissions.administrator:
        await ctx.send("You need to be an administrator to use this command.")
        return

    if channel is None:
        # Clear the listen list to track all channels
        await set_listen_channel_ids([])
        await ctx.send("✅ Listening to all voice channels now.")
        return

    # Add the specified channel
    added = await add_listen_channel(channel.id)
    if added:
        await ctx.send(f"✅ Now tracking study time in {channel.mention}.")
    else:
        await ctx.send(f"ℹ️ Already tracking {channel.mention}.")


@bot.command(name="listrooms")
async def list_rooms_command(ctx: commands.Context) -> None:
    """Show which voice channel(s) the bot is tracking."""
    # Admin check (optional, but fits the feature)
    if not ctx.author.guild_permissions.administrator:
        await ctx.send("You need to be an administrator to use this command.")
        return

    listen_channel_ids = await get_listen_channel_ids()
    
    if not listen_channel_ids:
        await ctx.send("Currently tracking **all voice channels** in this server.")
        return

    embed = discord.Embed(
        title="Tracked Study Rooms",
        description="The bot counts study time only in these channels:",
        color=discord.Color.blue(),
    )

    channel_mentions = []
    for channel_id in listen_channel_ids:
        channel = bot.get_channel(channel_id)
        if channel is not None and isinstance(channel, discord.VoiceChannel):
            channel_mentions.append(f"- {channel.mention}")

    if channel_mentions:
        embed.add_field(name="Channels", value="\n".join(channel_mentions), inline=False)
    else:
        embed.add_field(name="Status", value="No valid channels found (config may be stale).", inline=False)

    await ctx.send(embed=embed)


@bot.command(name="unlistenroom")
async def unlistenroom_command(ctx: commands.Context, channel: Optional[discord.VoiceChannel] = None) -> None:
    """[ADMIN] Stop tracking study time in a specific voice channel.
    
    Usage:
        !unlistenroom #study-room  - Stop tracking that room
    """
    if not ctx.author.guild_permissions.administrator:
        await ctx.send("You need to be an administrator to use this command.")
        return

    if channel is None:
        await ctx.send("Please specify a voice channel to stop tracking.")
        return

    removed = await remove_listen_channel(channel.id)
    if removed:
        await ctx.send(f"✅ No longer tracking {channel.mention}.")
    else:
        await ctx.send(f"ℹ️ {channel.mention} was not being tracked.")


@bot.command(name="setlevelupchannel")
async def set_levelup_channel_command(ctx: commands.Context, channel: Optional[discord.TextChannel] = None) -> None:
    """[ADMIN] Set the channel where level-up announcements are posted.
    
    Usage:
        !setlevelupchannel #announcements  - Post level-ups there
        !setlevelupchannel                 - Disable level-up announcements
    """
    if not ctx.author.guild_permissions.administrator:
        await ctx.send("You need to be an administrator to use this command.")
        return

    if channel is None:
        await set_levelup_channel_id(None)
        await ctx.send("✅ Level-up announcements are now **disabled**.")
        return

    await set_levelup_channel_id(channel.id)
    await ctx.send(f"✅ Level-up announcements will now be posted in {channel.mention}.")


@bot.command(name="getlevelupchannel")
async def get_levelup_channel_command(ctx: commands.Context) -> None:
    """[ADMIN] Show which channel level-up announcements are posted to."""
    if not ctx.author.guild_permissions.administrator:
        await ctx.send("You need to be an administrator to use this command.")
        return

    levelup_channel_id = await get_levelup_channel_id()
    
    if levelup_channel_id is None:
        if DEFAULT_LEVELUP_CHANNEL_ID:
            await ctx.send(f"ℹ️ Using default from `.env`: Channel ID {DEFAULT_LEVELUP_CHANNEL_ID}.")
        else:
            await ctx.send("ℹ️ Level-up announcements are **disabled**. Use `!setlevelupchannel #channel` to enable them.")
        return

    channel = bot.get_channel(levelup_channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(levelup_channel_id)
        except (discord.Forbidden, discord.HTTPException, discord.NotFound):
            await ctx.send(f"⚠️ Channel ID {levelup_channel_id} is configured but not accessible.")
            return

    await ctx.send(f"✅ Level-up announcements are posted to {channel.mention}.")


@bot.command(name="focus")
async def focus_command(ctx: commands.Context) -> None:
    """Join the caller's voice channel, play a chime, and disconnect afterward."""
    author = ctx.author
    if not isinstance(author, discord.Member):
        await ctx.send("This command can only be used inside a Discord server.")
        return

    voice_state = author.voice
    if voice_state is None or voice_state.channel is None:
        await ctx.send("You need to be in a voice channel before using `!focus`.")
        return

    audio_path = AUDIO_FILE if AUDIO_FILE.exists() else WAV_FALLBACK_FILE if WAV_FALLBACK_FILE.exists() else None
    if audio_path is None:
        await ctx.send("I could not find the focus audio file. Please contact the bot owner.")
        logger.warning("Audio file not found.")
        return

    ffmpeg_executable = resolve_ffmpeg_executable()
    if ffmpeg_executable is None:
        await ctx.send("I cannot play audio right now. Please try again later.")
        logger.warning("FFmpeg executable could not be resolved.")
        return

    channel = voice_state.channel

    try:
        voice_client = ctx.guild.voice_client if ctx.guild else None
        if voice_client is not None and voice_client.is_connected():
            if voice_client.channel and voice_client.channel.id != channel.id:
                await voice_client.move_to(channel)
        else:
            voice_client = await channel.connect()

        if voice_client is None:
            await ctx.send("I could not join the voice channel.")
            return

        # Stop any existing playback so the cue starts cleanly.
        if voice_client.is_playing():
            voice_client.stop()

        done = asyncio.Event()
        playback_error: list[BaseException] = []

        def after_playback(error: Optional[BaseException]) -> None:
            if error is not None:
                playback_error.append(error)
            ctx.bot.loop.call_soon_threadsafe(done.set)

        source = discord.FFmpegPCMAudio(str(audio_path), executable=ffmpeg_executable, options="-vn")
        voice_client.play(source, after=after_playback)
        await done.wait()

        if playback_error:
            error = playback_error[0]
            logger.error(
                "Audio playback failed: %s",
                error,
                exc_info=(type(error), error, error.__traceback__),
            )

    except discord.Forbidden:
        await ctx.send("I do not have permission to connect or speak in that voice channel.")
        return
    except discord.ClientException:
        await ctx.send("I am already connected somewhere else or could not start playback.")
        return
    except FileNotFoundError:
        await ctx.send("FFmpeg could not be found. Install it and make sure it is on your PATH.")
        return
    except Exception:
        logger.exception("Unexpected error while running !focus")
        await ctx.send("Something went wrong while trying to play the focus chime.")
        return
    finally:
        # Always disconnect after the cue has finished or if anything failed.
        voice_client = ctx.guild.voice_client if ctx.guild else None
        if voice_client is not None and voice_client.is_connected():
            await voice_client.disconnect(force=True)

    await ctx.send("Focus cue played successfully.")


@bot.event
async def on_command_error(ctx: commands.Context, error: commands.CommandError) -> None:
    """Provide friendlier command error messages without spamming tracebacks."""
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.send("That command is missing a required argument.")
        return

    logger.error("Command error in %s: %s", ctx.command, error, exc_info=True)
    await ctx.send("An unexpected command error occurred.")


# ----------------------------------------------------------------------------
# Startup
# ----------------------------------------------------------------------------

async def main() -> None:
    """Entry point that validates configuration and starts the bot."""
    # Load and validate token
    token = os.getenv("DISCORD_TOKEN") or os.getenv("BOT_TOKEN")
    if not token or not isinstance(token, str) or len(token) < 10:
        raise RuntimeError(
            "Missing or invalid Discord token. Set DISCORD_TOKEN in your .env file."
        )

    # Validate optional channel ID
    global DEFAULT_LEVELUP_CHANNEL_ID
    if _LEVELUP_CHANNEL_ID_STR:
        DEFAULT_LEVELUP_CHANNEL_ID = validate_discord_id(_LEVELUP_CHANNEL_ID_STR)
        if DEFAULT_LEVELUP_CHANNEL_ID is None:
            logger.warning("DEFAULT_LEVELUP_CHANNEL_ID is invalid and will be ignored.")

    # Validate leaderboard URL
    if not is_valid_url(LEADERBOARD_URL):
        logger.warning("LEADERBOARD_URL is invalid; using default placeholder.")

    # Ensure the data file exists before the bot starts listening for events.
    global data_cache
    data_cache = await asyncio.to_thread(load_data_sync)

    logger.info("Starting bot...")
    await bot.start(token)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot shut down by keyboard interrupt.")
