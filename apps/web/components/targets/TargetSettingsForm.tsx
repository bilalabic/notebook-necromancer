"use client";

import { startTransition, useActionState, useEffect, useId, useRef, useState } from "react";
import { CircleAlertIcon, CircleCheckIcon } from "lucide-react";

import type {
  PaperCheckState,
  TargetSettingsState,
} from "@/app/targets/[id]/actions";
import { QueuedNotice } from "@/components/common/QueuedNotice";
import { CHANNELS, FREQUENCIES, isChannel, isFrequency } from "@/components/targets/detect-format";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { DESTINATION_META, validateDestination } from "@/lib/destinations";
import type { EnqueueResult } from "@/lib/enqueue";
import type { TargetPaperCheckJob } from "@/lib/queries/targets";
import type { ChannelType, Frequency } from "@/lib/types";
import { cn } from "@/lib/utils";

const IDLE_SETTINGS: TargetSettingsState = { status: "idle" };
const IDLE_CHECK: PaperCheckState = { status: "idle" };

const FREQUENCY_LABEL: Record<Frequency, string> = Object.fromEntries(
  FREQUENCIES.map((item) => [item.value, item.label]),
) as Record<Frequency, string>;

function FieldError({ id, children }: { id: string; children: React.ReactNode }) {
  return (
    <p id={id} className="flex items-start gap-2 text-sm text-rose">
      <CircleAlertIcon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
      <span>
        <span className="sr-only">Problem: </span>
        {children}
      </span>
    </p>
  );
}

export interface ChannelFieldsProps {
  channel: ChannelType;
  onChannelChange: (next: ChannelType) => void;
  destination: string;
  onDestinationChange: (next: string) => void;
  /** Currently stored channel on the server, used with `savedLast4` for masked display (R8.6). */
  savedChannel?: ChannelType;
  /** Only the last 4 characters of a stored destination (never the full secret). */
  savedLast4?: string | null;
  /** True on target settings (offers None, R8.5/R8.9); false on journal spaces (R16.6). */
  allowNone?: boolean;
  error?: string;
  destinationRef?: React.RefObject<HTMLInputElement | null>;
  legend?: string;
  className?: string;
}

/**
 * Reusable notification channel radio group and destination input (web-panel R8.5, R8.6, R8.8,
 * R8.9, R16.6). Built from the same RadioGroup, Label and Input tokens as AddTargetTabs.
 */
export function ChannelFields({
  channel,
  onChannelChange,
  destination,
  onDestinationChange,
  savedChannel = "none",
  savedLast4 = null,
  allowNone = true,
  error,
  destinationRef,
  legend = "Notifications",
  className,
}: ChannelFieldsProps) {
  const uid = useId();
  const options = allowNone ? CHANNELS : CHANNELS.filter((c) => c.value !== "none");
  const channelMeta = channel === "none" ? null : DESTINATION_META[channel];
  const hasSavedForSelected =
    channel !== "none" && savedChannel === channel && Boolean(savedLast4);

  const clientHintError =
    channel !== "none" && destination.trim() !== ""
      ? validateDestination(channel, destination)
      : null;
  const shownError = error ?? clientHintError ?? undefined;

  return (
    <fieldset className={cn("m-0 grid min-w-0 gap-3 border-0 p-0", className)}>
      <legend className="mb-1 text-base font-semibold text-ink">{legend}</legend>
      <RadioGroup
        name="channel"
        value={channel}
        onValueChange={(next) => {
          if (isChannel(next) && (allowNone || next !== "none")) {
            onChannelChange(next);
          }
        }}
        aria-label="Notification channel"
        className={
          allowNone
            ? "grid-cols-2 gap-x-6 gap-y-1 sm:grid-cols-4"
            : "grid-cols-2 gap-x-6 gap-y-1 sm:grid-cols-3"
        }
      >
        {options.map((c) => (
          <div key={c.value} className="flex min-h-11 items-center gap-3">
            <RadioGroupItem id={`${uid}-ch-${c.value}`} value={c.value} />
            <Label htmlFor={`${uid}-ch-${c.value}`} className="min-h-11 flex-1 cursor-pointer">
              {c.label}
            </Label>
          </div>
        ))}
      </RadioGroup>

      {channel === "none" ? (
        <p className="text-sm text-ink-soft">
          With None, this target gets no notifications and any previously stored destination is
          deleted.
        </p>
      ) : null}

      {channelMeta ? (
        <div className="grid gap-2">
          <Label htmlFor={`${uid}-destination`}>{channelMeta.label}</Label>
          {hasSavedForSelected ? (
            <p id={`${uid}-destination-saved`} className="text-sm text-ink-soft">
              Current destination ends in{" "}
              <code className="font-mono text-ink">{savedLast4}</code>. Leave blank to keep it, or
              enter a new value to replace it.
            </p>
          ) : null}
          <p id={`${uid}-destination-hint`} className="text-sm text-ink-soft">
            {channelMeta.hint} The engine sends the notifications, not this page.
          </p>
          <Input
            ref={destinationRef}
            id={`${uid}-destination`}
            name="destination"
            type="text"
            value={destination}
            onChange={(event) => onDestinationChange(event.target.value)}
            placeholder={hasSavedForSelected ? `Ending in ${savedLast4}` : channelMeta.placeholder}
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            aria-required={hasSavedForSelected ? undefined : "true"}
            aria-invalid={shownError ? true : undefined}
            aria-describedby={
              [
                hasSavedForSelected ? `${uid}-destination-saved` : null,
                `${uid}-destination-hint`,
                shownError ? `${uid}-destination-error` : null,
              ]
                .filter(Boolean)
                .join(" ") || undefined
            }
          />
          {shownError ? <FieldError id={`${uid}-destination-error`}>{shownError}</FieldError> : null}
        </div>
      ) : null}
    </fieldset>
  );
}

export interface TargetSettingsFormProps {
  targetId: string;
  initialLinkFrequency: Frequency;
  initialCodeFrequency: Frequency;
  initialChannel: ChannelType;
  initialDestinationLast4: string | null;
  allowedLinkFrequencies: readonly Frequency[];
  allowedCodeFrequencies: readonly Frequency[];
  action: (
    previous: TargetSettingsState,
    formData: FormData,
  ) => Promise<TargetSettingsState>;
  className?: string;
}

/**
 * Owner settings form for check frequencies and notification channel on `/targets/[id]`
 * (web-panel R8.2, R8.5, R8.6, R8.8, R8.9).
 */
export function TargetSettingsForm({
  targetId,
  initialLinkFrequency,
  initialCodeFrequency,
  initialChannel,
  initialDestinationLast4,
  allowedLinkFrequencies,
  allowedCodeFrequencies,
  action,
  className,
}: TargetSettingsFormProps) {
  const uid = useId();
  const [linkFrequency, setLinkFrequency] = useState<Frequency>(initialLinkFrequency);
  const [codeFrequency, setCodeFrequency] = useState<Frequency>(initialCodeFrequency);
  const [channel, setChannel] = useState<ChannelType>(initialChannel);
  const [destination, setDestination] = useState("");
  const [editedSinceInvalid, setEditedSinceInvalid] = useState(false);
  const destinationRef = useRef<HTMLInputElement | null>(null);

  const [state, formAction, pending] = useActionState(
    async (previous: TargetSettingsState, formData: FormData) => {
      const next = await action(previous, formData);
      if (next.status === "saved") {
        // Clear any typed secret webhook/chat ID from the input after a successful save (R8.6).
        setDestination("");
      }
      return next;
    },
    IDLE_SETTINGS,
  );

  const savedChannel = state.status === "saved" ? state.channel : initialChannel;
  const savedLast4 = state.status === "saved" ? state.destinationLast4 : initialDestinationLast4;

  useEffect(() => {
    if (pending) return;
    if (state.status === "invalid" && state.field === "destination" && !editedSinceInvalid) {
      destinationRef.current?.focus();
    }
  }, [state, pending, editedSinceInvalid]);

  const linkError =
    state.status === "invalid" && state.field === "linkFrequency" ? state.message : undefined;
  const codeError =
    state.status === "invalid" && state.field === "codeFrequency" ? state.message : undefined;
  const destinationError =
    !editedSinceInvalid && state.status === "invalid" && state.field === "destination"
      ? state.message
      : undefined;

  // Dispatch via onSubmit + startTransition instead of `<form action>` so React 19 does not call
  // `form.reset()` after a validation error or save (which would trigger Radix Select/RadioGroup
  // reset listeners and silently revert controlled frequencies and notification channel).
  const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (pending) return;
    setEditedSinceInvalid(false);
    const formData = new FormData(event.currentTarget);
    formData.set("targetId", targetId);
    formData.set("linkFrequency", linkFrequency);
    formData.set("codeFrequency", codeFrequency);
    formData.set("channel", channel);
    formData.set("destination", channel === "none" ? "" : destination);
    startTransition(() => {
      formAction(formData);
    });
  };

  return (
    <form onSubmit={handleSubmit} className={cn("grid max-w-[40rem] min-w-0 gap-7", className)}>
      <input type="hidden" name="targetId" value={targetId} />

      <fieldset className="m-0 grid min-w-0 gap-4 border-0 p-0">
        <legend className="mb-1 text-base font-semibold text-ink">How often to check</legend>
        <div className="grid gap-6 sm:grid-cols-2">
          <div className="grid content-start gap-2">
            <Label htmlFor={`${uid}-link`}>Link pulse frequency</Label>
            <Select
              name="linkFrequency"
              value={linkFrequency}
              onValueChange={(next) => {
                if (isFrequency(next) && allowedLinkFrequencies.includes(next)) {
                  setLinkFrequency(next);
                }
              }}
            >
              <SelectTrigger
                id={`${uid}-link`}
                className="w-full"
                aria-invalid={linkError ? true : undefined}
                aria-describedby={`${uid}-link-hint`}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {allowedLinkFrequencies.map((freq) => (
                  <SelectItem key={freq} value={freq}>
                    {FREQUENCY_LABEL[freq]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <p id={`${uid}-link-hint`} className="text-sm text-ink-soft">
              Checks data, code and supplement links.
            </p>
            {linkError ? <FieldError id={`${uid}-link-error`}>{linkError}</FieldError> : null}
          </div>

          <div className="grid content-start gap-2">
            <Label htmlFor={`${uid}-code`}>Code pulse frequency</Label>
            <Select
              name="codeFrequency"
              value={codeFrequency}
              onValueChange={(next) => {
                if (isFrequency(next) && allowedCodeFrequencies.includes(next)) {
                  setCodeFrequency(next);
                }
              }}
            >
              <SelectTrigger
                id={`${uid}-code`}
                className="w-full"
                aria-invalid={codeError ? true : undefined}
                aria-describedby={`${uid}-code-hint`}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {allowedCodeFrequencies.map((freq) => (
                  <SelectItem key={freq} value={freq}>
                    {FREQUENCY_LABEL[freq]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <p id={`${uid}-code-hint`} className="text-sm text-ink-soft">
              Re-runs the notebook in an isolated sandbox.
            </p>
            {codeError ? <FieldError id={`${uid}-code-error`}>{codeError}</FieldError> : null}
          </div>
        </div>
      </fieldset>

      <ChannelFields
        channel={channel}
        onChannelChange={(next) => {
          setChannel(next);
          setEditedSinceInvalid(true);
          if (next === "none") setDestination("");
        }}
        destination={destination}
        onDestinationChange={(next) => {
          setDestination(next);
          setEditedSinceInvalid(true);
        }}
        savedChannel={savedChannel}
        savedLast4={savedLast4}
        allowNone
        error={destinationError}
        destinationRef={destinationRef}
      />

      <div className="grid gap-4">
        <div className="flex flex-wrap items-center gap-4">
          <Button type="submit" disabled={pending}>
            {pending ? "Saving settings..." : "Save settings"}
          </Button>
          <p className="max-w-[44ch] text-sm text-ink-soft">
            Full replication never runs automatically; request it per paper below.
          </p>
        </div>

        <div aria-live="polite" aria-atomic="true">
          {state.status === "saved" ? (
            <Alert role="status">
              <CircleCheckIcon aria-hidden="true" />
              <AlertTitle>Settings saved</AlertTitle>
              <AlertDescription>{state.message}</AlertDescription>
            </Alert>
          ) : null}

          {state.status === "error" ? (
            <Alert variant="destructive">
              <CircleAlertIcon aria-hidden="true" />
              <AlertTitle>Could not save settings</AlertTitle>
              <AlertDescription>{state.message}</AlertDescription>
            </Alert>
          ) : null}
        </div>
      </div>
    </form>
  );
}

function openJobToEnqueueResult(job: TargetPaperCheckJob | null): EnqueueResult | null {
  if (!job) return null;
  if (job.reason === "daily_limit" && job.earliestRunAt) {
    return {
      job_id: job.id,
      status: "queued",
      reason: "daily_limit",
      earliest_run_at: job.earliestRunAt,
    };
  }
  return {
    job_id: job.id,
    status: "queued",
    reason: null,
    earliest_run_at: null,
  };
}

export interface PaperCheckActionsProps {
  targetId: string;
  paperId: string;
  paperTitle: string;
  openCriticalCells: TargetPaperCheckJob | null;
  openFullReplication: TargetPaperCheckJob | null;
  action: (previous: PaperCheckState, formData: FormData) => Promise<PaperCheckState>;
}

/**
 * Per-paper on-demand verification controls (web-panel R8.3, R8.4, R8.7):
 * - "Run critical-cell check" -> `code_pulse` level 2
 * - "Request full replication" -> `full_replication` level 3 (night queue, user-requested only)
 */
export function PaperCheckActions({
  targetId,
  paperId,
  paperTitle,
  openCriticalCells,
  openFullReplication,
  action,
}: PaperCheckActionsProps) {
  const [state, formAction, pending] = useActionState(action, IDLE_CHECK);

  const doneForPaper = state.status === "done" && state.paperId === paperId ? state : null;
  const liveResult = doneForPaper ? doneForPaper.result : null;
  const liveQueuedType =
    doneForPaper && !("error" in doneForPaper.result) && doneForPaper.result.status === "queued"
      ? doneForPaper.requestType
      : null;

  const criticalQueued = liveQueuedType === "critical_cells" || openCriticalCells !== null;
  const fullQueued = liveQueuedType === "full_replication" || openFullReplication !== null;

  const fallbackNotice =
    liveResult ?? openJobToEnqueueResult(openFullReplication ?? openCriticalCells);

  return (
    <div className="grid min-w-0 gap-3">
      <div className="flex flex-wrap items-center gap-3">
        <form action={formAction}>
          <input type="hidden" name="targetId" value={targetId} />
          <input type="hidden" name="paperId" value={paperId} />
          <input type="hidden" name="requestType" value="critical_cells" />
          <Button
            type="submit"
            variant="outline"
            size="sm"
            disabled={pending}
            aria-label={`Run critical-cell check for ${paperTitle}`}
          >
            {criticalQueued ? "Critical-cell check queued" : "Run critical-cell check"}
          </Button>
        </form>

        <form action={formAction}>
          <input type="hidden" name="targetId" value={targetId} />
          <input type="hidden" name="paperId" value={paperId} />
          <input type="hidden" name="requestType" value="full_replication" />
          <Button
            type="submit"
            variant="outline"
            size="sm"
            disabled={pending}
            aria-label={`Request full replication for ${paperTitle}`}
          >
            {fullQueued ? "Full replication queued" : "Request full replication"}
          </Button>
        </form>
      </div>

      <div aria-live="polite" aria-atomic="true">
        {state.status === "error" ? (
          <Alert variant="destructive">
            <CircleAlertIcon aria-hidden="true" />
            <AlertTitle>Request failed</AlertTitle>
            <AlertDescription>{state.message}</AlertDescription>
          </Alert>
        ) : fallbackNotice ? (
          <QueuedNotice result={fallbackNotice} />
        ) : null}
      </div>
    </div>
  );
}
