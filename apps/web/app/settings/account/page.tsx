import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";
import { CircleAlertIcon } from "lucide-react";

import { BreakableText } from "@/components/common/BreakableText";
import { ErrorState } from "@/components/common/ErrorState";
import { SpecimenFields, type SpecimenField } from "@/components/common/SpecimenFields";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { createClient } from "@/lib/supabase/server";

// Dynamic auth-gated route: resolve session before rendering so signed-out visitors receive a real
// HTTP 307 redirect to `/sign-in?next=%2Fsettings%2Faccount` instead of a streamed 200 shell.
export const instant = false;

export const metadata: Metadata = {
  title: "Account",
  description: "View your sign-in method and link a verified ORCID iD to your account.",
};

type SearchParams = Record<string, string | string[] | undefined>;
type PageProps = { searchParams: Promise<SearchParams> };

type AccountErrorNotice = {
  title: string;
  description: string;
};

type UserRow = {
  id: string;
  sign_in_method: string;
  orcid: string | null;
};

const ERROR_NOTICES: Record<string, AccountErrorNotice> = {
  orcid_conflict: {
    title: "This ORCID iD is linked to another account",
    description:
      "Both accounts were left unchanged. Sign in with that other account to manage papers linked to this ORCID iD.",
  },
  orcid_failed: {
    title: "Could not link ORCID",
    description: "The ORCID verification did not finish. Try linking your ORCID iD again.",
  },
};

const METHOD_LABELS: Record<string, string> = {
  orcid: "ORCID",
  github: "GitHub",
  google: "Google",
  email: "Email link",
};

function firstParam(value: string | string[] | undefined): string | null {
  if (typeof value === "string") return value;
  if (Array.isArray(value) && value.length > 0) return value[0] ?? null;
  return null;
}

function formatSignInMethod(method: string): string {
  return METHOD_LABELS[method] ?? method;
}

function isPlaceholderOrcidEmail(email: string | undefined): boolean {
  return typeof email === "string" && email.toLowerCase().endsWith("@orcid.invalid");
}

/** Account settings screen (web-panel R3): verified ORCID linking and Person target handoff. */
export default async function AccountSettingsPage({ searchParams }: PageProps) {
  const supabase = await createClient();
  const {
    data: { user },
    error: authError,
  } = await supabase.auth.getUser();

  if (authError || !user) {
    redirect("/sign-in?next=%2Fsettings%2Faccount");
  }

  const params = await searchParams;
  const errorKey = firstParam(params.error);
  const errorNotice = errorKey ? (ERROR_NOTICES[errorKey] ?? null) : null;

  const { data: profile, error: profileError } = await supabase
    .from("users")
    .select("id, sign_in_method, orcid")
    .eq("id", user.id)
    .maybeSingle<UserRow>();

  if (profileError || !profile) {
    return (
      <div className="wrap pt-8 pb-12 lg:pt-10">
        <h1 className="text-2xl font-semibold">Account</h1>
        <p className="mt-3 max-w-[var(--measure)] text-ink-soft">
          Your sign-in method and verified ORCID iD. Linking your ORCID lets the panel match your
          papers and confirm authorship on removal requests.
        </p>
        <ErrorState
          level={2}
          title="Could not load account details"
          homeHref="/explore"
          homeLabel="Back to the board"
          className="px-0 py-10 sm:py-12"
        >
          <p>
            Your session is active, but your account record could not be read right now. Reload the
            page to try again.
          </p>
        </ErrorState>
      </div>
    );
  }

  let existingPersonTargetId: string | null = null;
  if (profile.orcid) {
    const { data: personTarget } = await supabase
      .from("targets")
      .select("id")
      .eq("owner_id", user.id)
      .eq("type", "person")
      .eq("identifier", profile.orcid)
      .maybeSingle<{ id: string }>();
    existingPersonTargetId = personTarget?.id ?? null;
  }

  const fields: SpecimenField[] = [];
  if (user.email && !isPlaceholderOrcidEmail(user.email)) {
    fields.push({
      label: "Email",
      value: <BreakableText text={user.email} />,
      mono: true,
    });
  } else {
    fields.push({
      label: "Email",
      value: <span className="text-ink-soft">None (ORCID-only account)</span>,
    });
  }

  fields.push({
    label: "Sign-in",
    value: formatSignInMethod(profile.sign_in_method),
  });

  fields.push(
    profile.orcid
      ? {
          label: "ORCID",
          value: <BreakableText text={profile.orcid} />,
          mono: true,
        }
      : {
          label: "ORCID",
          value: <span className="text-ink-soft">Not linked</span>,
        },
  );

  const linkHref = "/auth/orcid/start?mode=link&next=%2Fsettings%2Faccount";
  const prefillPersonHref = profile.orcid
    ? `/targets/new?type=person&q=${encodeURIComponent(profile.orcid)}`
    : null;

  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <h1 className="text-2xl font-semibold">Account</h1>
      <p className="mt-3 max-w-[var(--measure)] text-ink-soft">
        Your sign-in method and verified ORCID iD. Linking your ORCID lets the panel match your
        papers and confirm authorship on removal requests.
      </p>

      <div className="mt-6 grid max-w-[38rem] gap-6">
        {errorNotice ? (
          <Alert variant="destructive">
            <CircleAlertIcon aria-hidden="true" />
            <AlertTitle>{errorNotice.title}</AlertTitle>
            <AlertDescription>{errorNotice.description}</AlertDescription>
          </Alert>
        ) : null}

        <Card>
          <CardHeader>
            <CardTitle>
              <h2>Account details</h2>
            </CardTitle>
            <CardDescription>
              Your verified ORCID iD is stored only after completing ORCID sign-in.
            </CardDescription>
          </CardHeader>

          <CardContent className="grid gap-5">
            <SpecimenFields fields={fields} />

            {profile.orcid ? (
              <p className="text-sm text-ink-soft">
                Your ORCID iD is verified on this account and used to recognise your papers.
              </p>
            ) : (
              <div className="flex flex-wrap items-center gap-3 pt-1">
                <Button asChild>
                  <a href={linkHref}>Link ORCID iD</a>
                </Button>
                <p className="max-w-[42ch] text-sm text-ink-soft">
                  Opens ORCID to verify your iD and attach it to this account.
                </p>
              </div>
            )}
          </CardContent>
        </Card>

        {profile.orcid && prefillPersonHref && !existingPersonTargetId ? (
          <Card>
            <CardHeader>
              <CardTitle>
                <h2>Monitor your papers</h2>
              </CardTitle>
              <CardDescription>
                You do not have a Person target for your linked ORCID iD yet.
              </CardDescription>
            </CardHeader>
            <CardContent className="flex flex-wrap items-center gap-3">
              <Button asChild>
                <Link href={prefillPersonHref}>Add Person target</Link>
              </Button>
              <p className="max-w-[42ch] text-sm text-ink-soft">
                Opens the add-target form prefilled with your ORCID iD.
              </p>
            </CardContent>
          </Card>
        ) : null}

        {profile.orcid && existingPersonTargetId ? (
          <Card>
            <CardHeader>
              <CardTitle>
                <h2>Monitored papers</h2>
              </CardTitle>
              <CardDescription>
                Your linked ORCID iD is already monitored as a Person target.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <Button asChild variant="outline">
                <Link href={`/targets/${existingPersonTargetId}`}>View Person target</Link>
              </Button>
            </CardContent>
          </Card>
        ) : null}
      </div>
    </div>
  );
}
