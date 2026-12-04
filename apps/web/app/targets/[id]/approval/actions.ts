"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";

import { enqueue, type EnqueueResult } from "@/lib/enqueue";
import { isUuid } from "@/lib/queries/institutions";
import { createClient } from "@/lib/supabase/server";

export type ApprovalActionState =
  | { status: "idle" }
  | { status: "error"; message: string }
  | {
      status: "decided";
      decision: "approved" | "rejected";
      enqueueResult?: EnqueueResult;
    };

function field(formData: FormData, name: string): string {
  const value = formData.get(name);
  return typeof value === "string" ? value.trim() : "";
}

/**
 * Record the owner's one-time whole-list approval or rejection for a non-ROR sub-unit target
 * (web-panel R7.5-R7.8, R7.10).
 *
 * Approving inserts `subunit_approvals(decision='approved')` under the user's RLS session and
 * enqueues `resolve_target`. Rejecting inserts `decision='rejected'` and enqueues no job; the
 * database trigger `subunit_approvals_apply_decision` sets `targets.active = false`.
 */
export async function decideSubunitApproval(
  _previous: ApprovalActionState,
  formData: FormData,
): Promise<ApprovalActionState> {
  const targetId = field(formData, "targetId");
  const decisionRaw = field(formData, "decision");

  if (!isUuid(targetId)) {
    return { status: "error", message: "Invalid sub-unit target." };
  }
  if (decisionRaw !== "approved" && decisionRaw !== "rejected") {
    return { status: "error", message: "Choose Approve or Reject." };
  }
  const decision: "approved" | "rejected" = decisionRaw;

  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();
  if (!user) {
    redirect(`/sign-in?next=${encodeURIComponent(`/targets/${targetId}/approval`)}`);
  }

  const { data: targetRow, error: targetError } = await supabase
    .from("targets")
    .select("id")
    .eq("id", targetId)
    .eq("owner_id", user.id)
    .eq("type", "sub_unit")
    .maybeSingle();

  if (targetError || !targetRow) {
    return { status: "error", message: "Sub-unit target not found." };
  }

  const { error: insertError } = await supabase.from("subunit_approvals").insert({
    target_id: targetId,
    decision,
    decided_by: user.id,
  });

  if (insertError) {
    if (insertError.code === "23505") {
      revalidatePath(`/targets/${targetId}/approval`);
      revalidatePath("/targets");
      return {
        status: "error",
        message: "A decision has already been recorded for this sub-unit.",
      };
    }
    return {
      status: "error",
      message: "Could not save your decision right now. Please try again.",
    };
  }

  if (decision === "approved") {
    const enqueueResult = await enqueue(supabase, {
      kind: "resolve_target",
      target_id: targetId,
    });
    revalidatePath(`/targets/${targetId}/approval`);
    revalidatePath("/targets");
    return { status: "decided", decision: "approved", enqueueResult };
  }

  // Rejection triggers `apply_subunit_decision` in Postgres (`targets.active = false`) and
  // enqueues no job (web-panel R7.7).
  revalidatePath(`/targets/${targetId}/approval`);
  revalidatePath("/targets");
  return { status: "decided", decision: "rejected" };
}
