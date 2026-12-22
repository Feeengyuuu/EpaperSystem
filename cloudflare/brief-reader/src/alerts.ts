// Delivery of the short "panel stopped" / "panel is back" messages. Only two
// fixed hosts are ever contacted, and nothing here logs a secret or a URL.

const SEND_TIMEOUT_MS = 10_000;

// Optional secrets, so `wrangler types` does not know them.
export interface AlertSecrets {
  NTFY_TOPIC_URL?: string;
  TELEGRAM_BOT_TOKEN?: string;
  TELEGRAM_CHAT_ID?: string;
}

export interface AlertChannel {
  name: "ntfy" | "telegram";
  send(text: string): Promise<boolean>;
}

async function postJson(name: string, url: string, body: unknown): Promise<boolean> {
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      redirect: "manual",
      signal: AbortSignal.timeout(SEND_TIMEOUT_MS),
    });
    await response.body?.cancel();
    if (response.ok) return true;
    console.warn(`panel alert: ${name} answered HTTP ${response.status}`);
  } catch (_error) {
    // The error text can carry the request URL, which holds the bot token.
    console.warn(`panel alert: ${name} could not be reached`);
  }
  return false;
}

/** The usable channels, plus one secret-free sentence when the setup needs attention. */
export function alertChannels(secrets: AlertSecrets): { channels: AlertChannel[]; problem: string | null } {
  const channels: AlertChannel[] = [];
  const problems: string[] = [];

  const topicUrl = secrets.NTFY_TOPIC_URL?.trim() ?? "";
  if (topicUrl !== "") {
    const topic = /^https:\/\/ntfy\.sh\/([A-Za-z0-9_-]{1,64})$/u.exec(topicUrl)?.[1];
    if (topic === undefined) {
      problems.push("NTFY_TOPIC_URL must be https://ntfy.sh/<topic>");
    } else {
      channels.push({
        name: "ntfy",
        send: (text) => postJson("ntfy", "https://ntfy.sh/", { topic, title: "墨水屏", message: text }),
      });
    }
  }

  const token = secrets.TELEGRAM_BOT_TOKEN?.trim() ?? "";
  const chatId = secrets.TELEGRAM_CHAT_ID?.trim() ?? "";
  if (token !== "" || chatId !== "") {
    if (!/^\d{5,20}:[A-Za-z0-9_-]{30,64}$/u.test(token) || !/^-?\d{1,20}$/u.test(chatId)) {
      problems.push("TELEGRAM_BOT_TOKEN and a numeric TELEGRAM_CHAT_ID are both needed");
    } else {
      channels.push({
        name: "telegram",
        send: (text) =>
          postJson("telegram", `https://api.telegram.org/bot${token}/sendMessage`, { chat_id: chatId, text }),
      });
    }
  }

  if (channels.length === 0 && problems.length === 0) {
    problems.push("no alert channel is configured, so no alerts are sent");
  }
  return { channels, problem: problems.length === 0 ? null : problems.join("; ") };
}
