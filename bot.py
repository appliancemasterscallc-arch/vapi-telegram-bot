#!/usr/bin/env python3
import asyncio
import os
import logging
import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from telegram import Bot, Update
from telegram.ext import Application, CommandHandler, ContextTypes

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
VAPI_API_KEY = os.environ["VAPI_API_KEY"]
VAPI_PHONE_NUMBER_ID = os.environ["VAPI_PHONE_NUMBER_ID"]
VAPI_ASSISTANT_ID = os.environ["VAPI_ASSISTANT_ID"]

REPLIT_DEV_DOMAIN = os.environ.get("REPLIT_DEV_DOMAIN", "")
PORT = int(os.environ.get("PORT", 8000))
DEFAULT_TELEGRAM_CHAT_ID = os.environ.get("DEFAULT_TELEGRAM_CHAT_ID", "")

VAPI_WEBHOOK_URL = (
    f"https://{REPLIT_DEV_DOMAIN}/webhook" if REPLIT_DEV_DOMAIN else ""
)

_bot: Bot | None = None
_last_known_chat_id: str = ""


def _resolve_chat_id(metadata_chat_id: str | None) -> str | None:
    """Return the best available chat ID for sending a notification."""
    return (
        metadata_chat_id
        or _last_known_chat_id
        or DEFAULT_TELEGRAM_CHAT_ID
        or None
    )

webhook_app = FastAPI(title="Vapi Webhook")


@webhook_app.get("/webhook/health")
async def health():
    return {"status": "ok"}


@webhook_app.post("/webhook")
async def vapi_webhook(request: Request):
    try:
        body = await request.json()
    except Exception as e:
        logger.error("Failed to parse webhook body: %s", e)
        return JSONResponse({"received": False, "error": "invalid json"}, status_code=400)

    asyncio.create_task(process_vapi_event(body))
    return JSONResponse({"received": True})


async def process_vapi_event(body: dict) -> None:
    msg = body.get("message", body)
    event_type = msg.get("type")
    logger.info("Vapi webhook event: %s", event_type)

    if event_type != "end-of-call-report":
        return

    call = msg.get("call") or {}
    metadata = call.get("metadata") or {}
    chat_id = _resolve_chat_id(metadata.get("chatId"))

    if not chat_id:
        logger.warning("Vapi webhook: no chatId in metadata and no DEFAULT_TELEGRAM_CHAT_ID set — cannot notify")
        return

    call_type = call.get("type", "unknown")
    if not metadata.get("chatId"):
        logger.info("Inbound call (%s) — using fallback chat_id %s", call_type, chat_id)

    call_id = call.get("id") or "N/A"
    status = call.get("status") or "unknown"
    ended_reason = msg.get("endedReason") or ""
    customer_number = (call.get("customer") or {}).get("number") or "unknown"
    summary = msg.get("summary") or ""
    transcript = msg.get("transcript") or ""
    recording_url = (
        msg.get("recordingUrl")
        or (msg.get("artifact") or {}).get("recordingUrl")
        or call.get("recordingUrl")
        or ""
    )

    bot = _bot
    if not bot:
        logger.error("Telegram bot not yet initialized")
        return

    status_line = f"{status} ({ended_reason})" if ended_reason else status
    recording_line = (
        f'\n🎙 <b>Recording:</b> <a href="{recording_url}">Download</a>'
        if recording_url
        else ""
    )

    main_text = "\n".join(
        line
        for line in [
            "📞 <b>Call Completed</b>",
            "",
            f"<b>Status:</b> {status_line}",
            f"<b>Customer:</b> {customer_number}",
            f"<b>Call ID:</b> <code>{call_id}</code>",
            "",
            "<b>Summary:</b>",
            summary or "No summary available.",
            recording_line,
        ]
        if line is not None
    )

    try:
        await bot.send_message(
            chat_id=chat_id,
            text=main_text,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as e:
        logger.error("Failed to send summary to Telegram: %s", e)
        return

    if transcript:
        preview = transcript[:3800] + "\n… (truncated)" if len(transcript) > 3800 else transcript
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=f"📝 <b>Transcript:</b>\n\n{preview}",
                parse_mode="HTML",
            )
        except Exception as e:
            logger.error("Failed to send transcript: %s", e)

    if recording_url:
        try:
            async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
                r = await client.get(recording_url)
                r.raise_for_status()
                audio_bytes = r.content

            try:
                await bot.send_audio(
                    chat_id=chat_id,
                    audio=audio_bytes,
                    filename="recording.mp3",
                    caption="Jason call recording",
                )
            except Exception as audio_err:
                logger.warning("send_audio failed (%s), falling back to send_document", audio_err)
                await bot.send_document(
                    chat_id=chat_id,
                    document=audio_bytes,
                    filename="recording.mp3",
                    caption="Jason call recording",
                )
        except Exception as e:
            logger.error("Could not download or send recording: %s", e)


def _format_call_details(data: dict) -> str:
    call_id = data.get("id") or "N/A"
    status = data.get("status") or "unknown"
    ended_reason = data.get("endedReason") or ""
    customer = (data.get("customer") or {}).get("number") or "unknown"
    summary = (
        data.get("summary")
        or (data.get("analysis") or {}).get("summary")
        or ""
    )
    transcript = data.get("transcript") or ""
    recording_url = data.get("recordingUrl") or ""

    status_line = f"{status} ({ended_reason})" if ended_reason else status

    lines = [
        f"📞 Call ID: {call_id}",
        f"Status: {status_line}",
        f"Customer: {customer}",
    ]

    if summary:
        lines += ["", "Summary:", summary]

    if transcript:
        preview = transcript[:2000] + "…" if len(transcript) > 2000 else transcript
        lines += ["", "Transcript:", preview]

    if recording_url:
        lines += ["", f"🎙 Recording: {recording_url}"]

    return "\n".join(lines)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    global _last_known_chat_id
    _last_known_chat_id = str(update.effective_chat.id)
    await update.message.reply_text(
        "Vapi Call Bot is ready!\n\n"
        "Commands:\n"
        "/call <phone> [instruction] — Make an outbound call via Vapi\n"
        "/status <call_id>           — Fetch latest call details from Vapi\n"
        "/help                       — Show this message\n\n"
        "Examples:\n"
        "/call +1234567890\n"
        "/call +1234567890 Schedule a meeting for tomorrow\n\n"
        "Phone number must include the country code and start with +\n"
        "After the call ends, a summary and transcript are sent here automatically."
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await start_command(update, context)


async def call_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    global _last_known_chat_id
    _last_known_chat_id = str(update.effective_chat.id)
    if not context.args:
        await update.message.reply_text(
            "Please provide a phone number.\n"
            "Usage: /call <phone> [instruction]\n"
            "Example: /call +1234567890\n"
            "Example: /call +1234567890 Schedule a meeting for tomorrow"
        )
        return

    phone_number = context.args[0].strip()

    if not phone_number.startswith("+"):
        await update.message.reply_text(
            "Phone number must start with + and include the country code.\n"
            "Example: /call +1234567890"
        )
        return

    if not phone_number[1:].isdigit() or len(phone_number) < 8:
        await update.message.reply_text(
            "Invalid phone number format.\n"
            "Example: /call +1234567890"
        )
        return

    instruction = " ".join(context.args[1:]).strip() if len(context.args) > 1 else None

    status_msg = f"Initiating call to {phone_number}..."
    if instruction:
        status_msg += f"\nInstruction: {instruction}"
    await update.message.reply_text(status_msg)

    assistant_overrides: dict = {}

    if VAPI_WEBHOOK_URL:
        assistant_overrides["serverUrl"] = VAPI_WEBHOOK_URL

    if instruction:
        assistant_overrides["firstMessage"] = (
            "Hi, this is Jason from Appliance Masters dispatch department. "
            "I'm calling to help schedule your appliance service appointment."
        )
        assistant_overrides["variableValues"] = {"instruction": instruction}

    payload: dict = {
        "phoneNumberId": VAPI_PHONE_NUMBER_ID,
        "assistantId": VAPI_ASSISTANT_ID,
        "customer": {"number": phone_number},
        "metadata": {"chatId": str(update.effective_chat.id)},
    }

    if assistant_overrides:
        payload["assistantOverrides"] = assistant_overrides

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                "https://api.vapi.ai/call",
                headers={
                    "Authorization": f"Bearer {VAPI_API_KEY}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )

        if response.status_code in (200, 201):
            data = response.json()
            call_id = data.get("id", "N/A")
            call_status = data.get("status", "initiated")
            reply = (
                f"Call started!\n"
                f"Call ID: {call_id}\n"
                f"Status: {call_status}\n"
                f"Calling: {phone_number}\n\n"
                f"You'll receive a summary and transcript here when the call ends."
            )
            await update.message.reply_text(reply)
        else:
            logger.error("Vapi API error: %s %s", response.status_code, response.text)
            await update.message.reply_text(
                f"Failed to start call (HTTP {response.status_code}).\n"
                f"Details: {response.text[:500]}"
            )

    except httpx.TimeoutException:
        await update.message.reply_text("Request to Vapi timed out. Please try again.")
    except Exception as e:
        logger.error("Unexpected error making Vapi call: %s", e)
        await update.message.reply_text(f"Unexpected error: {e}")


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        await update.message.reply_text(
            "Please provide a call ID.\nUsage: /status <call_id>"
        )
        return

    call_id = context.args[0].strip()
    await update.message.reply_text(f"Fetching details for call {call_id}...")

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(
                f"https://api.vapi.ai/call/{call_id}",
                headers={"Authorization": f"Bearer {VAPI_API_KEY}"},
            )

        if response.status_code == 200:
            await update.message.reply_text(_format_call_details(response.json()))
        elif response.status_code == 404:
            await update.message.reply_text(f"Call {call_id} not found.")
        else:
            await update.message.reply_text(
                f"Error fetching call (HTTP {response.status_code}).\n{response.text[:300]}"
            )

    except httpx.TimeoutException:
        await update.message.reply_text("Request to Vapi timed out. Please try again.")
    except Exception as e:
        logger.error("Unexpected error fetching call status: %s", e)
        await update.message.reply_text(f"Unexpected error: {e}")


async def run_bot(tg_app: Application) -> None:
    async with tg_app:
        await tg_app.initialize()
        await tg_app.start()
        await tg_app.updater.start_polling(
            drop_pending_updates=True,
            allowed_updates=Update.ALL_TYPES,
        )
        logger.info("Telegram bot polling started")
        await asyncio.Event().wait()
        await tg_app.updater.stop()
        await tg_app.stop()


async def main() -> None:
    global _bot

    tg_app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
    tg_app.add_handler(CommandHandler("start", start_command))
    tg_app.add_handler(CommandHandler("help", help_command))
    tg_app.add_handler(CommandHandler("call", call_command))
    tg_app.add_handler(CommandHandler("status", status_command))
    _bot = tg_app.bot

    server_config = uvicorn.Config(
        webhook_app,
        host="0.0.0.0",
        port=PORT,
        log_level="warning",
    )
    server = uvicorn.Server(server_config)

    logger.info("Starting Vapi webhook server on 0.0.0.0:%d", PORT)
    logger.info("Public webhook URL: %s", VAPI_WEBHOOK_URL or "(REPLIT_DEV_DOMAIN not set)")

    await asyncio.gather(
        run_bot(tg_app),
        server.serve(),
    )


if __name__ == "__main__":
    asyncio.run(main())
