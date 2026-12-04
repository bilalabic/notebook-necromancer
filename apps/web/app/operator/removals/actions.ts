"use server";

import { revalidatePath } from "next/cache";
import { notFound } from "next/navigation";

import { isValidPaperUuid } from "@/lib/badge";
import { createClient } from "@/lib/supabase/server";

/**
 * Operator review Server Actions for `/operator/removals` (web-panel R10.6, R10.7).
 *
 * Rechecks `users.is_operator` and updates `removal_requests` strictly through the operator's
 * user session so database RLS policies, column grants and transition triggers enforce access.
 */

export async function decideRemovalRequest(formData: FormData): Promise<void> {
  const requestId = String(formData.get("requestId") ?? "").trim();
  const decision = String(formData.get("decision") ?? "").trim();

  if (!isValidPaperUuid(requestId)) {
    return;
  }
  if (decision !== "accepted_operator" && decision !== "rejected") {
    return;
  }

  const supabase = await createClient();
  const {
    data: { user },
    error: authError,
  } = await supabase.auth.getUser();

  if (authError || !user) {
    notFound();
  }

  const { data: profile, error: profileError } = await supabase
    .from("users")
    .select("is_operator")
    .eq("id", user.id)
    .maybeSingle<{ is_operator: boolean }>();

  if (profileError || !profile?.is_operator) {
    notFound();
  }

  const { data: updated } = await supabase
    .from("removal_requests")
    .update({
      status: decision,
      decided_at: new Date().toISOString(),
      decided_by: user.id,
    })
    .eq("id", requestId)
    .eq("status", "pending")
    .select("id, paper_id")
    .maybeSingle<{ id: string; paper_id: string }>();

  revalidatePath("/operator/removals");
  revalidatePath("/explore");
  revalidatePath("/");
  if (updated?.paper_id) {
    revalidatePath(`/p/${updated.paper_id}`);
  }
}
