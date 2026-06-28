# Grindstone Bot

Grindstone is a Discord study bot that tracks voice-channel time, stores progress locally, and supports a focus sound cue.

## What you need

- Python 3.10 or newer
- FFmpeg installed and available on your PATH
- A Discord bot token

## Leveling System

The level formula is designed to reward **real dedication** and scales all the way to **10,000+ hours**:

```
Level = floor(√(total_minutes / 60)) + 1
```

**Level Tiers & Thresholds:**

| Tier | Levels | Study Time | Emoji |
|------|--------|-----------|-------|
| Bronze Grinder | 1-10 | 0 – 90 hours | 🥉 |
| Silver Grinder | 11-20 | 90 – 360 hours | 🥈 |
| Gold Grinder | 21-30 | 360 – 810 hours | 🥇 |
| Platinum Grinder | 31-40 | 810 – 1,440 hours | 💎 |
| Diamond Grinder | 41-50 | 1,440 – 2,250 hours | 💠 |
| Royal Grinder | 51-60 | 2,250 – 3,240 hours | 👑 |
| Elite Grinder | 61-70 | 3,240 – 4,410 hours | ⚡ |
| Legendary Grinder | 71-80 | 4,410 – 5,760 hours | 🌟 |
| Mythic Grinder | 81-90 | 5,760 – 7,290 hours | 🔥 |
| Demigod Grinder | 91-100 | 7,290 – 9,000 hours | 👹 |
| Eternal Grinder | 100+ | 9,000+ hours | 🎆 |

Level-ups are **announced to the server** (if you configure a level-up channel) with a celebration message.

## Setup

1. Open a terminal in this folder.
2. Install the Python packages:

   ```powershell
   pip install -r requirements.txt
   ```

3. Create a `.env` file by copying `.env.example` and pasting in your bot token.
4. Put `focus_chime.mp3` in this same folder as `grindstone_bot.py`.
5. In the Discord Developer Portal for your bot, enable:
   - Message Content Intent
   - Server Members Intent is not required for this script
   - Voice states are enabled in the code; no extra portal toggle is needed for this bot
6. Invite the bot to your server with permission to:
   - Read Messages
   - Send Messages
   - Connect
   - Speak

## Run

```powershell
python grindstone_bot.py
```

## Commands

### User Commands

- **`!stats`** — Show your level, rank name, and total study hours.
- **`!progress`** — See your progress toward the next level with a visual bar and time estimate.
- **`!leaderboard`** — Display the top 10 grinders on the server with medals, hours, and rank tier. Updates live!
- **`!serverstats`** — View server-wide statistics: total hours, average per student, highest-ranked member.
- **`!focus`** — Join your current voice channel, play a focus chime, then disconnect.
- **`!help`** — Show all available commands and tips.

### Admin Commands

- **`!setlistenroom #channel`** — Track study time **only** in that voice channel.
- **`!setlistenroom`** — Track **all** voice channels (default).
- **`!listrooms`** — Show which room(s) are being tracked.
- **`!unlistenroom #channel`** — Stop tracking a specific voice channel.
- **`!setlevelupchannel #channel`** — Post level-up announcements to that text channel.
- **`!setlevelupchannel`** — Disable level-up announcements.
- **`!getlevelupchannel`** — Show where level-up announcements are being posted.

## Files created automatically

- `grind_data.json` stores user progress.

## Notes

- The bot ignores bot accounts.
- If `focus_chime.mp3` is missing, `!focus` will warn you instead of crashing.
- If `grind_data.json` is missing or broken, the bot will recreate it.
