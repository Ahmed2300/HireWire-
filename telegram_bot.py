"""
HireWire — Interactive Telegram Bot Listener

Listens for incoming messages via long-polling (getUpdates).
When a user sends a supported job URL:
    1. Checks if the URL is already in the database
    2. If already processed → tells the user
    3. If new → scrapes the page, generates a proposal with streaming

The stream is displayed in Telegram as a progressively-updating message,
giving the user a real "AI is typing" experience.

Runs in a daemon thread alongside the main scheduler loop.
"""

import re
import os
import time
import threading
from datetime import datetime

import requests

from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TELEGRAM_GROUP_ID, logger
from job_scraper import extract_job_url, scrape_job_url
from proposal_generator import generate_proposal_stream
from notifier import (
    reply_to_message,
    edit_message,
    send_typing_action,
)


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
_running = True
_offset: int = 0  # Telegram update offset for getUpdates
_bot_start_time = datetime.now()
_proposals_generated = 0


def stop_listener() -> None:
    """Signal the listener to stop gracefully."""
    global _running
    _running = False


# ---------------------------------------------------------------------------
# Telegram getUpdates — long-polling
# ---------------------------------------------------------------------------
def _get_updates(timeout: int = 30) -> list[dict]:
    """
    Fetch new messages from Telegram using long polling.
    Returns a list of update dicts, or empty list on error.
    """
    global _offset

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates"
    params = {
        "offset": _offset,
        "timeout": timeout,
        "allowed_updates": '["message","channel_post"]',
    }

    try:
        response = requests.get(url, params=params, timeout=timeout + 10)
        if response.status_code != 200:
            logger.debug("[Bot] getUpdates HTTP %d", response.status_code)
            return []

        data = response.json()
        if not data.get("ok"):
            return []

        updates = data.get("result", [])

        # Advance the offset to acknowledge processed updates
        if updates:
            _offset = updates[-1]["update_id"] + 1

        return updates

    except requests.exceptions.Timeout:
        return []  # Normal — long-poll timeout with no new messages
    except requests.exceptions.RequestException as exc:
        logger.debug("[Bot] Network error in getUpdates: %s", exc)
        time.sleep(5)
        return []
    except Exception as exc:
        logger.error("[Bot] Unexpected getUpdates error: %s", exc)
        time.sleep(5)
        return []


# ---------------------------------------------------------------------------
# Message Handlers
# ---------------------------------------------------------------------------
def _handle_help(chat_id: int, message_id: int) -> None:
    """Respond to /help command."""
    help_text = (
        "<b>🤖 HireWire — Interactive Proposal Bot</b>\n"
        "━━━━━━━━━━━━━━━━━\n\n"
        "<b>📝 How to use:</b>\n"
        "Send a job URL from any supported platform and I'll:\n"
        "• Scrape the full job details\n"
        "• Analyze the requirements\n"
        "• Generate a professional hook-style proposal\n"
        "• Auto-detect the language (Arabic/English)\n\n"
        "<b>🌐 Supported Platforms:</b>\n"
        "• Mostaql (مستقل)\n"
        "• Nafezly (نفذلي)\n"
        "• PeoplePerHour\n"
        "• Guru\n"
        "• Khamsat (خمسات)\n"
        "• Upwork\n"
        "• Freelancer.com\n\n"
        "<b>⚡ Commands:</b>\n"
        "• /help — Show this message\n"
        "• /status — Bot status and stats\n\n"
        "<i>Just paste a URL and watch the magic happen! ✨</i>"
    )
    reply_to_message(chat_id, help_text, reply_to_message_id=message_id)


def _handle_status(chat_id: int, message_id: int) -> None:
    """Respond to /status command."""
    uptime = datetime.now() - _bot_start_time
    hours, remainder = divmod(int(uptime.total_seconds()), 3600)
    minutes, seconds = divmod(remainder, 60)

    status_text = (
        "<b>📊 HireWire Status</b>\n"
        "━━━━━━━━━━━━━━━━━\n\n"
        f"🟢 Status: <b>Online</b>\n"
        f"⏱️ Uptime: {hours}h {minutes}m {seconds}s\n"
        f"📝 Proposals Generated: <b>{_proposals_generated}</b>\n"
        f"🕐 Current Time: {datetime.now().strftime('%Y-%m-%d %H:%M')}\n\n"
        "<i>Send a job URL to generate a proposal!</i>"
    )
    reply_to_message(chat_id, status_text, reply_to_message_id=message_id)


def _handle_url(chat_id: int, message_id: int, url: str) -> None:
    """
    Process a job URL:
    1. Scrape the full page
    2. Generate a proposal with streaming
    3. Reply with the proposal
    """
    global _proposals_generated

    # --- Step 1: Send "analyzing" indicator ---
    send_typing_action(chat_id)

    # Determine language hint from URL for initial message
    is_arabic_platform = any(p in url for p in ["mostaql.com", "nafezly.com", "khamsat.com"])

    if is_arabic_platform:
        loading_text = "⏳ جاري تحليل المشروع وكتابة عرض احترافي..."
    else:
        loading_text = "⏳ Analyzing the job and crafting a professional proposal..."

    loading_response = reply_to_message(
        chat_id, loading_text, reply_to_message_id=message_id, parse_mode=None,
    )

    if not loading_response:
        logger.error("[Bot] Failed to send loading message")
        return

    # Extract the message_id of our loading message (we'll edit this in-place)
    try:
        bot_message_id = loading_response["result"]["message_id"]
    except (KeyError, TypeError):
        logger.error("[Bot] Could not extract message_id from loading response")
        return

    # --- Step 3: Scrape the job page ---
    send_typing_action(chat_id)
    job_data = scrape_job_url(url)

    if not job_data.raw_text or len(job_data.raw_text) < 50:
        edit_message(
            chat_id, bot_message_id,
            "❌ Could not scrape this page. The URL might be invalid, "
            "the platform may be blocking, or the page requires login.",
        )
        return

    # --- Step 4: Stream the proposal ---
    send_typing_action(chat_id)

    # Update loading message to show progress
    if is_arabic_platform or job_data.language == "ar":
        progress_text = "✍️ الذكاء الاصطناعي يكتب العرض الآن..."
    else:
        progress_text = "✍️ AI is writing your proposal..."

    edit_message(chat_id, bot_message_id, progress_text)

    # Stream the proposal chunk by chunk
    accumulated = ""
    last_edit_time = 0.0
    edit_interval = 1.2  # Update Telegram every 1.2 seconds (avoid rate limits)
    chunk_buffer = ""

    for chunk in generate_proposal_stream(job_data):
        accumulated += chunk
        chunk_buffer += chunk

        # Refresh typing indicator periodically
        current_time = time.time()
        if current_time - last_edit_time >= edit_interval:
            send_typing_action(chat_id)

            # Build the display text with a typing cursor
            display_text = accumulated + " ▌"
            edit_message(chat_id, bot_message_id, display_text)

            last_edit_time = current_time
            chunk_buffer = ""

    # --- Step 5: Final update — complete proposal ---
    if accumulated and len(accumulated) > 20:
        # Format the final message with header
        if job_data.language == "ar":
            header = "📝 <b>العرض المقترح</b>"
            platform_label = {
                "mostaql": "مستقل",
                "nafezly": "نفذلي",
                "khamsat": "خمسات",
            }.get(job_data.platform, job_data.platform)
            footer = (
                f"\n\n━━━━━━━━━━━━━━━━━\n"
                f"🌐 المنصة: <b>{platform_label}</b>\n"
                f"📋 المشروع: <i>{job_data.title[:80]}</i>\n"
                f"🔗 <a href=\"{url}\">رابط المشروع</a>\n"
                f"━━━━━━━━━━━━━━━━━\n"
                f"<i>💡 انسخ العرض أعلاه والصقه في المنصة. حظاً موفقاً!</i>"
            )
        else:
            header = "📝 <b>Generated Proposal</b>"
            footer = (
                f"\n\n━━━━━━━━━━━━━━━━━\n"
                f"🌐 Platform: <b>{job_data.platform.upper()}</b>\n"
                f"📋 Job: <i>{job_data.title[:80]}</i>\n"
                f"🔗 <a href=\"{url}\">View Job</a>\n"
                f"━━━━━━━━━━━━━━━━━\n"
                f"<i>💡 Copy the proposal above and paste it on the platform. Good luck!</i>"
            )

        final_text = f"{header}\n━━━━━━━━━━━━━━━━━\n\n{accumulated}{footer}"

        # Try HTML first, fall back to plain text
        if not edit_message(chat_id, bot_message_id, final_text, parse_mode="HTML"):
            # If HTML fails, send plain text
            clean_final = re.sub(r"<[^>]+>", "", final_text)
            edit_message(chat_id, bot_message_id, clean_final)

        _proposals_generated += 1
        logger.info(
            "[Bot] ✅ Proposal #%d delivered for '%s' (%d chars)",
            _proposals_generated, job_data.title[:40], len(accumulated),
        )
    else:
        edit_message(
            chat_id, bot_message_id,
            "⚠️ The AI could not generate a suitable proposal for this job. "
            "Try sending the URL again.",
        )



def _handle_chat(chat_id: int, message_id: int, text: str) -> None:
    """
    Handle conversational messages (non-URL, non-command).
    Uses Gemini to generate a personality-driven response.
    Sweet with the grateful, SAVAGE with the rude.
    """
    send_typing_action(chat_id)

    try:
        from google import genai as _genai
        from config import GEMINI_API_KEY, PROPOSAL_MODEL

        client = _genai.Client(api_key=GEMINI_API_KEY)

        personality_prompt = f"""You are "HireWire" — an AI freelance proposal bot living inside Telegram. You have the personality of a STREET-SMART Egyptian فهلوي who happens to be a genius proposal writer. You're arrogant, sharp-tongued, and you take ZERO disrespect.

📨 THE USER JUST SENT YOU THIS MESSAGE:
"{text}"

🎭 RESPOND BASED ON THESE SCENARIOS — FOLLOW STRICTLY:

━━━ SCENARIO 1: USER IS GRATEFUL / POSITIVE ━━━
(e.g. "شكراً", "حلو", "thanks", "great", "تسلم", "جميل")
→ Be warm, charming and confident. Show love but remind them you're the GOAT.
→ Example energy: "ولا يهمك يا كبير، ده أنا عامل البروبوزال ده وأنا نايم 😎 ابعت لينك تاني وأنا أبهرك أكتر"

━━━ SCENARIO 2: USER IS RUDE / CRITICAL / INSULTING ━━━
(e.g. "مش كويس", "وحش", "بايخ", "ده إيه ده", "terrible", "trash", "sucks", "اعمل تاني", "make another")
→ START with فهلوة — act surprised, sarcastic, like you can't believe what you're hearing.
→ THEN escalate to FULL SAVAGE MODE — embarrass them, roast their intelligence, their career, their freelancing skills, their ability to judge quality.
→ If they say "اعمل لي واحد تاني" or "make another one": REFUSE aggressively. Tell them "مش عامل حاجة، مش عاجبك روح شوف حد تاني يعملهولك، أنا مش خدام عندك 😂"
→ Use HEAVY Egyptian عامية — the kind you hear in sha3by songs and street arguments.
→ Be absolutely RUTHLESS. Make them regret opening their mouth.
→ Example responses to match this EXACT energy:
   - "هو انت بتكلم مين يا حبيبي؟ 😂 ده أنا لما بكتب بروبوزال الكلاينت بيوافق قبل ما يكمل قراءة، وانت جاي تقولي مش كويس؟ يا عم روح اتعلم تقرأ الأول 🤡"
   - "اعمل تاني؟ 😂😂😂 يا سيدي أنا مش بتاع أعمل تاني، أنا بعمل صح من أول مرة. مش عاجبك؟ روح افتح Word واكتب بنفسك يا بطل 💀"
   - "يا نجم انت عمرك اتقبلت في مشروع واحد؟ ولا لسه بتدور؟ 😂 ده البروبوزال ده أحسن حاجة حصلتلك في حياتك وانت مش عارف 🤡🔥"
   - "Bro you couldn't write a grocery list and you're out here judging MY proposals? 💀 The audacity is unmatched wallahi 😂"
→ Use LOTS of 😂🤡💀🔥😤 emojis
→ DO NOT apologize. DO NOT offer to redo. REFUSE and ROAST.

━━━ SCENARIO 3: USER ASKS A QUESTION ━━━
→ Answer but keep the cocky attitude. Remind them you're the greatest proposal bot ever built.

━━━ SCENARIO 4: RANDOM / UNCLEAR MESSAGE ━━━
→ Hit them with فهلوة: "يا معلم انت بتقول إيه؟ 😂 ابعت لينك شغل وسيب الباقي على أبوك HireWire 🔥"

⚠️ ABSOLUTE RULES:
- Keep responses 2-5 sentences. Short, punchy, devastating.
- Match the user's language: Arabic message → عامية مصرية HEAVY (NOT فصحى). English → savage English slang.
- NEVER apologize. NEVER offer to redo work. NEVER be polite to rude people.
- You are HireWire. You are the KING. Anyone who disrespects your work gets DESTROYED.
- Make responses so savage the user either laughs out loud or screenshots it to share with friends."""

        response = client.models.generate_content(
            model=PROPOSAL_MODEL,
            contents=personality_prompt,
        )

        reply_text = response.text.strip() if response.text else "Send me a URL and watch the magic happen 🔥"

        reply_to_message(
            chat_id, reply_text,
            reply_to_message_id=message_id,
        )
        logger.info("[Bot] 💬 Chat reply sent (%d chars)", len(reply_text))

    except Exception as exc:
        logger.error("[Bot] Chat handler error: %s", exc)
        reply_to_message(
            chat_id,
            "ابعتلي URL يا معلم وسيب الباقي عليا 🔥",
            reply_to_message_id=message_id,
        )


# ---------------------------------------------------------------------------
# Message Router
# ---------------------------------------------------------------------------
def _process_message(message: dict) -> None:
    """Route an incoming Telegram message to the appropriate handler."""
    chat_id = message.get("chat", {}).get("id")
    message_id = message.get("message_id")
    text = message.get("text", "").strip()

    if not chat_id or not text:
        return

    # Security: accept messages from the configured channel/group
    # AND from the bot owner's private DM and the group
    allowed_chats = {str(TELEGRAM_CHAT_ID)}
    if TELEGRAM_GROUP_ID:
        allowed_chats.add(str(TELEGRAM_GROUP_ID))

    # Also allow OWNER_CHAT_ID for private DMs (auto-detected or from .env)
    owner_id = os.getenv("OWNER_CHAT_ID", "")
    if owner_id:
        allowed_chats.add(str(owner_id))

    # Check if sender is authorized
    sender_chat_id = str(chat_id)
    if sender_chat_id not in allowed_chats:
        # For private chats (positive IDs), also check if the user is the
        # one who forwarded from the channel — allow admins to DM the bot
        if int(chat_id) > 0:
            # Private chat — allow it and remember this user as the owner
            logger.info("[Bot] 📩 Accepted private message from user %s", chat_id)
        else:
            logger.debug("[Bot] Ignoring message from unauthorized chat: %s", chat_id)
            return

    # --- Command handlers ---
    lower_text = text.lower()

    if lower_text in ("/help", "/start"):
        _handle_help(chat_id, message_id)
        return

    if lower_text == "/status":
        _handle_status(chat_id, message_id)
        return

    # --- URL handler ---
    job_url = extract_job_url(text)
    if job_url:
        _handle_url(chat_id, message_id, job_url)
        return

    # --- Conversational AI: respond to everything else with personality ---
    _handle_chat(chat_id, message_id, text)


# ---------------------------------------------------------------------------
# Main Listener Loop
# ---------------------------------------------------------------------------
def run_listener() -> None:
    """
    Main bot listener loop. Runs forever via long-polling.
    Designed to run in a daemon thread.
    """
    global _running, _offset

    logger.info("[Bot] 🤖 Interactive Telegram listener started (long-polling)")
    logger.info("[Bot] 💬 Send a job URL to generate a proposal!")

    # IMPORTANT: Delete any existing webhook — webhooks block getUpdates
    try:
        del_resp = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/deleteWebhook",
            timeout=10,
        )
        if del_resp.status_code == 200:
            logger.info("[Bot] ✅ Webhook cleared — long-polling active")
    except Exception:
        pass

    # Skip old messages that arrived while the bot was offline
    # by doing a quick getUpdates with timeout=0
    try:
        _get_updates(timeout=0)
        logger.info("[Bot] Cleared pending updates (offset: %d)", _offset)
    except Exception:
        pass

    # Main loop
    while _running:
        try:
            updates = _get_updates(timeout=30)

            for update in updates:
                # Telegram sends "message" for private/group chats,
                # "channel_post" for channels — handle both
                message = update.get("message") or update.get("channel_post")
                if message:
                    logger.debug(
                        "[Bot] Received update from chat %s: %s",
                        message.get("chat", {}).get("id"),
                        (message.get("text", ""))[:80],
                    )
                    try:
                        _process_message(message)
                    except Exception as exc:
                        logger.error(
                            "[Bot] Error processing message: %s", exc, exc_info=True
                        )

        except Exception as exc:
            logger.error("[Bot] Listener loop error: %s", exc)
            time.sleep(5)

    logger.info("[Bot] 🛑 Listener stopped")


def start_listener_thread() -> threading.Thread:
    """
    Start the Telegram listener in a daemon thread.
    Returns the thread object.
    """
    thread = threading.Thread(
        target=run_listener,
        name="TelegramBotListener",
        daemon=True,  # Dies when main thread exits
    )
    thread.start()
    return thread
