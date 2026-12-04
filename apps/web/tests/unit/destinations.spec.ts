import { expect, test } from "@playwright/test";

import {
  isNotificationChannel,
  last4,
  validateDestination,
  type NotificationChannel,
} from "../../lib/destinations";

const VALID_CASES: readonly {
  channel: NotificationChannel;
  label: string;
  value: string;
  expectedLast4: string;
}[] = [
  {
    channel: "slack",
    label: "standard webhook",
    value: "https://hooks.slack.com/services/T00000000/B00000000/SyntheticToken1234",
    expectedLast4: "1234",
  },
  {
    channel: "slack",
    label: "trimmed webhook",
    value: "  https://hooks.slack.com/services/T01234567/B01234567/AbCd_Ef-9876  ",
    expectedLast4: "9876",
  },
  {
    channel: "discord",
    label: "discord.com webhook",
    value: "https://discord.com/api/webhooks/123456789012345678/SyntheticDiscordToken_ab99",
    expectedLast4: "ab99",
  },
  {
    channel: "discord",
    label: "discordapp.com legacy webhook",
    value: "https://discordapp.com/api/webhooks/987654321098765432/LegacyHostToken4321",
    expectedLast4: "4321",
  },
  {
    channel: "telegram",
    label: "negative group chat id",
    value: "-1001234567890",
    expectedLast4: "7890",
  },
  {
    channel: "telegram",
    label: "positive user chat id",
    value: "123456789",
    expectedLast4: "6789",
  },
  {
    channel: "telegram",
    label: "short numeric chat id",
    value: "42",
    expectedLast4: "42",
  },
  {
    channel: "telegram",
    label: "20-digit max numeric chat id",
    value: "12345678901234567890",
    expectedLast4: "7890",
  },
];

const INVALID_CASES: readonly {
  channel: NotificationChannel;
  value: string;
  label: string;
}[] = [
  { channel: "slack", value: "", label: "empty slack" },
  { channel: "slack", value: "   ", label: "whitespace slack" },
  {
    channel: "slack",
    value: "http://hooks.slack.com/services/T00000000/B00000000/Synthetic1234",
    label: "non-HTTPS slack",
  },
  {
    channel: "slack",
    value: "https://hooks.slack.com.evil.example/services/T00/B00/Synthetic1234",
    label: "spoofed slack subdomain",
  },
  {
    channel: "slack",
    value: "https://hooks.slack.com/other/T00000000/B00000000/Synthetic1234",
    label: "slack wrong path",
  },
  {
    channel: "slack",
    value: "https://hooks.slack.com/services/",
    label: "slack missing segments",
  },
  {
    channel: "slack",
    value: "https://hooks.slack.com/services/T00000000/B00000000/Synthetic1234?x=1",
    label: "slack query string",
  },
  {
    channel: "slack",
    value: "https://user:pass@hooks.slack.com/services/T00000000/B00000000/Synthetic1234",
    label: "slack embedded credentials",
  },
  { channel: "discord", value: "", label: "empty discord" },
  {
    channel: "discord",
    value: "http://discord.com/api/webhooks/123456/SyntheticToken",
    label: "non-HTTPS discord",
  },
  {
    channel: "discord",
    value: "https://evil.example/api/webhooks/123456/SyntheticToken",
    label: "wrong host discord",
  },
  {
    channel: "discord",
    value: "https://discord.com/api/webhooks/not-numeric/SyntheticToken",
    label: "non-numeric discord webhook id",
  },
  {
    channel: "discord",
    value: "https://discord.com/api/webhooks/123456/",
    label: "missing discord token",
  },
  {
    channel: "discord",
    value: "https://discord.com/api/webhooks/123456/SyntheticToken#frag",
    label: "discord fragment",
  },
  { channel: "telegram", value: "", label: "empty telegram" },
  { channel: "telegram", value: "@public_channel", label: "telegram username instead of integer" },
  { channel: "telegram", value: "-", label: "bare minus sign" },
  { channel: "telegram", value: "+123456", label: "leading plus sign" },
  { channel: "telegram", value: "123456789012345678901", label: "21 digits exceeds limit" },
  { channel: "telegram", value: "1234abc", label: "alphanumeric telegram" },
  { channel: "telegram", value: "123.45", label: "decimal telegram" },
];

test.describe("Covers web-panel R8, R8.9: channel destination validation and last-4 masking", () => {
  for (const { channel, label, value, expectedLast4 } of VALID_CASES) {
    test(`accepts valid ${channel} destination (${label})`, () => {
      expect(validateDestination(channel, value)).toBeNull();
      expect(last4(value)).toBe(expectedLast4);
    });
  }

  for (const { channel, value, label } of INVALID_CASES) {
    test(`rejects invalid ${channel} destination (${label})`, () => {
      const error = validateDestination(channel, value);
      expect(error).not.toBeNull();
      expect(error!.length).toBeGreaterThan(0);
    });
  }

  test("last4 never exposes more than four characters and trims whitespace", () => {
    expect(last4("")).toBe("");
    expect(last4("   ")).toBe("");
    expect(last4("9")).toBe("9");
    expect(last4("1234")).toBe("1234");
    expect(last4("  https://hooks.slack.com/services/T1/B2/Secret9999  ")).toBe("9999");
  });

  test("isNotificationChannel recognizes Slack, Telegram and Discord only", () => {
    expect(isNotificationChannel("slack")).toBe(true);
    expect(isNotificationChannel("telegram")).toBe(true);
    expect(isNotificationChannel("discord")).toBe(true);
    expect(isNotificationChannel("none")).toBe(false);
    expect(isNotificationChannel("email")).toBe(false);
  });
});
