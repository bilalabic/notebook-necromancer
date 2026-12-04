import type { ChannelType } from "@/lib/types";

/** Notification channels that carry a stored destination value (web-panel R8.5, R8.8, R16.6). */
export type NotificationChannel = Exclude<ChannelType, "none">;

export const NOTIFICATION_CHANNELS: readonly NotificationChannel[] = [
  "slack",
  "telegram",
  "discord",
];

export const DESTINATION_META: Record<
  NotificationChannel,
  { label: string; hint: string; placeholder: string }
> = {
  slack: {
    label: "Slack webhook address",
    hint: "An incoming-webhook address on hooks.slack.com.",
    placeholder: "https://hooks.slack.com/services/...",
  },
  telegram: {
    label: "Telegram chat ID",
    hint: "An optionally negative numeric chat ID, such as -1001234567890.",
    placeholder: "-1001234567890",
  },
  discord: {
    label: "Discord webhook address",
    hint: "A webhook address on discord.com/api/webhooks.",
    placeholder: "https://discord.com/api/webhooks/...",
  },
};

const SLACK_PATH_RE = /^\/services\/[A-Za-z0-9_-]+(?:\/[A-Za-z0-9_-]+)+$/;
const DISCORD_PATH_RE = /^\/api\/webhooks\/\d+\/[A-Za-z0-9_-]+$/;
const TELEGRAM_CHAT_ID_RE = /^-?\d{1,20}$/;

export function isNotificationChannel(value: string): value is NotificationChannel {
  return (NOTIFICATION_CHANNELS as readonly string[]).includes(value);
}

function parseHttpsUrl(raw: string): URL | null {
  if (/\s/.test(raw)) return null;
  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    return null;
  }
  if (parsed.protocol !== "https:") return null;
  if (parsed.port !== "" || parsed.username !== "" || parsed.password !== "") return null;
  if (parsed.search !== "" || parsed.hash !== "") return null;
  return parsed;
}

/**
 * Validate a notification destination for Slack, Telegram or Discord (web-panel R8.8; design.md,
 * Channel destinations). Returns a plain-English error message when invalid, or `null` when valid.
 *
 * - Slack: `https://hooks.slack.com/services/...`
 * - Discord: `https://discord.com/api/webhooks/...` (or `discordapp.com`)
 * - Telegram: `^-?\d{1,20}$` (optionally negative integer)
 */
export function validateDestination(channel: NotificationChannel, value: string): string | null {
  const trimmed = value.trim();
  if (trimmed === "") {
    return `Enter the ${DESTINATION_META[channel].label}.`;
  }

  if (channel === "slack") {
    const parsed = parseHttpsUrl(trimmed);
    if (
      !parsed ||
      parsed.hostname.toLowerCase() !== "hooks.slack.com" ||
      !SLACK_PATH_RE.test(parsed.pathname)
    ) {
      return "Enter a Slack incoming webhook URL on https://hooks.slack.com/services/.";
    }
    return null;
  }

  if (channel === "discord") {
    const parsed = parseHttpsUrl(trimmed);
    const host = parsed?.hostname.toLowerCase();
    if (
      !parsed ||
      (host !== "discord.com" && host !== "discordapp.com") ||
      !DISCORD_PATH_RE.test(parsed.pathname)
    ) {
      return "Enter a Discord webhook URL on https://discord.com/api/webhooks/.";
    }
    return null;
  }

  if (!TELEGRAM_CHAT_ID_RE.test(trimmed)) {
    return "Enter a numeric Telegram chat ID such as -1001234567890.";
  }
  return null;
}

/**
 * Extract only the last 4 characters of a notification destination for safe display (web-panel R8.6).
 */
export function last4(value: string): string {
  const trimmed = value.trim();
  if (trimmed.length <= 4) return trimmed;
  return trimmed.slice(-4);
}
