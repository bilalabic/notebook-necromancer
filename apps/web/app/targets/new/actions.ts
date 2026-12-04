"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";

import {
  checkDestination,
  isChannel,
  isFrequency,
  isTargetType,
  kindText,
  tabFor,
  TYPE_LABEL,
} from "@/components/targets/detect-format";
import { dailyLimitDate, enqueue, enqueueNoticeText } from "@/lib/enqueue";
import { serverEnv } from "@/lib/env";
import { classify } from "@/lib/inputs";
import { createAdminClient } from "@/lib/supabase/admin";
import { createClient } from "@/lib/supabase/server";
import type { AddTargetState, ChannelType, Frequency, TargetType } from "@/lib/types";

const TELEGRAM_NUMERIC_ID = /^-?\d{1,20}$/;

function field(formData: FormData, name: string): string {
  const value = formData.get(name);
  return typeof value === "string" ? value.trim() : "";
}

type ParsedTargetInput =
  | { ok: true; identifier: string; notebookUrl: string | null }
  | { ok: false; message: string };

function parseTargetIdentifier(type: TargetType, rawQuery: string): ParsedTargetInput {
  const query = rawQuery.trim();
  if (query === "") {
    return {
      ok: false,
      message:
        type === "paper"
          ? "Enter a DOI, an arXiv ID or a link to a notebook on GitHub, Kaggle or Colab."
          : type === "person"
            ? "Enter an ORCID iD or a GitHub profile address."
            : "Enter a ROR ID or name.",
    };
  }

  const classified = classify(query);

  if (type === "paper") {
    if (classified.kind === "doi" || classified.kind === "arxiv") {
      return { ok: true, identifier: classified.value, notebookUrl: null };
    }
    if (classified.kind === "notebook") {
      return { ok: true, identifier: classified.url, notebookUrl: classified.url };
    }
    if (classified.kind === "orcid" || classified.kind === "github_profile") {
      return {
        ok: false,
        message: `That is ${kindText(classified.kind)}. Use the ${TYPE_LABEL.person} tab for it.`,
      };
    }
    if (classified.kind === "ror") {
      return {
        ok: false,
        message: `That is ${kindText("ror")}. Use the ${TYPE_LABEL.institution} tab for it.`,
      };
    }
    return {
      ok: false,
      message: "Enter a DOI, an arXiv ID or a link to a notebook on GitHub, Kaggle or Colab.",
    };
  }

  if (type === "person") {
    if (classified.kind === "orcid") {
      return { ok: true, identifier: classified.value, notebookUrl: null };
    }
    if (classified.kind === "github_profile") {
      // Resolver's classify_input matches full GitHub profile URLs (https://github.com/<login>).
      return {
        ok: true,
        identifier: `https://github.com/${classified.login}`,
        notebookUrl: null,
      };
    }
    if (classified.kind === "invalid" && classified.reason === "invalid_orcid") {
      return {
        ok: false,
        message:
          "That has the shape of an ORCID iD, but its last character does not match. Check it for a typo.",
      };
    }
    if (classified.kind === "doi" || classified.kind === "arxiv" || classified.kind === "notebook") {
      const detectedKind = classified.kind === "notebook" ? "notebook_url" : classified.kind;
      const targetTab = tabFor(detectedKind) ?? "paper";
      return {
        ok: false,
        message: `That is ${kindText(detectedKind)}. Use the ${TYPE_LABEL[targetTab]} tab for it.`,
      };
    }
    if (classified.kind === "ror") {
      return {
        ok: false,
        message: `That is ${kindText("ror")}. Use the ${TYPE_LABEL.institution} tab for it.`,
      };
    }
    return {
      ok: false,
      message: "Enter an ORCID iD or a GitHub profile address.",
    };
  }

  return {
    ok: false,
    message: "Use the Paper or Person tab to add an identifier directly.",
  };
}

function validateChannelDestination(channel: ChannelType, destination: string): string | null {
  if (channel === "none") return null;
  const baseProblem = checkDestination(channel, destination);
  if (baseProblem) return baseProblem;
  // R8.8: Telegram chat IDs stored for the engine notifier are optionally negative integers.
  if (channel === "telegram" && !TELEGRAM_NUMERIC_ID.test(destination.trim())) {
    return "Enter a numeric Telegram chat ID such as -1001234567890.";
  }
  return null;
}

/**
 * Create a Paper or Person target under the signed-in user's RLS session and enqueue
 * `resolve_target` through `lib/enqueue.ts` (web-panel R6, R8, R17, R18).
 */
export async function addTarget(
  _previous: AddTargetState,
  formData: FormData,
): Promise<AddTargetState> {
  const typeRaw = field(formData, "type");
  const linkRaw = field(formData, "linkFrequency") || "weekly";
  const codeRaw = field(formData, "codeFrequency") || "monthly";
  const channelRaw = field(formData, "channel") || "none";
  const query = field(formData, "query");
  const destination = field(formData, "destination");

  if (!isTargetType(typeRaw)) {
    return {
      status: "invalid",
      field: "query",
      message: "Choose what to monitor: paper, person, institution or sub-unit.",
    };
  }
  const type: TargetType = typeRaw;

  const parsed = parseTargetIdentifier(type, query);
  if (!parsed.ok) {
    return { status: "invalid", field: "query", message: parsed.message };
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
      field: "destination",
      message: "Choose Slack, Telegram, Discord or None.",
    };
  }
  const channel: ChannelType = channelRaw;
  const destinationProblem = validateChannelDestination(channel, destination);
  if (destinationProblem) {
    return { status: "invalid", field: "destination", message: destinationProblem };
  }

  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) {
    redirect("/sign-in?next=%2Ftargets%2Fnew");
  }

  const { data: inserted, error: insertError } = await supabase
    .from("targets")
    .insert({
      owner_id: user.id,
      type,
      identifier: parsed.identifier,
      notebook_url: parsed.notebookUrl,
      link_frequency: linkFrequency,
      code_frequency: codeFrequency,
    })
    .select("id")
    .single();

  if (insertError) {
    if (insertError.code === "23505") {
      return {
        status: "already_monitored",
        message: "Already monitored. This target is already in your list and nothing was added.",
      };
    }
    return {
      status: "invalid",
      field: "query",
      message: "Could not save this target right now. Please try again.",
    };
  }

  if (!inserted || typeof inserted.id !== "string") {
    return {
      status: "invalid",
      field: "query",
      message: "Could not save this target right now. Please try again.",
    };
  }

  const targetId = inserted.id;

  // Store notification destination through the service role only after the RLS insert proved access (R8.8).
  if (channel !== "none") {
    const admin = createAdminClient();
    const { data: destRow, error: destError } = await admin
      .from("channel_destinations")
      .insert({
        owner_id: user.id,
        channel,
        value: destination,
      })
      .select("id")
      .single();

    if (destError || !destRow || typeof destRow.id !== "string") {
      await supabase.from("targets").delete().eq("id", targetId);
      return {
        status: "invalid",
        field: "destination",
        message: "Could not save the notification destination. Nothing was added.",
      };
    }

    const { error: updateError } = await admin
      .from("targets")
      .update({
        channel,
        destination_id: destRow.id,
        destination_last4: destination.slice(-4),
      })
      .eq("id", targetId)
      .eq("owner_id", user.id);

    if (updateError) {
      await admin.from("channel_destinations").delete().eq("id", destRow.id);
      await supabase.from("targets").delete().eq("id", targetId);
      return {
        status: "invalid",
        field: "destination",
        message: "Could not link the notification destination. Nothing was added.",
      };
    }
  }

  const queued = await enqueue(supabase, {
    kind: "resolve_target",
    target_id: targetId,
  });

  revalidatePath("/targets");

  if ("error" in queued) {
    return {
      status: "invalid",
      field: "query",
      message: "The target was saved, but the engine could not accept the resolution request.",
    };
  }

  if (queued.status === "refused") {
    return {
      status: "invalid",
      field: "query",
      message: enqueueNoticeText(queued).description,
    };
  }

  if (queued.reason === "daily_limit") {
    return {
      status: "daily_limit",
      targetId,
      runOn: dailyLimitDate(queued.earliest_run_at),
      message: enqueueNoticeText(queued).description,
    };
  }

  return {
    status: "queued",
    targetId,
    message:
      "Queued. The engine resolves the identifier next. The title and the first check appear once it has.",
  };
}
