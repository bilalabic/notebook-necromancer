"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";

import {
  checkDestination,
  detectFormat,
  isChannel,
  isFrequency,
  isTargetType,
  kindText,
  tabFor,
  TYPE_LABEL,
} from "@/components/targets/detect-format";
import {
  dailyLimitDate,
  enqueue,
  enqueueNoticeText,
  type EnqueueResult,
} from "@/lib/enqueue";
import { serverEnv } from "@/lib/env";
import { classify } from "@/lib/inputs";
import { isUuid } from "@/lib/queries/institutions";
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

type ParsedInstitutionQuery =
  | { ok: true; name: string; rorId: string | null }
  | { ok: false; message: string };

function parseTargetIdentifier(type: "paper" | "person", rawQuery: string): ParsedTargetInput {
  const query = rawQuery.trim();
  if (query === "") {
    return {
      ok: false,
      message:
        type === "paper"
          ? "Enter a DOI, an arXiv ID or a link to a notebook on GitHub, Kaggle or Colab."
          : "Enter an ORCID iD or a GitHub profile address.",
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

function parseInstitutionSearchQuery(
  type: "institution" | "sub_unit",
  rawQuery: string,
): ParsedInstitutionQuery {
  const query = rawQuery.trim();
  const emptyMessage =
    type === "institution"
      ? "Enter a ROR ID or the institution's name."
      : "Enter a ROR ID or the institution's name to find its sub-units.";

  if (query === "") {
    return { ok: false, message: emptyMessage };
  }

  const classified = classify(query);
  if (classified.kind === "ror") {
    return { ok: true, name: classified.value, rorId: classified.value };
  }
  if (classified.kind === "doi" || classified.kind === "arxiv" || classified.kind === "notebook") {
    const detectedKind = classified.kind === "notebook" ? "notebook_url" : classified.kind;
    return {
      ok: false,
      message: `That is ${kindText(detectedKind)}. Use the ${TYPE_LABEL.paper} tab for it.`,
    };
  }
  if (classified.kind === "orcid" || classified.kind === "github_profile") {
    return {
      ok: false,
      message: `That is ${kindText(classified.kind)}. Use the ${TYPE_LABEL.person} tab for it.`,
    };
  }
  if (classified.kind === "invalid" && classified.reason === "invalid_orcid") {
    return {
      ok: false,
      message:
        "That has the shape of an ORCID iD, but its last character does not match. Check it for a typo.",
    };
  }

  const detected = detectFormat(query);
  if (detected.kind === "name") {
    return { ok: true, name: detected.normalized, rorId: null };
  }
  return { ok: false, message: emptyMessage };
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

function validatedFrequency(
  raw: string,
  allowed: readonly string[],
  fallback: Frequency,
): Frequency {
  if (isFrequency(raw) && allowed.includes(raw)) return raw;
  if (allowed.includes(fallback)) return fallback;
  const firstAllowed = allowed.find((item): item is Frequency => isFrequency(item));
  return firstAllowed ?? fallback;
}

/**
 * Handle submissions from `AddTargetTabs` for all four tabs:
 * - Paper and Person: create the target row under user RLS and enqueue `resolve_target` (R6).
 * - Institution and Sub-unit: enqueue `institution_search` and redirect to the candidate picker
 *   backed by `public.institution_candidates` (R7.1, R7.9).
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

  if (type === "institution" || type === "sub_unit") {
    const parsedSearch = parseInstitutionSearchQuery(type, query);
    if (!parsedSearch.ok) {
      return { status: "invalid", field: "query", message: parsedSearch.message };
    }

    const supabase = await createClient();
    const {
      data: { user },
    } = await supabase.auth.getUser();
    if (!user) {
      redirect(`/sign-in?next=${encodeURIComponent(`/targets/new?type=${type}`)}`);
    }

    // `enqueue_job` requires a non-blank `name` for `institution_search`; pass `ror_id` alongside
    // it when the user supplied a ROR ID so the resolver queries by ROR ID.
    const payload = parsedSearch.rorId
      ? { name: parsedSearch.name, ror_id: parsedSearch.rorId }
      : { name: parsedSearch.name };

    const queued = await enqueue(supabase, {
      kind: "institution_search",
      payload,
    });

    if ("error" in queued) {
      return {
        status: "invalid",
        field: "query",
        message: "The engine could not accept this institution search request.",
      };
    }

    if (queued.status === "refused") {
      return {
        status: "invalid",
        field: "query",
        message: enqueueNoticeText(queued).description,
      };
    }

    const params = new URLSearchParams({
      type,
      q: query,
      searchJob: queued.job_id,
      linkFrequency,
      codeFrequency,
    });
    if (queued.reason === "daily_limit") {
      params.set("dailyLimit", queued.earliest_run_at);
    }
    redirect(`/targets/new?${params.toString()}`);
  }

  const parsed = parseTargetIdentifier(type, query);
  if (!parsed.ok) {
    return { status: "invalid", field: "query", message: parsed.message };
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

export interface CreatedCandidateTarget {
  id: string;
  label: string;
  rorId: string | null;
}

export type CandidateActionState =
  | { status: "idle" }
  | { status: "error"; message: string }
  | { status: "already_monitored"; message: string; existingApprovalId?: string }
  | {
      status: "created";
      message: string;
      createdTargets: CreatedCandidateTarget[];
      skippedCount: number;
      enqueueResult?: EnqueueResult;
    };

/**
 * Create an `institution` target with the selected candidate's ROR ID and enqueue
 * `resolve_target` through `lib/enqueue.ts` (web-panel R7.2).
 */
export async function selectInstitutionTarget(
  _previous: CandidateActionState,
  formData: FormData,
): Promise<CandidateActionState> {
  const rorRaw = field(formData, "rorId");
  const candidateName = field(formData, "name");
  const env = serverEnv();
  const linkFrequency = validatedFrequency(
    field(formData, "linkFrequency"),
    env.linkFrequencies,
    "weekly",
  );
  const codeFrequency = validatedFrequency(
    field(formData, "codeFrequency"),
    env.codeFrequencies,
    "monthly",
  );

  const classified = classify(rorRaw);
  if (classified.kind !== "ror") {
    return { status: "error", message: "Selected institution does not have a valid ROR ID." };
  }
  const rorId = classified.value;

  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) {
    redirect("/sign-in?next=%2Ftargets%2Fnew%3Ftype%3Dinstitution");
  }

  const { data: inserted, error: insertError } = await supabase
    .from("targets")
    .insert({
      owner_id: user.id,
      type: "institution",
      identifier: rorId,
      ror_id: rorId,
      link_frequency: linkFrequency,
      code_frequency: codeFrequency,
    })
    .select("id")
    .single();

  if (insertError) {
    if (insertError.code === "23505") {
      return {
        status: "already_monitored",
        message: "Already monitored. This institution is already in your targets.",
      };
    }
    return {
      status: "error",
      message: "Could not save this institution right now. Please try again.",
    };
  }

  if (!inserted || typeof inserted.id !== "string") {
    return {
      status: "error",
      message: "Could not save this institution right now. Please try again.",
    };
  }

  const enqueueResult = await enqueue(supabase, {
    kind: "resolve_target",
    target_id: inserted.id,
  });

  revalidatePath("/targets");

  const label = candidateName || rorId;
  return {
    status: "created",
    message: `Added ${label} (${rorId}) and queued resolution.`,
    createdTargets: [{ id: inserted.id, label, rorId }],
    skippedCount: 0,
    enqueueResult,
  };
}

/**
 * Enqueue a second `institution_search` job by ROR ID to fetch faculties, departments and labs
 * under the selected parent institution on the Sub-unit tab (web-panel R7.3).
 */
export async function searchInstitutionChildren(
  _previous: CandidateActionState,
  formData: FormData,
): Promise<CandidateActionState> {
  const parentRorRaw = field(formData, "parentRor");
  const parentName = field(formData, "parentName");
  const searchJob = field(formData, "searchJob");
  const originalQuery = field(formData, "q");
  const env = serverEnv();
  const linkFrequency = validatedFrequency(
    field(formData, "linkFrequency"),
    env.linkFrequencies,
    "weekly",
  );
  const codeFrequency = validatedFrequency(
    field(formData, "codeFrequency"),
    env.codeFrequencies,
    "monthly",
  );

  const classified = classify(parentRorRaw);
  if (classified.kind !== "ror") {
    return { status: "error", message: "Selected institution does not have a valid ROR ID." };
  }
  const parentRor = classified.value;

  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) {
    redirect("/sign-in?next=%2Ftargets%2Fnew%3Ftype%3Dsub_unit");
  }

  // `enqueue_job` requires a non-blank `name` alongside `ror_id`; the resolver prioritizes `ror_id`
  // and lists child sub-units into `institution_candidates`.
  const queued = await enqueue(supabase, {
    kind: "institution_search",
    payload: {
      name: parentName || parentRor,
      ror_id: parentRor,
    },
  });

  if ("error" in queued) {
    return {
      status: "error",
      message: "The engine could not accept the sub-unit search request.",
    };
  }

  if (queued.status === "refused") {
    return {
      status: "error",
      message: enqueueNoticeText(queued).description,
    };
  }

  const params = new URLSearchParams({
    type: "sub_unit",
    childrenJob: queued.job_id,
    parentRor,
    linkFrequency,
    codeFrequency,
  });
  if (originalQuery) params.set("q", originalQuery);
  if (isUuid(searchJob)) params.set("searchJob", searchJob);
  if (parentName) params.set("parentName", parentName);
  if (queued.reason === "daily_limit") {
    params.set("childrenDailyLimit", queued.earliest_run_at);
  }

  redirect(`/targets/new?${params.toString()}`);
}

/**
 * Create one or more ROR-backed `sub_unit` targets from the checked rows of the second
 * `institution_search` job and enqueue `resolve_target` for each new target (web-panel R7.3, R7.4).
 */
export async function selectSubunitTargets(
  _previous: CandidateActionState,
  formData: FormData,
): Promise<CandidateActionState> {
  const parentRorRaw = field(formData, "parentRor");
  const parentClassified = parentRorRaw ? classify(parentRorRaw) : null;
  const parentRor = parentClassified?.kind === "ror" ? parentClassified.value : null;

  const env = serverEnv();
  const linkFrequency = validatedFrequency(
    field(formData, "linkFrequency"),
    env.linkFrequencies,
    "weekly",
  );
  const codeFrequency = validatedFrequency(
    field(formData, "codeFrequency"),
    env.codeFrequencies,
    "monthly",
  );

  const selectedValues = formData
    .getAll("subunit")
    .filter((entry): entry is string => typeof entry === "string" && entry.trim() !== "");

  const seen = new Set<string>();
  const rorSelections: { rorId: string; label: string }[] = [];
  for (const raw of selectedValues) {
    const [rawRor, ...nameParts] = raw.split("|");
    const classified = classify(rawRor ?? "");
    if (classified.kind !== "ror") continue;
    if (seen.has(classified.value)) continue;
    seen.add(classified.value);
    const label = nameParts.join("|").trim() || classified.value;
    rorSelections.push({ rorId: classified.value, label });
  }

  if (rorSelections.length === 0) {
    return { status: "error", message: "Select at least one sub-unit." };
  }

  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) {
    redirect("/sign-in?next=%2Ftargets%2Fnew%3Ftype%3Dsub_unit");
  }

  const createdTargets: CreatedCandidateTarget[] = [];
  let skippedCount = 0;
  let lastEnqueue: EnqueueResult | undefined;

  for (const item of rorSelections) {
    const { data: inserted, error: insertError } = await supabase
      .from("targets")
      .insert({
        owner_id: user.id,
        type: "sub_unit",
        identifier: item.rorId,
        ror_id: item.rorId,
        subunit_selection: parentRor,
        link_frequency: linkFrequency,
        code_frequency: codeFrequency,
      })
      .select("id")
      .single();

    if (insertError) {
      if (insertError.code === "23505") {
        skippedCount += 1;
        continue;
      }
      return {
        status: "error",
        message: "Could not save the selected sub-units right now. Please try again.",
      };
    }

    if (!inserted || typeof inserted.id !== "string") continue;

    lastEnqueue = await enqueue(supabase, {
      kind: "resolve_target",
      target_id: inserted.id,
    });
    createdTargets.push({ id: inserted.id, label: item.label, rorId: item.rorId });
  }

  revalidatePath("/targets");

  if (createdTargets.length === 0 && skippedCount > 0) {
    return {
      status: "already_monitored",
      message: "Already monitored. The selected sub-units are already in your targets.",
    };
  }

  const countText =
    createdTargets.length === 1
      ? `Added ${createdTargets[0].label} (${createdTargets[0].rorId}) and queued resolution.`
      : `Added ${createdTargets.length} sub-units and queued resolution for each.`;

  return {
    status: "created",
    message:
      skippedCount > 0
        ? `${countText} ${skippedCount} already monitored.`
        : countText,
    createdTargets,
    skippedCount,
    enqueueResult: lastEnqueue,
  };
}

/**
 * Create a non-ROR `sub_unit` target under a parent institution ROR ID, enqueue its initial
 * affiliation scan (`resolve_target`), and redirect to `/targets/[id]/approval` (web-panel R7.5).
 */
export async function createNamedSubunitTarget(
  _previous: CandidateActionState,
  formData: FormData,
): Promise<CandidateActionState> {
  const parentRorRaw = field(formData, "parentRor");
  const unitNameRaw = field(formData, "unitName").replace(/\s+/g, " ");
  const env = serverEnv();
  const linkFrequency = validatedFrequency(
    field(formData, "linkFrequency"),
    env.linkFrequencies,
    "weekly",
  );
  const codeFrequency = validatedFrequency(
    field(formData, "codeFrequency"),
    env.codeFrequencies,
    "monthly",
  );

  const parentClassified = classify(parentRorRaw);
  if (parentClassified.kind !== "ror") {
    return { status: "error", message: "Choose a parent institution with a valid ROR ID first." };
  }
  const parentRor = parentClassified.value;

  if (unitNameRaw.length < 2 || unitNameRaw.length > 120) {
    return {
      status: "error",
      message: "Enter the faculty, department or lab name (between 2 and 120 characters).",
    };
  }

  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) {
    redirect("/sign-in?next=%2Ftargets%2Fnew%3Ftype%3Dsub_unit");
  }

  const { data: inserted, error: insertError } = await supabase
    .from("targets")
    .insert({
      owner_id: user.id,
      type: "sub_unit",
      identifier: unitNameRaw,
      ror_id: null,
      // Worker's `PgTargetReader` reads `subunit_selection #>> '{}'` as the parent institution ROR ID.
      subunit_selection: parentRor,
      link_frequency: linkFrequency,
      code_frequency: codeFrequency,
    })
    .select("id")
    .single();

  if (insertError) {
    if (insertError.code === "23505") {
      const { data: existing } = await supabase
        .from("targets")
        .select("id")
        .eq("owner_id", user.id)
        .eq("type", "sub_unit")
        .eq("identifier", unitNameRaw)
        .maybeSingle();

      return {
        status: "already_monitored",
        message: "Already monitored. This sub-unit is already in your targets.",
        existingApprovalId: existing && typeof existing.id === "string" ? existing.id : undefined,
      };
    }
    return {
      status: "error",
      message: "Could not save this sub-unit right now. Please try again.",
    };
  }

  if (!inserted || typeof inserted.id !== "string") {
    return {
      status: "error",
      message: "Could not save this sub-unit right now. Please try again.",
    };
  }

  await enqueue(supabase, {
    kind: "resolve_target",
    target_id: inserted.id,
  });

  revalidatePath("/targets");
  redirect(`/targets/${inserted.id}/approval`);
}
