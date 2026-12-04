import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";

import { EmptyState } from "@/components/common/EmptyState";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { plural } from "@/lib/format";
import { listEditorSpaces, type JournalSpaceSummary } from "@/lib/queries/spaces";
import { createClient } from "@/lib/supabase/server";
import type { ChannelType } from "@/lib/types";

export const instant = false;

export const metadata: Metadata = {
  title: "Journal spaces",
  description:
    "Confidential editorial spaces assigned to your account for reviewing manuscript code checks.",
};

const CHANNEL_TEXT: Record<ChannelType, string> = {
  slack: "Slack",
  telegram: "Telegram",
  discord: "Discord",
  none: "Not configured",
};

function formatChannel(space: JournalSpaceSummary): React.ReactNode {
  if (space.channel === "none") {
    return <span className="text-ink-soft">{CHANNEL_TEXT.none}</span>;
  }
  if (space.destinationLast4) {
    return (
      <>
        {CHANNEL_TEXT[space.channel]} ending in{" "}
        <code className="font-mono text-sm text-ink">{space.destinationLast4}</code>
      </>
    );
  }
  return CHANNEL_TEXT[space.channel];
}

/**
 * Journal spaces index (web-panel R16): lists spaces where the signed-in user is in
 * `journal_space_editors`. Offers no add-editor control (R16.7).
 */
export default async function JournalSpacesPage() {
  const supabase = await createClient();
  const {
    data: { user },
    error: authError,
  } = await supabase.auth.getUser();

  if (authError || !user) {
    redirect("/sign-in?next=%2Fspaces");
  }

  const spaces = await listEditorSpaces(supabase, user.id);

  return (
    <div className="wrap pt-8 pb-12 lg:pt-10">
      <h1 className="text-2xl font-semibold">Journal spaces</h1>
      <p className="mt-3 max-w-[var(--measure)] text-ink-soft">
        Confidential spaces for manuscript submissions. Each space is visible only to its assigned
        editors; submissions here never appear on any public board, paper page or badge.
      </p>

      {spaces.length === 0 ? (
        <EmptyState title="No journal spaces assigned" className="mt-8">
          <p>
            You are not listed as an editor for any journal space. Editors are assigned by an
            operator outside the panel.
          </p>
        </EmptyState>
      ) : (
        <div className="mt-8 min-w-0">
          <p role="status" className="mb-3 text-sm text-ink-soft tabular-nums">
            {plural(spaces.length, "journal space")}
          </p>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Journal space</TableHead>
                <TableHead scope="col">Confidential submissions</TableHead>
                <TableHead scope="col">Notification channel</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {spaces.map((space) => (
                <TableRow key={space.id}>
                  <TableCell className="min-w-[14rem]">
                    <Link href={`/spaces/${space.id}`} className="link font-medium">
                      {space.name}
                    </Link>
                  </TableCell>
                  <TableCell className="whitespace-nowrap tabular-nums">
                    {plural(space.submissionCount, "submission")}
                  </TableCell>
                  <TableCell className="min-w-[12rem]">{formatChannel(space)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  );
}
