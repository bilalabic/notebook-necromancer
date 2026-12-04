"use server";

import { revalidatePath } from "next/cache";

import { isChannel, isFrequency } from "@/components/targets/detect-format";
import { last4, validateDestination } from "@/lib/destinations";
import { enqueue, type EnqueueResult } from "@/lib/enqueue";
import { serverEnv } from "@/lib/env";
import { createAdminClient } from "@/lib/supabase/admin";
import { createClient } from "@/lib/supabase/server";
import type { ChannelType, Frequency } from "@/lib/types";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export type TargetSettingsState =
  | { status: "idle" }
  | {
      status: "invalid";
      field: "linkFrequency" | "codeFrequency" | "channel" | "destination";
      message: string;
    }
  | { status: "error"; message: string }
  | {
      status: "saved";
      message: string;
      linkFrequency: Frequency;
      codeFrequency: Frequency;
      channel: ChannelType;
      destinationLast4: string | null;
    };

export type PaperCheckRequestType = "critical_cells" | "full_replication";

export type PaperCheckState =
  | { status: "idle" }
  | { status: "error"; message: string }
  | {
      status: "done";
      paperId: string;
      requestType: PaperCheckRequestType;
      result: EnqueueResult;
    };

type OwnedTargetRow = {
  id: string;
  owner_id: string;
  journal_space_id: string | null;
  channel: string | null;
  destination_id: string | null;
  destination_last4: string | null;
};

function field(formData: FormData, name: string): string {
  const value = formData.get(name);
  return typeof value === "string" ? value.trim() : "";
}

/**
 * Update a target's frequencies and notification channel (web-panel R8.2, R8.5, R8.6, R8.8, R8.9).
 *
 * Security model (design.md, Channel destinations):
 * 1. Read the target under the signed-in user's RLS session first to prove ownership.
 * 2. Update `link_frequency` and `code_frequency` under RLS.
 * 3. Write/delete `channel_destinations` and update `channel`/`destination_id`/`destination_last4`
 *    through `lib/supabase/admin.ts` only after the RLS read proved access. Choosing `none` clears
 *    all three columns on `targets` and deletes any previously stored destination row.
 */
export async function updateTargetSettings(
  _previous: TargetSettingsState,
  formData: FormData,
): Promise<TargetSettingsState> {
  const targetId = field(formData, "targetId");
  const linkRaw = field(formData, "linkFrequency");
  const codeRaw = field(formData, "codeFrequency");
  const channelRaw = field(formData, "channel") || "none";
  const destination = field(formData, "destination");

  if (!UUID_RE.test(targetId)) {
    return { status: "error", message: "Target not found." };
  }

  const env = serverEnv();
  if (!isFrequency(linkRaw) || !env.linkFrequencies.includes(linkRaw)) {
    return {
      status: "invalid",
      field: "linkFrequency",
      message: `Choose one of the allowed link-check frequencies (${env.linkFrequencies.join(", ")}).`,
    };
  }
  const linkFrequency: Frequency = linkRaw;

  if (!isFrequency(codeRaw) || !env.codeFrequencies.includes(codeRaw)) {
    return {
      status: "invalid",
      field: "codeFrequency",
      message: `Choose one of the allowed code-check frequencies (${env.codeFrequencies.join(", ")}).`,
    };
  }
  const codeFrequency: Frequency = codeRaw;

  if (!isChannel(channelRaw)) {
    return {
      status: "invalid",
      field: "channel",
      message: "Choose Slack, Telegram, Discord or None.",
    };
  }
  const channel: ChannelType = channelRaw;

  const supabase = await createClient();
  const {
    data: { user },
    error: authError,
  } = await supabase.auth.getUser();
  if (authError || !user) {
    return { status: "error", message: "Sign in to update target settings." };
  }

  // Step 1: prove target ownership via RLS before any admin destination write.
  const { data: target, error: readError } = await supabase
    .from("targets")
    .select("id, owner_id, journal_space_id, channel, destination_id, destination_last4")
    .eq("id", targetId)
    .maybeSingle<OwnedTargetRow>();

  if (readError || !target || target.owner_id !== user.id || target.journal_space_id !== null) {
    return { status: "error", message: "You can only update settings on your own targets." };
  }

  const keepingExistingDestination =
    channel !== "none" &&
    channel === target.channel &&
    target.destination_id !== null &&
    destination === "";

  if (channel !== "none" && !keepingExistingDestination) {
    const problem = validateDestination(channel, destination);
    if (problem) {
      return { status: "invalid", field: "destination", message: problem };
    }
  }

  // Step 2: update frequency columns under the user's RLS session.
  const { error: freqError } = await supabase
    .from("targets")
    .update({
      link_frequency: linkFrequency,
      code_frequency: codeFrequency,
    })
    .eq("id", target.id);

  if (freqError) {
    return { status: "error", message: "Could not save check frequencies. Please try again." };
  }

  // Step 3: update channel / destination via the service role (R8.8, R8.9).
  let savedLast4: string | null = target.destination_last4;

  if (channel === "none") {
    const admin = createAdminClient();
    const { error: clearError } = await admin
      .from("targets")
      .update({
        channel: null,
        destination_id: null,
        destination_last4: null,
      })
      .eq("id", target.id)
      .eq("owner_id", user.id);

    if (clearError) {
      return { status: "error", message: "Could not clear the notification channel." };
    }

    if (target.destination_id) {
      const { error: deleteError } = await admin
        .from("channel_destinations")
        .delete()
        .eq("id", target.destination_id)
        .eq("owner_id", user.id);
      if (deleteError) {
        return { status: "error", message: "Channel cleared, but the old destination could not be removed." };
      }
    }
    savedLast4 = null;
  } else if (!keepingExistingDestination) {
    const admin = createAdminClient();
    const { data: created, error: insertError } = await admin
      .from("channel_destinations")
      .insert({
        owner_id: user.id,
        channel,
        value: destination,
      })
      .select("id")
      .single();

    if (insertError || !created || typeof created.id !== "string") {
      return {
        status: "error",
        message: "Could not save the notification destination. Please try again.",
      };
    }

    const newDestId = created.id;
    const newLast4 = last4(destination);
    const { error: linkError } = await admin
      .from("targets")
      .update({
        channel,
        destination_id: newDestId,
        destination_last4: newLast4,
      })
      .eq("id", target.id)
      .eq("owner_id", user.id);

    if (linkError) {
      await admin.from("channel_destinations").delete().eq("id", newDestId);
      return {
        status: "error",
        message: "Could not link the notification destination. Please try again.",
      };
    }

    if (target.destination_id && target.destination_id !== newDestId) {
      await admin
        .from("channel_destinations")
        .delete()
        .eq("id", target.destination_id)
        .eq("owner_id", user.id);
    }
    savedLast4 = newLast4;
  }

  revalidatePath(`/targets/${target.id}`);
  revalidatePath("/targets");

  return {
    status: "saved",
    message: "Settings saved.",
    linkFrequency,
    codeFrequency,
    channel,
    destinationLast4: savedLast4,
  };
}

/**
 * Enqueue an on-demand level-2 critical-cell check or level-3 full replication for one paper of a
 * target (web-panel R8.3, R8.4, R8.7, R17.6, R18).
 */
export async function requestPaperCheck(
  _previous: PaperCheckState,
  formData: FormData,
): Promise<PaperCheckState> {
  const targetId = field(formData, "targetId");
  const paperId = field(formData, "paperId");
  const requestTypeRaw = field(formData, "requestType");

  if (!UUID_RE.test(targetId) || !UUID_RE.test(paperId)) {
    return { status: "error", message: "Invalid target or paper identifier." };
  }
  if (requestTypeRaw !== "critical_cells" && requestTypeRaw !== "full_replication") {
    return { status: "error", message: "Choose a critical-cell check or full replication." };
  }
  const requestType: PaperCheckRequestType = requestTypeRaw;

  const supabase = await createClient();
  const {
    data: { user },
    error: authError,
  } = await supabase.auth.getUser();
  if (authError || !user) {
    return { status: "error", message: "Sign in to request a check." };
  }

  try {
    const result =
      requestType === "critical_cells"
        ? await enqueue(supabase, {
            kind: "code_pulse",
            target_id: targetId,
            paper_id: paperId,
            level: 2,
          })
        : await enqueue(supabase, {
            kind: "full_replication",
            target_id: targetId,
            paper_id: paperId,
            level: 3,
          });

    revalidatePath(`/targets/${targetId}`);
    return {
      status: "done",
      paperId,
      requestType,
      result,
    };
  } catch {
    return { status: "error", message: "Could not enqueue this check right now. Please try again." };
  }
}
