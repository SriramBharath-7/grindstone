# Deploying Grindstone to Replit

This guide shows how to deploy the Grindstone bot to **Replit** for free 24/7 hosting (no credit card needed, your PC doesn't need to stay on).

## Step 1: Sign Up on Replit

1. Go to [replit.com](https://replit.com)
2. Click "Sign up" (free, no credit card)
3. Create an account with email or GitHub

## Step 2: Create a New Replit Project

1. Click "Create" → "New Replit"
2. Select language: **Python**
3. Name it: `grindstone` (or whatever you prefer)
4. Click "Create Replit"

## Step 3: Upload Code to Replit

Option A: **Upload Files Directly**
1. In Replit, click the file icon on the left
2. Click "Upload file" or drag-and-drop:
   - `grindstone_bot.py`
   - `requirements.txt`
   - `.env` (with your bot token filled in)
   - `focus_chime.wav` (the audio file)

Option B: **Push from GitHub** (Recommended for updates)
1. First, push your code to GitHub (see the GitHub setup section below)
2. In Replit, click "Connect to GitHub"
3. Select your `Grindstone` repository
4. Replit will auto-sync

## Step 4: Install Dependencies

1. In the Replit Shell (bottom right), run:
   ```bash
   pip install -r requirements.txt
   ```

2. FFmpeg is usually pre-installed on Replit, but if not:
   ```bash
   apt-get install ffmpeg
   ```

## Step 5: Run the Bot

1. Click the big green "Run" button at the top
2. The bot will start and you should see:
   ```
   Logged in as YourBotName (ID: xxxxxxxxxx)
   ```

3. Test it in Discord: `!help` should work

## Step 6: Keep It Running 24/7

**Option A: Free Tier (Limited)**
- Replit free tier has limits, but it stays on for many hours
- If it goes idle, users can click a link to wake it up

**Option B: Replit Pro** (Paid, $7/month)
- Always-On feature keeps bot running forever
- For a free option, this is the simplest paid upgrade
- But Replit free tier usually works fine for Discord bots

## Step 7: Monitor & Restart

- Replit shows logs in real-time
- If the bot crashes, click "Run" again
- For auto-restart on crash, see "Advanced: Keep-Alive Script" below

## Advanced: Keep-Alive Script (Optional)

To prevent Replit from sleeping, create a `keep_alive.py` file:

```python
from flask import Flask
from threading import Thread

app = Flask(__name__)

@app.route('/')
def home():
    return "Bot is running!"

def run():
    app.run(host='0.0.0.0', port=8080)

def start():
    t = Thread(target=run, daemon=True)
    t.start()
```

Then add this to the top of `grindstone_bot.py`:

```python
from keep_alive import start
start()
```

This keeps Replit from putting your bot to sleep!

## Troubleshooting

**Bot doesn't start:**
- Check `.env` file has `DISCORD_TOKEN=your_token_here`
- Verify Discord permissions are enabled on your bot
- Check logs for error messages

**FFmpeg errors:**
- Run: `apt-get install ffmpeg`
- Check FFmpeg is installed: `ffmpeg -version`

**Bot goes offline:**
- Replit free tier may have idle timeouts
- Use keep-alive script or upgrade to Pro
- Alternatively, run locally on your PC

## Next Steps

- Invite your bot to your Discord server
- Test all commands: `!stats`, `!leaderboard`, etc.
- Configure it with admin commands: `!setlistenroom`, `!setlevelupchannel`, etc.
- Share with your study server!
