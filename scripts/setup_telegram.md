# Telegram setup (5 minutes)

## What you get
- Opening alerts on your phone
- Connection DOWN / RECOVERED
- **CAPTCHA needed** pings for San Mateo
- Commands: `/status` `/scan` `/solvesmc` `/captcha` `/test`

## Can Telegram *solve* the CAPTCHA?
**Not by typing in chat.** San Mateo uses AWS WAF (interactive).

Telegram’s role:
1. Ping you when the session dies  
2. You reply `/solvesmc` → host opens a browser (if you’re at the Mac / VNC)  
3. Or complete the human verification yourself in the official browser page  
4. Cookies are reused until they expire  

## Steps

1. Open Telegram → **@BotFather** → `/newbot` → copy the **token**
2. Start a chat with your new bot → send `hi`
3. In a browser (replace TOKEN):
   ```
   https://api.telegram.org/botTOKEN/getUpdates
   ```
   Find `"chat":{"id": 123456789` → that number is **TELEGRAM_CHAT_ID**
4. Edit `.env`:
   ```env
   TELEGRAM_ENABLED=true
   TELEGRAM_BOT_TOKEN=123456:ABC...
   TELEGRAM_CHAT_ID=123456789
   TELEGRAM_POLL_COMMANDS=true
   ```
5. Restart API:
   ```bash
   source .venv/bin/activate
   export PYTHONPATH=.
   python scripts/run_api.py
   ```
6. Test:
   ```bash
   curl -X POST http://127.0.0.1:8765/api/telegram/test
   ```
   or message the bot `/test`

## CAPTCHA flow via Telegram
1. System hits AWS WAF → Telegram: “CAPTCHA NEEDED”
2. On the host: `/solvesmc` or `python scripts/human_solve_captcha.py`
3. Solve puzzle on the computer screen (or Screen Sharing if remote)
4. Press ENTER in the terminal → session saved
5. Next scans work until token expires → you get pinged again
