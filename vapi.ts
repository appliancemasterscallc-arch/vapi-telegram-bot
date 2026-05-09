import { Router, type Request, type Response } from "express";
import { logger } from "../lib/logger";

const router = Router();

const TELEGRAM_BOT_TOKEN = process.env.TELEGRAM_BOT_TOKEN ?? "";
const TELEGRAM_API = `https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}`;

async function sendMessage(chatId: string, text: string): Promise<void> {
  const res = await fetch(`${TELEGRAM_API}/sendMessage`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      chat_id: chatId,
      text,
      parse_mode: "HTML",
      disable_web_page_preview: true,
    }),
  });
  if (!res.ok) {
    const body = await res.text();
    logger.warn({ status: res.status, body }, "Telegram sendMessage failed");
  }
}

async function sendAudio(chatId: string, audioUrl: string, caption: string): Promise<void> {
  const res = await fetch(`${TELEGRAM_API}/sendAudio`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chat_id: chatId, audio: audioUrl, caption }),
  });
  if (!res.ok) {
    const body = await res.text();
    logger.warn({ status: res.status, body }, "Telegram sendAudio failed");
  }
}

router.post("/webhook", async (req: Request, res: Response) => {
  res.status(200).json({ received: true });

  try {
    const body = req.body as Record<string, unknown>;

    const msg = (body.message as Record<string, unknown> | undefined) ?? body;
    const type = msg.type as string | undefined;

    logger.info({ type }, "Vapi webhook received");

    if (type !== "end-of-call-report") return;

    const call = msg.call as Record<string, unknown> | undefined;
    const metadata = call?.metadata as Record<string, unknown> | undefined;
    const chatId = metadata?.chatId as string | undefined;

    if (!chatId) {
      logger.warn("Vapi webhook: no chatId in call metadata — cannot notify");
      return;
    }

    const callId = (call?.id as string | undefined) ?? "N/A";
    const status = (call?.status as string | undefined) ?? "unknown";
    const endedReason = (msg.endedReason as string | undefined) ?? "";
    const customerNumber =
      ((call?.customer as Record<string, unknown> | undefined)?.number as string | undefined) ??
      "unknown";
    const summary = (msg.summary as string | undefined) ?? "";
    const transcript = (msg.transcript as string | undefined) ?? "";
    const recordingUrl =
      (msg.recordingUrl as string | undefined) ??
      (call?.recordingUrl as string | undefined) ??
      "";

    const statusLine = endedReason ? `${status} (${endedReason})` : status;
    const summaryBlock = summary || "No summary available.";
    const recordingLine = recordingUrl
      ? `\n🎙 <b>Recording:</b> <a href="${recordingUrl}">Download</a>`
      : "";

    const mainMsg = [
      `📞 <b>Call Completed</b>`,
      ``,
      `<b>Status:</b> ${statusLine}`,
      `<b>Customer:</b> ${customerNumber}`,
      `<b>Call ID:</b> <code>${callId}</code>`,
      ``,
      `<b>Summary:</b>`,
      summaryBlock,
      recordingLine,
    ]
      .filter((l) => l !== undefined)
      .join("\n");

    await sendMessage(chatId, mainMsg);

    if (transcript) {
      const truncated =
        transcript.length > 3800
          ? transcript.slice(0, 3800) + "\n… (truncated)"
          : transcript;
      await sendMessage(chatId, `📝 <b>Transcript:</b>\n\n${truncated}`);
    }

    if (recordingUrl) {
      try {
        await sendAudio(chatId, recordingUrl, `Recording — Call ${callId}`);
      } catch (err) {
        logger.warn({ err }, "Could not send recording as audio — link already sent in summary");
      }
    }
  } catch (err) {
    logger.error({ err }, "Error processing Vapi webhook");
  }
});

export default router;
