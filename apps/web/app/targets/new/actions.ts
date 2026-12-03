"use server";

import { demoTargets } from "@/lib/demo";
import type { AddTargetState, ChannelType, TargetType } from "@/lib/types";
import {
  checkDestination,
  checkQuery,
  isChannel,
  isFrequency,
  isTargetType,
} from "@/components/targets/detect-format";

/**
 * Stub Server Action for the add-target form. It validates the input again on the server, then
 * answers with a state; no network call, no database, nothing is stored. The later web-panel
 * step replaces the body with the real `add_target` call and keeps the return type.
 *
 * Rules the stub follows so every form state can be reached:
 * - invalid: the format check or the destination check fails.
 * - already_monitored: the identifier or name matches a target in the demo fixtures.
 * - daily_limit: more than DAILY_LIMIT new targets in one server process on one UTC day.
 * - queued: everything else.
 */

const DAILY_LIMIT = 10;
const queuedPerDay = new Map<string, number>();

function field(formData: FormData, name: string): string {
  const value = formData.get(name);
  return typeof value === "string" ? value.trim() : "";
}

function utcDate(offsetDays: number): string {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() + offsetDays);
  return d.toISOString().slice(0, 10);
}

function slug(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 40);
}

export async function addTarget(
  _previous: AddTargetState,
  formData: FormData,
): Promise<AddTargetState> {
  const typeRaw = field(formData, "type");
  const linkRaw = field(formData, "linkFrequency");
  const codeRaw = field(formData, "codeFrequency");
  const channelRaw = field(formData, "channel") || "none";
  const query = field(formData, "query");
  const destination = field(formData, "destination");

  if (!isTargetType(typeRaw)) {
    return { status: "invalid", field: "query", message: "Choose what to monitor: paper, person, institution or sub-unit." };
  }
  const type: TargetType = typeRaw;

  const checked = checkQuery(type, query);
  if (!checked.ok) {
    return { status: "invalid", field: "query", message: checked.message };
  }

  if (!isFrequency(linkRaw)) {
    return { status: "invalid", field: "linkFrequency", message: "Choose how often the links are checked." };
  }
  if (!isFrequency(codeRaw)) {
    return { status: "invalid", field: "codeFrequency", message: "Choose how often the code is checked." };
  }

  if (!isChannel(channelRaw)) {
    return { status: "invalid", field: "destination", message: "Choose Slack, Telegram, Discord or None." };
  }
  const channel: ChannelType = channelRaw;
  const destinationProblem = checkDestination(channel, destination);
  if (destinationProblem) {
    return { status: "invalid", field: "destination", message: destinationProblem };
  }

  const normalized = checked.detected.normalized.toLowerCase();
  const existing = demoTargets.find(
    (t) => t.identifier.toLowerCase() === normalized || t.name.toLowerCase() === normalized,
  );
  if (existing) {
    return {
      status: "already_monitored",
      targetId: existing.id,
      message: `This target is already monitored (${existing.name}). Nothing was added.`,
    };
  }

  const today = utcDate(0);
  const count = queuedPerDay.get(today) ?? 0;
  if (count >= DAILY_LIMIT) {
    const runOn = utcDate(1);
    return {
      status: "daily_limit",
      runOn,
      message: `The limit of ${DAILY_LIMIT} new targets a day is reached. This request is held and runs on ${runOn}.`,
    };
  }
  queuedPerDay.set(today, count + 1);

  return {
    status: "queued",
    targetId: `queued-${type}-${slug(checked.detected.normalized)}`,
    message:
      "Queued. The engine resolves the identifier next. The title and the first check appear once it has.",
  };
}
