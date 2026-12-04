"use server";

import { revalidatePath } from "next/cache";
import { headers } from "next/headers";

import { isValidPaperUuid } from "@/lib/badge";
import {
  extractClientIp,
  isVerifiedAuthorForPaper,
  normalizeContactEmail,
  submitRemovalRequest,
} from "@/lib/removal";
import { createClient } from "@/lib/supabase/server";

/**
 * Server Actions for public paper removal requests (web-panel R10.3-R10.5, R10.9, R10.10).
 *
 * The requester identity always comes from the server Supabase session, and the IP address is
 * hashed with `REMOVAL_IP_SALT` inside `lib/removal.ts` before invoking `public.request_removal`.
 */

export type RemovalEligibility = {
  signedIn: boolean;
  isVerifiedAuthor: boolean;
};

export type RemovalActionResult =
  | { status: "accepted_author"; message: string }
  | { status: "pending"; message: string }
  | { status: "rate_limited"; message: string }
  | { status: "invalid_email"; message: string }
  | { status: "not_found"; message: string }
  | { status: "error"; message: string };

/** Check whether the current session user is a verified author of `paperId`. */
export async function checkRemovalEligibility(paperId: string): Promise<RemovalEligibility> {
  if (!isValidPaperUuid(paperId)) {
    return { signedIn: false, isVerifiedAuthor: false };
  }

  try {
    const supabase = await createClient();
    const {
      data: { user },
      error,
    } = await supabase.auth.getUser();
    if (error || !user) {
      return { signedIn: false, isVerifiedAuthor: false };
    }
    const isVerifiedAuthor = await isVerifiedAuthorForPaper(paperId, user.id);
    return { signedIn: true, isVerifiedAuthor };
  } catch {
    return { signedIn: false, isVerifiedAuthor: false };
  }
}

/** Submit a removal request for `paperId` using the server session and request IP headers. */
export async function requestRemovalAction(
  paperId: string,
  rawContactEmail: string,
): Promise<RemovalActionResult> {
  if (!isValidPaperUuid(paperId)) {
    return { status: "not_found", message: "This paper is not on the public board." };
  }

  let requesterUserId: string | null = null;
  try {
    const supabase = await createClient();
    const {
      data: { user },
      error,
    } = await supabase.auth.getUser();
    if (!error && user) {
      requesterUserId = user.id;
    }
  } catch {
    requesterUserId = null;
  }

  const contactEmail = normalizeContactEmail(rawContactEmail);
  if (!contactEmail) {
    const verifiedAuthor =
      requesterUserId !== null && (await isVerifiedAuthorForPaper(paperId, requesterUserId));
    if (!verifiedAuthor) {
      return {
        status: "invalid_email",
        message: "Enter an address like name@example.org.",
      };
    }
  }

  const requestHeaders = await headers();
  const ip = extractClientIp(requestHeaders);

  let outcome;
  try {
    outcome = await submitRemovalRequest({
      paperId,
      requesterUserId,
      contactEmail,
      ip,
    });
  } catch {
    return {
      status: "error",
      message: "Could not submit your removal request right now. Try again later.",
    };
  }

  switch (outcome.status) {
    case "accepted_author":
      revalidatePath(`/p/${paperId}`);
      revalidatePath("/explore");
      revalidatePath("/");
      return {
        status: "accepted_author",
        message:
          "Your verified ORCID matches an author of this paper. The page has been removed from the public board.",
      };
    case "pending":
      revalidatePath("/operator/removals");
      return {
        status: "pending",
        message:
          "Your removal request has been recorded. The page stays up until an operator reviews it.",
      };
    case "rate_limited":
      return {
        status: "rate_limited",
        message: "Too many requests today",
      };
    case "contact_required":
      return {
        status: "invalid_email",
        message: "Enter an address like name@example.org.",
      };
    case "not_found":
      return {
        status: "not_found",
        message: "This paper is not on the public board.",
      };
    default:
      return {
        status: "error",
        message: "Could not submit your removal request right now. Try again later.",
      };
  }
}
