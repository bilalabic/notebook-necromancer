"use server";

import { revalidatePath } from "next/cache";

import {
  isNotificationChannel,
  last4,
  validateDestination,
  type NotificationChannel,
} from "@/lib/destinations";
import { createAdminClient } from "@/lib/supabase/admin";
import { createClient } from "@/lib/supabase/server";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export type SpaceChannelState =
  | { status: "idle" }
  | {
      status: "invalid";
      field: "channel" | "destination";
      message: string;
    }
  | { status: "error"; message: string }
  | {
      status: "saved";
      message: string;
      channel: NotificationChannel;
      destinationLast4: string;
    };

type SpaceRow = {
  id: string;
  channel: string | null;
  destination_id: string | null;
  destination_last4: string | null;
};

function field(formData: FormData, name: string): string {
  const value = formData.get(name);
  return typeof value === "string" ? value.trim() : "";
}

/**
 * Update a journal space's notification channel and destination (web-panel R16.5, R16.6, R8.6,
 * R8.8).
 *
 * Security model (design.md, Channel destinations):
 * 1. Prove the signed-in user is an editor of the space via RLS reads on `journal_space_editors`
 *    and `journal_spaces` before any service-role write.
 * 2. Validate Slack, Telegram or Discord destination form via `lib/destinations.ts`.
 * 3. Write `channel_destinations` and update `journal_spaces.channel`, `destination_id` and
 *    `destination_last4` with `lib/supabase/admin.ts`, removing any replaced destination row.
 */
export async function updateSpaceChannel(
  _previous: SpaceChannelState,
  formData: FormData,
): Promise<SpaceChannelState> {
  const spaceId = field(formData, "spaceId");
  const channelRaw = field(formData, "channel");
  const destination = field(formData, "destination");

  if (!UUID_RE.test(spaceId)) {
    return { status: "error", message: "Journal space not found." };
  }

  if (!isNotificationChannel(channelRaw)) {
    return {
      status: "invalid",
      field: "channel",
      message: "Choose Slack, Telegram or Discord.",
    };
  }
  const channel: NotificationChannel = channelRaw;

  const supabase = await createClient();
  const {
    data: { user },
    error: authError,
  } = await supabase.auth.getUser();
  if (authError || !user) {
    return { status: "error", message: "Sign in to update this journal space." };
  }

  // Step 1: prove editor access via RLS before any admin destination write.
  const [memberRes, spaceRes] = await Promise.all([
    supabase
      .from("journal_space_editors")
      .select("space_id")
      .eq("space_id", spaceId)
      .eq("user_id", user.id)
      .maybeSingle(),
    supabase
      .from("journal_spaces")
      .select("id, channel, destination_id, destination_last4")
      .eq("id", spaceId)
      .maybeSingle<SpaceRow>(),
  ]);

  if (memberRes.error || !memberRes.data || spaceRes.error || !spaceRes.data) {
    return {
      status: "error",
      message: "Only an editor of this journal space can update its notification channel.",
    };
  }

  const space = spaceRes.data;
  const keepingExisting =
    channel === space.channel && space.destination_id !== null && destination === "";

  if (keepingExisting) {
    return {
      status: "saved",
      message: "Notification channel saved.",
      channel,
      destinationLast4: space.destination_last4 ?? "",
    };
  }

  const problem = validateDestination(channel, destination);
  if (problem) {
    return { status: "invalid", field: "destination", message: problem };
  }

  // Step 2: store destination in channel_destinations and update journal_spaces via service role.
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
  const { error: updateError } = await admin
    .from("journal_spaces")
    .update({
      channel,
      destination_id: newDestId,
      destination_last4: newLast4,
    })
    .eq("id", space.id);

  if (updateError) {
    await admin.from("channel_destinations").delete().eq("id", newDestId);
    return {
      status: "error",
      message: "Could not link the notification destination to this space. Please try again.",
    };
  }

  if (space.destination_id && space.destination_id !== newDestId) {
    await admin.from("channel_destinations").delete().eq("id", space.destination_id);
  }

  revalidatePath(`/spaces/${space.id}`);
  revalidatePath("/spaces");

  return {
    status: "saved",
    message: "Notification channel saved.",
    channel,
    destinationLast4: newLast4,
  };
}
